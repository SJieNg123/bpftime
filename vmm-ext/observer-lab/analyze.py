#!/usr/bin/env python3
"""Validated, per-round analysis. Missing and invalid trials are never imputed."""

from __future__ import annotations
import argparse
import csv
from collections import defaultdict
from pathlib import Path
import math
import statistics as stats
import numpy as np

from study import STAGES, MICRO, COUNT, SAMPLES, SCHEMA, SUB, NBUCKET, A1_SUB, A1_NBUCKET
from study import b_lo, quantile, get, put, digest
from lab import check_completed, stamp

EV_REQ, EV_NOTIFY = 0, 1  # also asserted in common.h against a1_trace.h
EDGES = {
    sub: np.array([b_lo(i, sub) for i in range(n)], dtype=np.uint64)
    for sub, n in ((SUB, NBUCKET), (A1_SUB, A1_NBUCKET))
}
METRICS = (
    "iops",
    "p99_us",
    "io_cpu_ns_per_io",
    "qemu_cpu_pct",
    "irq_per_io",
    "exits_per_io",
    "pop_per_kick",
    "push_per_notify",
    "calls_per_io",
    "p2s_p99_ns",
    "s2d_p99_ns",
    "k2push_p99_ns",
)
KEY = ("block", "round", "qd", "lat_ns", "backend")
EXTRA_PAIRS = (
    ("empty", "agent"),
    ("clock", "empty"),
    ("hit", "clock"),
    ("miss", "clock"),
    ("hit", "miss"),
    ("count", "empty"),
    ("countclock", "count"),
    ("counthit", "countclock"),
    ("countmiss", "countclock"),
    ("counthit", "countmiss"),
    ("countclock", "clock"),
    ("counthit", "hit"),
    ("countmiss", "miss"),
    ("G3", "G2"),
    ("G4", "G3"),
    ("G4", "count"),
    ("G5_64", "G4"),
    ("count8", "count"),
    ("count32", "count"),
    ("hist8", "G4"),
    ("hist32", "G4"),
    ("capture", "G4"),
    ("G5_4", "G4"),
    ("G5_16", "G4"),
)


def exact(a, p=99):
    if not len(a):
        return None
    i = (len(a) * p + 99) // 100 - 1
    return int(np.partition(a, i)[i])


def buckets(a, sub=SUB):
    edges = EDGES[sub]
    return np.bincount(
        np.searchsorted(edges, a, side="right") - 1, minlength=len(edges)
    ).tolist()


def raw_stages(path, t):
    """Sort completions by their original pop ordinal. Notifications are independent."""
    raw = np.fromfile(path / "window.bin", dtype="<u8").reshape(-1, 7)
    if len(raw) != t["counters"]["written"] or not np.isin(raw[:, 0], [EV_REQ, EV_NOTIFY]).all():
        raise ValueError(f"{path}: missing or unknown event")
    for kind, start_key in ((EV_REQ, "pop"), (EV_NOTIFY, "eligible")):
        sub = raw[raw[:, 0] == kind]
        sub = sub[np.argsort(sub[:, 1])]
        start = t["first"][start_key]
        if not np.array_equal(sub[:, 1], np.arange(start, start + len(sub), dtype=np.uint64)):
            raise ValueError(f"{path}: missing, repeated or out-of-window {start_key} ordinal")
        times = sub[:, 2 : 7 if kind == EV_REQ else 4]
        if not len(times) or (times == 0).any() or np.any(times[:, 1:] < times[:, :-1]):
            raise ValueError(f"{path}: invalid timestamps")
        # A raw capture has no request selection. Sequence includes *all* successful pops.
        vals = (
            {i: times[:, i + 1] - times[:, i] for i in range(4)}
            if kind == EV_REQ
            else {4: times[:, 1] - times[:, 0]}
        )
        if kind == EV_REQ:
            vals[5] = times[:, 4] - times[:, 0]
        for i, x in vals.items():
            if buckets(x) != t["hist"][i]:
                raise ValueError(
                    f"{path}: raw events disagree with the BPF histogram for {STAGES[i]}"
                )
            yield i, x.copy()


