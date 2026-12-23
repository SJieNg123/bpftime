#!/usr/bin/env python3
"""Audit the original A1 parse.py runs.csv. Never modify, execute, or pool the old logs."""

from __future__ import annotations
import argparse
import csv
import math
from pathlib import Path
from statistics import mean
from collections import defaultdict
from analyze import csvfile, describe, pct, sub
from study import digest, get, put


def expected_ids(rounds):
    names = {}
    for i in range(1, rounds + 1):
        for q in (1, 32):
            for lat in (0, 10000, 100000):
                for g in ("G0", "G1", "G2", "G3", "G4", "G5"):
                    levels = [0] if g == "G0" else [4, 16, 64] if g == "G5" else [1, 2, 4, 6]
                    for v in levels:
                        suffix = "" if g == "G0" else f"_s{v}" if g == "G5" else f"_p{v}"
                        tag = g + suffix
                        cid = f"{tag}_lat{lat}_qd{q}"
                        names[i, cid] = dict(
                            id=cid,
                            round=i,
                            tag=tag,
                            group=g,
                            qd=q,
                            lat_ns=lat,
                            sample_n=v if g == "G5" else 1,
                            probes=6 if g == "G5" else v,
                        )
    return names


def number(row, k):
    v = row.get(k)
    if v is None or not v.strip():
        return None
    x = float(v)
    if not math.isfinite(x):
        raise ValueError(f"invalid {k}")
    return x


def stale_histogram(d):
    """True when hist.csv is not the one that tracer.log describes.

    The runner reuses a failed run's directory. When the repeat writes no hist.csv, the old
    file stays and the run still counts as ok. Both files come from the same bin counts, so
    the totals of one run are equal.
    """
    from study import STAGES

    logged, binned = {}, dict.fromkeys(STAGES[:5], 0)
    for line in (d / "tracer.log").read_text(encoding="utf-8", errors="replace").splitlines():
        part = line.split()
        if len(part) == 6 and part[0] == "FINAL" and part[1] in binned:
            logged[part[1]] = int(part[2])
    with (d / "hist.csv").open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            binned[r["stage"]] += int(r["count"])
    return logged != binned


def raw_checks(root, spec, entry):
    d = root / f"r{spec['round']}" / spec["id"]
    errors = []
    try:
        meta = get(d / "meta.json")
        cfg = meta["config"]
        if (
            meta["status"] != "ok"
            or meta["round"] != spec["round"]
            or cfg["id"] != spec["id"]
            or any(cfg[k] != spec[k] for k in ("lat_ns", "probes", "sample_n", "group"))
            or cfg["iodepth"] != spec["qd"]
        ):
            errors.append("metadata mismatch")
        if (meta["runtime"], meta["warmup"]) != (30, 10):
            errors.append("duration differs from full plan")
        fio = get(d / "fio.json")
        job = fio["jobs"][0]
        r = job["read"]
        if job["error"] or job["write"]["total_ios"] or r["runtime"] < 28500 or r["total_ios"] <= 0:
            errors.append("fio error, write or short run")
        if any(j["error"] or j["read"]["total_ios"] <= 0 for j in get(d / "warmup.json")["jobs"]):
            errors.append("invalid warmup")
        if not math.isclose(r["iops"], entry["iops"]) or not math.isclose(
            r["clat_ns"]["percentile"]["99.000000"] / 1000, entry["p99_us"]
        ):
            errors.append("CSV disagrees with fio")
        for k, v in job.get("iodepth_level", {}).items():
            entry["depth_" + str(k)] = v
        if not job.get("iodepth_level"):
            errors.append("missing achieved depth")
        for field, source in (("irq_per_io", "guest_irqs"), ("exits_per_io", "kvm_exits")):
            v = meta.get(source)
            entry[field] = v / r["total_ios"] if v is not None and v >= 0 else None
        entry["fio_sha256"] = digest(d / "fio.json")
        if spec["group"] == "G1" and not meta.get("trace_bin_bytes"):
            errors.append("no native trace bytes")
        if spec["group"] in ("G2", "G3", "G4", "G5"):
            if not (d / "hist.csv").is_file() or not (d / "tracer.log").is_file():
                errors.append("incomplete tracer evidence")
            elif stale_histogram(d):
                errors.append("hist.csv is not from this run's tracer")
    except (KeyError, ValueError, TypeError, OSError, IndexError, ZeroDivisionError) as exc:
        errors.append("cannot verify raw " + str(exc))
    return errors