def ratio(a, b):
    return a / b if b else None


def pct(a, b):
    return 100 * (a - b) / b if a is not None and b else None


def sub(a, b):
    return a - b if a is not None and b is not None else None


def csvfile(d, name, rows):
    if not rows:
        return
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with (d / name).open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fields)
        w.writeheader()
        w.writerows(rows)


def t_cdf(t, df):
    """P(|T| < t) for integer df (Abramowitz and Stegun 26.7.3 and 26.7.4)."""
    angle = math.atan(t / math.sqrt(df))
    odd = df % 2
    term = math.cos(angle) if odd else 1.0
    total = term if df > 1 else 0.0
    for k in range(2 + odd, df - 1, 2):
        term *= math.cos(angle) ** 2 * (k - 1) / k
        total += term
    total *= math.sin(angle)
    return (angle + total) * 2 / math.pi if odd else total


def t975(df):
    lo, hi = 0.0, 13.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if t_cdf(mid, df) < 0.95 else (lo, mid)
    return hi


def describe(values):
    v = [x for x in values if x is not None and math.isfinite(x)]
    if not v:
        return dict(n=0, mean=None, sd=None, median=None, low95=None, high95=None)
    lo = hi = None
    if len(v) >= 5:
        # The unit is a round, not an I/O. Paired metrics are differenced first. A percentile
        # bootstrap of five values covers about 85% at a nominal 95%, a t interval 95%.
        half = t975(len(v) - 1) * stats.stdev(v) / math.sqrt(len(v))
        lo, hi = stats.mean(v) - half, stats.mean(v) + half
    return dict(
        n=len(v),
        mean=stats.mean(v),
        median=stats.median(v),
        sd=stats.stdev(v) if len(v) > 1 else None,
        low95=lo,
        high95=hi,
    )


def summary(rows, by, metrics):
    cells = defaultdict(list)
    for r in rows:
        cells[tuple(r[k] for k in by)].append(r)
    out = []
    for key, cell in sorted(cells.items()):
        for metric in metrics:
            values = [r.get(metric) for r in cell]
            if all(x is None for x in values):
                continue
            out.append({**dict(zip(by, key)), "metric": metric, **describe(values)})
    return out


def paired(rows):
    cells = defaultdict(dict)
    for row in rows:
        k = tuple(row[i] for i in KEY)
        if row["group"] in cells[k]:
            raise ValueError("duplicate trial in pairing")
        cells[k][row["group"]] = row
    out = []
    for key, cell in sorted(cells.items()):
        comparisons = [(tag, "G0") for tag in cell if tag not in ("G0", "mq")] + list(EXTRA_PAIRS)
        for tag, base in comparisons:
            if tag not in cell or base not in cell:
                continue
            a, b = cell[tag], cell[base]
            item = dict(zip(KEY, key))
            item.update(
                group=tag,
                reference=base,
                contrast=tag + " vs " + base,
                iops_loss_pct=-pct(a["iops"], b["iops"]),
                p99_increase_pct=pct(a["p99_us"], b["p99_us"]),
            )
            for name in METRICS:
                if name == "exits_per_io" and a["exit_scope"] != b["exit_scope"]:
                    continue
                item["delta_" + name] = sub(a.get(name), b.get(name))
            out.append(item)
    return out


def depth_interactions(pairs):
    cells = defaultdict(dict)
    for r in pairs:
        if r["block"] != "23" or r["group"] not in ("hist8", "hist32", "count8", "count32"):
            continue
        if r["reference"] not in ("count", "G4"):
            continue
        cells[r["round"], r["lat_ns"], r["contrast"]][r["qd"]] = r
    out = []
    for (rnd, lat, name), c in sorted(cells.items()):
        if 1 not in c or 32 not in c:
            continue
        row = dict(round=rnd, lat_ns=lat, contrast=name)
        for k in ("iops_loss_pct", "p99_increase_pct", *("delta_" + m for m in METRICS)):
            row["qd32_minus_qd1_" + k] = sub(c[32].get(k), c[1].get(k))
        out.append(row)
    return out