def old_stages(source, raw, rows):
    """Keep the old plot's pooled estimand separate from paired run differences."""
    from study import STAGES, A1_SUB, A1_NBUCKET, b_lo, quantile

    selected = [r for r in rows if r["tag"] == "G4_p6" or r["group"] == "G5"]
    labels = {r["id"]: r for r in selected}
    valid = defaultdict(int)
    for r in selected:
        valid[r["id"]] += int(r["retained"])
    stages = source.with_name("stages.csv")
    pooled, paired = [], []

    def compare(items, target):
        for (cid, st), (q, n) in sorted(items.items()):
            spec = labels[cid]
            if spec["group"] != "G5":
                continue
            ref = f"G4_p6_lat{spec['lat_ns']}_qd{spec['qd']}"
            if (ref, st) not in items:
                continue
            base, bn = items[ref, st]
            signed = pct(q, base)
            entry = dict(
                qd=spec["qd"],
                lat_ns=spec["lat_ns"],
                period=spec["sample_n"],
                stage=st,
                id=cid,
                reference=ref,
                n=n,
                G4_n=bn,
                p99_ns=q,
                G4_p99_ns=base,
                signed_pct=signed,
                absolute_pct=abs(signed) if signed is not None else None,
            )
            if target is None:
                entry.update(
                    scope="old_pooled_status_only", retained=valid[cid], G4_retained=valid[ref]
                )
                pooled.append(entry)
            else:
                entry.update(scope="paired_lifetime", round=target)
                paired.append(entry)

    if stages.exists():
        values = {}
        with stages.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                key = (r["id"], r["stage"])
                if key[0] not in labels or key[1] not in STAGES[:5]:
                    continue
                if key in values:
                    raise ValueError("duplicate historical stage")
                values[key] = (number(r, "p99_ns"), int(r["count"]))
        compare(values, None)
    if raw:
        rounds = defaultdict(dict)
        for r in selected:
            if not r["retained"]:
                continue
            filename = raw / f"r{r['round']}" / r["id"] / "hist.csv"
            h = {st: [0] * A1_NBUCKET for st in STAGES[:5]}
            seen = set()
            with filename.open(encoding="utf-8-sig", newline="") as f:
                for rec in csv.DictReader(f):
                    i, st, v = int(rec["bucket"]), rec["stage"], int(rec["count"])
                    if (
                        st not in h
                        or not 0 <= i < A1_NBUCKET
                        or v < 0
                        or int(rec["lo_ns"]) != b_lo(i, A1_SUB)
                        or (st, i) in seen
                    ):
                        raise ValueError(f"incompatible A1 histogram: {filename}")
                    seen.add((st, i))
                    h[st][i] = v
            for st, row in h.items():
                if sum(row):
                    rounds[r["round"]][r["id"], st] = (quantile(row, sub=A1_SUB), sum(row))
        for rnd, data in sorted(rounds.items()):
            compare(data, rnd)
    return pooled, paired


def audit(source, report, rounds=5, raw=None):
    if not 1 <= rounds <= 100:
        raise ValueError("rounds must be in 1..100")
    plan = expected_ids(rounds)
    found = {}
    with source.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            key = (int(r["round"]), r["id"])
            if key not in plan:
                raise ValueError(f"not the pinned A1 matrix: {key}")
            if key in found:
                raise ValueError(f"duplicate run: {key}")
            found[key] = r
    if not found:
        raise ValueError("no A1 runs")
    rows = []
    for key, spec in plan.items():
        r = found.get(key, {})
        status = r.get("status", "missing")
        checks = r.get("checks", "missing")
        ok = status == "ok"
        errors = []
        entry = dict(
            **spec,
            status=status,
            checks=checks,
            iops=number(r, "iops"),
            p99_us=number(r, "clat_p99_us"),
            irq_per_io=number(r, "irq_per_req"),
            exits_per_io=number(r, "exit_per_req"),
            push_minus_expected=number(r, "push_minus_expected"),
        )
        if not ok:
            errors.append(status)
        if checks != "ok":
            errors.append(checks)
        if ok:
            if (
                r["group"] != spec["group"]
                or int(r["iodepth"]) != spec["qd"]
                or any(int(r[k]) != spec[k] for k in ("lat_ns", "probes", "sample_n"))
            ):
                errors.append("config fields disagree with ID")
            if any(not entry[k] or entry[k] < 0 for k in ("iops", "p99_us")):
                errors.append("nonpositive or missing outcome")
            elif raw:
                errors.extend(raw_checks(raw, spec, entry))
        entry["retained"] = not errors
        entry["reason"] = " | ".join(dict.fromkeys(errors))
        rows.append(entry)
    by = defaultdict(list)
    for r in rows:
        by[r["lat_ns"], r["qd"], r["tag"]].append(r)
    pairs = []
    cells = []
    for (lat, q, tag), group in sorted(by.items()):
        refs = by[lat, q, "G0"]
        item = dict(
            lat_ns=lat,
            qd=q,
            tag=tag,
            expected=rounds,
            status_ok=sum(r["status"] == "ok" for r in group),
            missing=sum(r["status"] == "missing" for r in group),
            retained=sum(r["retained"] for r in group),
        )
        for label, flag in [
            ("status_only", lambda x: x["status"] == "ok"),
            ("filtered", lambda x: x["retained"]),
        ]:
            for k, sign in (("iops", -1), ("p99_us", 1)):

                def avg(data, flag=flag, k=k):
                    vals = [r[k] for r in data if flag(r) and r[k] is not None]
                    return mean(vals) if vals else None

                effect = pct(avg(group), avg(refs))
                item[f"{label}_{k}_mean"] = avg(group)
                item[f"{label}_{k}_penalty_pct"] = sign * effect if effect is not None else None
        comparisons = []
        for r, b in zip(group, refs):
            if not (r["retained"] and b["retained"]):
                continue
            assert r["round"] == b["round"]
            comparisons.append(
                dict(
                    lat_ns=lat,
                    qd=q,
                    tag=tag,
                    round=r["round"],
                    id=r["id"],
                    reference=b["id"],
                    iops_loss_pct=-pct(r["iops"], b["iops"]),
                    p99_increase_pct=pct(r["p99_us"], b["p99_us"]),
                    delta_p99_us=r["p99_us"] - b["p99_us"],
                    delta_irq_per_io=sub(r["irq_per_io"], b["irq_per_io"]),
                    delta_exits_per_io=sub(r["exits_per_io"], b["exits_per_io"]),
                )
            )
        pairs.extend(comparisons)
        item["paired_n"] = len(comparisons)
        for k in (
            "iops_loss_pct",
            "p99_increase_pct",
            "delta_p99_us",
            "delta_irq_per_io",
            "delta_exits_per_io",
        ):
            for stat, x in describe([r[k] for r in comparisons]).items():
                item[f"paired_{k}_{stat}"] = x
        cells.append(item)
    pooled, stages = old_stages(source, raw, rows)
    report.mkdir(parents=True, exist_ok=False)
    csvfile(report, "a1_sampling_pooled.csv", pooled)
    csvfile(report, "a1_sampling_pairs.csv", stages)
    for name, data in [("a1_trials", rows), ("a1_cells", cells), ("a1_paired", pairs)]:
        csvfile(report, name + ".csv", data)
    info = dict(
        source_sha256=digest(source),
        stages_sha256=digest(source.with_name("stages.csv"))
        if source.with_name("stages.csv").is_file()
        else None,
        paired_stage_rows=len(stages),
        pooled_stage_rows=len(pooled),
        expected=len(plan),
        present=len(found),
        status_ok=sum(r["status"] == "ok" for r in rows),
        retained=sum(r["retained"] for r in rows),
        missing=len(plan) - len(found),
        raw_supplied=bool(raw),
        no_irq=sum(r["retained"] and r["irq_per_io"] is None for r in rows),
        no_exits=sum(r["retained"] and r["exits_per_io"] is None for r in rows),
        notes=[
            "Historical A1 only. Check batch env.txt, slides, run IDs and any drift separately.",
            "Status-only and filtered cells use ratios of means. Paired columns average within-round effects.",
            "A1 uses a boot allowance of 151 with tolerance 5. This audit preserves the stated A1 checks.",
            "Host-wide exits. A1 histograms can include warmup. No stage phase replay from aggregate CSV.",
        ],
    )
    put(report / "a1_audit.json", info)
    print(f"A1 {len(found)}/{len(plan)} present, {info['retained']} retained. See {report}")
    return info


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("runs_csv", type=Path)
    p.add_argument("--report", type=Path, required=True)
    p.add_argument("--raw", type=Path, help="Original A1 raw/ or a_raw/ containing r1, r2, ...")
    p.add_argument("--rounds", type=int, default=5)
    a = p.parse_args()
    audit(a.runs_csv, a.report, a.rounds, a.raw)