def storage_interactions(pairs):
    cells = defaultdict(dict)
    for r in pairs:
        if r["block"] == "5" and r["reference"] == "G0":
            cells[r["round"], r["qd"], r["group"]][r["backend"]] = r
    out = []
    for (rnd, qd, tag), cell in sorted(cells.items()):
        if set(cell) != {"null", "raw"}:
            continue
        a, b = cell["raw"], cell["null"]
        out.append(
            dict(
                round=rnd,
                qd=qd,
                group=tag,
                raw_minus_null_iops_loss_pp=a["iops_loss_pct"] - b["iops_loss_pct"],
                raw_minus_null_p99_increase_pp=a["p99_increase_pct"] - b["p99_increase_pct"],
                raw_minus_null_p99_cost_us=a["delta_p99_us"] - b["delta_p99_us"],
            )
        )
    return out


def residual_cost(rows):
    """Compute the central claim in percentage points within matched rounds."""
    data = defaultdict(dict)
    for r in rows:
        if r["block"] in ("23", "5"):
            data[tuple(r[k] for k in KEY)][r["group"]] = r
    out = []
    for key, cell in sorted(data.items()):
        if not {"G0", "G4", "G5_64"}.issubset(cell):
            continue
        full, sampled = cell["G4"], cell["G5_64"]
        base = cell["G0"]
        h, s = (-pct(r["iops"], base["iops"]) for r in (full, sampled))
        out.append(
            dict(
                **dict(zip(KEY, key)),
                full_loss_pct=h,
                sample_loss_pct=s,
                recovery_pp=h - s,
                guest_p99_recovery_us=full["p99_us"] - sampled["p99_us"],
                io_cpu_recovery_ns=full["io_cpu_ns_per_io"] - sampled["io_cpu_ns_per_io"],
                selected_fraction=ratio(sampled["matched"], sampled["pop"]),
                notification_fraction=ratio(sampled["nsample"], sampled["eligible"]),
                full_calls_per_io=full["calls_per_io"],
                sampled_calls_per_io=sampled["calls_per_io"],
            )
        )
    return out


def phase_spread(phases):
    """One row per measured trace, stage and rate. Avoid treating phases as rounds."""
    data = defaultdict(list)
    keys = KEY + ("stage", "period", "unit")
    for r in phases:
        data[tuple(r[k] for k in keys)].append(r)
    out = []
    for key, group in sorted(data.items()):
        row = dict(zip(keys, key))
        row.update(phases=len(group), min_n=min(r["selected"] for r in group))
        for design in ("periodic", "random"):
            delta = [r[design + "_delta_ns"] for r in group if r[design + "_delta_ns"] is not None]
            if delta:
                row.update(
                    {
                        design + "_med_abs_ns": stats.median(map(abs, delta)),
                        design + "_min_ns": min(delta),
                        design + "_max_ns": max(delta),
                    }
                )
        row["excess_median_abs_ns"] = sub(
            row.get("periodic_med_abs_ns"), row.get("random_med_abs_ns")
        )
        out.append(row)
    return out


def group_row(r):
    spec, t = r["spec"], r["trace"]
    m = dict(r["metrics"])
    depth = m.pop("depth_pct", {})
    item = {**spec, **m, **{"depth_" + str(k): v for k, v in depth.items()}}
    if not t or spec["group"] in MICRO:
        return item
    c = t["counters"]
    item.update(c)
    if spec["group"] == "mq":
        return item
    item.update(
        pop_per_kick=ratio(c["pop"], c["kick"]),
        push_per_notify=ratio(c["push"], c["notify"]),
        calls_per_io=sum(
            c[k] for k in ("kick", "pop_calls", "sub_r", "sub_w", "done", "push", "notify")
        )
        / m["ios"],
    )
    if spec["group"] not in COUNT:
        for i, st in enumerate(STAGES):
            item[st + "_p99_ns"] = quantile(t["hist"][i])
    return item


def replay(cell, key, seed, do_replay=True):
    """One row per phase, one paired row per online rate, one E4 row per stage."""
    phases, online, precision = [], [], []
    cap, path = cell["capture"]
    t = cap["trace"]
    base = cell.get("G4", (None, None))[0]
    for i, x in raw_stages(path, t):
        exact_full = exact(x)
        q = quantile(t["hist"][i])
        q_a1 = quantile(buckets(x, A1_SUB), sub=A1_SUB)  # error of the original A1 buckets
        g4 = quantile(base["trace"]["hist"][i]) if base else None
        meta = {
            **dict(zip(KEY, key)),
            "stage": STAGES[i],
            "unit": "notification" if i == 4 else "request",
        }
        precision.append(
            dict(
                **meta,
                n=len(x),
                exact_p50_ns=exact(x, 50),
                hist_p50_ns=quantile(t["hist"][i], 50),
                exact_p99_ns=exact_full,
                hist_p99_ns=q,
                p99_delta_ns=sub(q, exact_full),
                p99_error_pct=pct(q, exact_full),
                a1_hist_p99_ns=q_a1,
                a1_p99_error_pct=pct(q_a1, exact_full),
                capture_vs_G4_iops_pct=pct(cap["metrics"]["iops"], base["metrics"]["iops"])
                if base
                else None,
                capture_vs_G4_p99_ns=sub(q, g4),
            )
        )
        if not do_replay:
            continue
        for tag, n in SAMPLES.items():
            online_run = cell.get(tag, (None, None))[0]
            target = None
            if online_run:
                pre = online_run["trace"]["first"]
                target = (-pre["eligible" if i == 4 else "pop"]) % n
            for phase in range(n):
                seq = x[phase::n]
                # Reuse request indices across the four request stages and the total.
                stream_seed = [seed, key[1], key[2], key[3], int(i == 4), n, phase]
                rng = np.random.default_rng(stream_seed)
                random_subset = x[rng.choice(len(x), size=len(seq), replace=False)]
                sel, rand = exact(seq), exact(random_subset)
                q_sel = quantile(buckets(seq))
                phases.append(
                    dict(
                        **meta,
                        period=n,
                        phase=phase,
                        selected=len(seq),
                        full_exact_ns=exact_full,
                        periodic_ns=sel,
                        random_ns=rand,
                        periodic_pct=pct(sel, exact_full),
                        random_pct=pct(rand, exact_full),
                        periodic_delta_ns=sub(sel, exact_full),
                        random_delta_ns=sub(rand, exact_full),
                        small_tail=len(seq) < 1000,
                    )
                )
                if phase != target:
                    continue
                h = online_run["trace"]["hist"][i]
                q_on = quantile(h)
                row = dict(
                    **meta,
                    period=n,
                    phase=phase,
                    capture_full_ns=q,
                    capture_selected_ns=q_sel,
                    online_ns=q_on,
                    G4_ns=g4,
                    replay_n=len(seq),
                    online_n=sum(h),
                    small_tail=min(len(seq), sum(h)) < 1000,
                    selection_ns=sub(q_sel, q),
                    between_runs_ns=sub(q_on, q_sel),
                    recording_and_run_ns=sub(q, g4),
                    online_minus_G4_ns=sub(q_on, g4),
                    online_vs_G4_pct=pct(q_on, g4),
                )
                values = [
                    row[k] for k in ("selection_ns", "between_runs_ns", "recording_and_run_ns")
                ]
                if all(v is not None for v in values):
                    if abs(sum(values) - row["online_minus_G4_ns"]) > 1e-4:
                        raise ValueError("decomposition failed")
                online.append(row)
    return phases, online, precision


def stage_rows(result):
    t = result["trace"]
    spec = result["spec"]
    if not t or spec["group"] in COUNT | MICRO | {"mq"}:
        return []
    rows = []
    whole_valid = not any(
        t["whole_counts"][k]
        for k in ("bad", "drop", "ev_bad", "insert_err", "delete_err", "wrong_q")
    )
    for i, st in enumerate(STAGES):
        timed = t["hist"][i]
        whole = t["whole"][i]
        q = quantile(timed)
        rows.append(
            dict(
                **{k: spec[k] for k in KEY},
                group=spec["group"],
                stage=st,
                unit="notification" if i == 4 else "request",
                timed_n=sum(timed),
                whole_n=sum(whole),
                timed_p50_ns=quantile(timed, 50),
                timed_p99_ns=q,
                whole_p99_ns=quantile(whole),
                whole_valid=whole_valid,
                whole_vs_timed_pct=pct(quantile(whole), q) if whole_valid else None,
                tail_small=sum(timed) < 1000,
                top_bucket=timed[-1],
                whole_drops=t["whole_counts"]["drop"],
                whole_bad=t["whole_counts"]["bad"],
                whole_partial=t["whole_counts"]["partial"],
            )
        )
    return rows


def load_results(root, plan, partial):
    rows = []
    missing = []
    for s in plan["runs"]:
        d = root / "runs" / s["id"]
        if not check_completed(d, s):
            missing.append(s["id"])
            continue
        result = get(d / "result.json")
        from hostio import metrics

        measured = get(d / "measurement.json")
        if measured["fio"] != get(d / "fio.json"):
            raise ValueError("fio documents disagree")
        original, trace = metrics(s, d, measured, get(d / "host.json"))
        if trace != result["trace"] or original != result["metrics"]:
            raise ValueError(f"raw data and stored results disagree: {s['id']}")
        rows.append((result, d))
    if missing and not partial:
        raise ValueError(f"{len(missing)} trials missing; use --partial for diagnostics only")
    if not rows:
        raise ValueError("no complete trials")
    return rows, missing


def failed_attempts(root):
    """Failures per group. A group that fails more than others is itself a finding."""
    groups = []
    for p in sorted(root.glob("attempts/*/failure.json")):
        try:
            if not get(p)["interrupted"]:
                groups.append(get(p.parent / "spec.json")["group"])
        except (ValueError, KeyError, OSError):
            groups.append("unreadable")
    return {g: groups.count(g) for g in sorted(set(groups))}


def analyze(root, out, partial=False, plots=True):
    root = Path(root)
    out = Path(out)
    plan = get(root / "plan.json")
    if plan["schema"] != SCHEMA:
        raise ValueError("unknown manifest")
    results, missing = load_results(root, plan, partial)
    runs = [group_row(r) for r, _ in results]
    windows = [item for r, _ in results for item in stage_rows(r)]
    pairs = paired(runs)
    e3 = depth_interactions(pairs)
    cells = defaultdict(dict)
    for r, d in results:
        s = r["spec"]
        if s["block"] == "14":
            cells[tuple(s[k] for k in KEY)][s["group"]] = (r, d)
    phases, online, precision = [], [], []
    for key, cell in sorted(cells.items()):
        if "capture" not in cell:
            continue
        a, b, c = replay(cell, key, plan["seed"], 1 in plan["experiments"])
        phases.extend(a)
        online.extend(b)
        precision.extend(c)
    by = ("block", "backend", "qd", "lat_ns")
    aggregates = summary(runs, by + ("group",), METRICS)
    effects = summary(
        pairs,
        by + ("contrast",),
        ("iops_loss_pct", "p99_increase_pct", *("delta_" + m for m in METRICS)),
    )
    interactions = (
        summary(e3, ("lat_ns", "contrast"), [k for k in e3[0] if k.startswith("qd32_")])
        if e3
        else []
    )
    recovery = residual_cost(runs)
    recovery_summary = summary(
        recovery,
        by,
        (
            "full_loss_pct",
            "sample_loss_pct",
            "recovery_pp",
            "guest_p99_recovery_us",
            "io_cpu_recovery_ns",
            "selected_fraction",
            "notification_fraction",
            "full_calls_per_io",
            "sampled_calls_per_io",
        ),
    )
    backend = storage_interactions(pairs)
    backend_summary = summary(
        backend,
        ("qd", "group"),
        (
            "raw_minus_null_iops_loss_pp",
            "raw_minus_null_p99_increase_pp",
            "raw_minus_null_p99_cost_us",
        ),
    )
    out.mkdir(parents=True, exist_ok=False)
    for fname, data in (
        ("runs", runs),
        ("stages", windows),
        ("paired", pairs),
        ("summary", aggregates),
        ("paired_summary", effects),
        ("e3_depth_interactions", e3),
        ("e3_interaction_summary", interactions),
        ("e1_phases", phases),
        ("e1_decomposition", online),
        ("e1_phase_spread", phase_spread(phases)),
        ("sampling_cost", recovery),
        ("sampling_summary", recovery_summary),
        ("e4_precision", precision),
        ("e5_backend_interactions", backend),
        ("e5_backend_summary", backend_summary),
    ):
        csvfile(out, fname + ".csv", data)
    label = "PARTIAL" if missing else plan["mode"].upper()
    if plan.get("synthetic"):
        label = "SYNTHETIC TEST"
    issues = []
    if label != "FULL":
        issues.append(f"{label}: not publication data")
    attempts = failed_attempts(root)
    if attempts:
        issues.append(
            f"{sum(attempts.values())} failed attempts before a valid run or giving up: "
            + ", ".join(f"{k} x{v}" for k, v in attempts.items())
            + ". Report them; see attempts/."
        )
    if plan["rounds"] < 5:
        issues.append("Fewer than 5 rounds. No confidence intervals.")
    if any(r["exit_scope"] == "host" for r in runs):
        issues.append("Host-wide KVM exits include unrelated VM activity.")
    if any(r["exits"] is None for r in runs):
        issues.append("KVM exit counters unavailable in one or more trials.")
    if any(r["tail_small"] for r in windows):
        issues.append("Some stage tails have fewer than 1000 observations.")
    if any(r["top_bucket"] for r in windows):
        issues.append("Saturated histogram bins present. Inspect stage counts.")
    if any(not r["whole_valid"] for r in windows):
        issues.append("Some whole-lifetime traces have invalid or dropped events.")
    if any(r["whole_partial"] for r in windows):
        issues.append(
            "Whole-lifetime histograms include complete events only. Check whole_partial (e.g. device discovery)."
        )
    if any(r.get("depth_bin_pct") is None or r["depth_bin_pct"] < 90 for r in runs):
        issues.append(
            "Inspect achieved fio depths. Some target depth bins are absent or below 90%."
        )
    if any(r["irq"] == 0 for r in runs):
        issues.append("At least one guest IRQ delta was zero. Verify guest polling.")
    if any(abs(r["host_s"] - r["guest_s"]) > 0.1 for r in runs):
        issues.append("Check host/guest window skew >100 ms.")
    if any(r["small_tail"] for r in online):
        issues.append(
            "Some sampling comparisons have fewer than ten expected observations in the top 1%."
        )
    if len({r["exit_scope"] for r in runs}) > 1:
        raise ValueError("mixed KVM counter scopes in batch")
    put(
        out / "audit.json",
        dict(
            label=label,
            complete=len(runs),
            missing=missing,
            issues=issues,
            rounds=plan["rounds"],
            interval="two-sided 95% Student t over rounds if N>=5",
            failed_attempts=attempts,
            seed=plan["seed"],
            source_plan_sha256=digest(root / "plan.json"),
        ),
    )
    from paper_tables import render

    render(out)
    if plots:
        from figures import draw

        draw(out, label, runs, pairs, phases, precision, windows)
    print(f"{label}: {len(runs)} valid runs, {len(missing)} missing. Results: {out}")
    for note in issues:
        print("NOTE:", note)
    return out


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("batch", type=Path)
    p.add_argument("--report", type=Path, help="new output directory")
    p.add_argument("--partial", action="store_true")
    p.add_argument("--no-plots", action="store_true")
    a = p.parse_args()
    analyze(a.batch, a.report or Path.cwd() / ("report-" + stamp()), a.partial, not a.no_plots)
