#!/usr/bin/env python3
"""
parse.py - turn one run_matrix.py output dir into summary CSVs, and check A1.

usage:  ./scripts/parse.py results/raw/<dir> [--out results/summary/<dir>]

writes (default results/summary/<dir>/):
  runs.csv      one row per run: IOPS, fio latency, irq/req, exit/req, CPU, checks
  summary.csv   one row per config (all rounds): mean/sd, overhead vs G0
  stages.csv    one row per config x stage: count, mean, p50, p90, p99 (merged hist)
  hist.csv      merged histogram per config (input for plot.py)
checks per run (A1 groups):
  push - 151 == (fio ios - merges) of warmup + measured run   (151 = boot + shutdown)
  bad == 0, ringbuf drop == 0, bad_events == 0, inflight_left <= iodepth
  G5: matched/pop within 10% of 1/N
Only the Python standard library is used.
"""
import argparse
import csv
import glob
import json
import os
import re
import statistics as st
import sys

BOOT_IOS = 151                  # requests outside fio: guest boot (150) + shutdown (1)
STAGES = ["k2p", "p2s", "s2d", "d2p", "p2n"]


# ---------------------------------------------------------------- readers

def read_fio(path):
    j = json.load(open(path))
    rd = j["jobs"][0]["read"]
    du = j.get("disk_util") or [{}]
    pct = rd.get("clat_ns", {}).get("percentile", {})

    def p(k):
        v = pct.get(k)
        return v / 1000.0 if v is not None else None

    return {
        "iops": rd["iops"],
        "bw_kib": rd.get("bw"),
        "total_ios": rd["total_ios"],
        "merges": du[0].get("read_merges", 0),
        "lat_mean_us": rd.get("lat_ns", {}).get("mean", 0) / 1000.0,
        "clat_p50_us": p("50.000000"),
        "clat_p99_us": p("99.000000"),
        "clat_p999_us": p("99.900000"),
    }


FINAL_KV = re.compile(r"(\w+)=([-\d.]+)")


def read_tracer(path):
    """Collect key=value pairs from the FINAL lines and the stage table."""
    out = {"stage_mean": {}}
    if not os.path.exists(path):
        return out
    for line in open(path, errors="replace"):
        if not line.startswith("FINAL"):
            continue
        parts = line.split()
        if len(parts) == 6 and parts[1] in STAGES:            # stage table row
            out["stage_mean"][parts[1]] = (int(parts[2]), int(parts[3]))
            continue
        if "check:" in line:
            m = re.search(r"= (-?\d+) ns", line)
            out["check_ns"] = int(m.group(1)) if m else None
        for k, v in FINAL_KV.findall(line):
            if k not in out:                                  # first one wins
                out[k] = float(v) if "." in v else int(v)
    return out


# pidstat -t data line: ... UID TGID TID %usr %system %guest [%wait] %CPU CPU Command
PIDSTAT = re.compile(r"\s(\d+)\s+(\d+|-)\s+(\d+|-)\s+((?:[\d.]+\s+){4,5})(\d+)\s+(.+?)\s*$")


def read_pidstat(path, last_n):
    """Mean %CPU of the QEMU process, its iothread and its vCPUs (summed) over
    the last `last_n` one-second samples, i.e. roughly the measured fio run."""
    if not os.path.exists(path):
        return {}
    samples = []                 # one dict per second: total / io / vcpu
    cur = None
    for line in open(path, errors="replace"):
        m = PIDSTAT.search(line)
        if not m:
            continue
        tid, cmd = m.group(3), m.group(6)
        cpu = float(m.group(4).split()[-1])
        if tid == "-":                           # process line starts a new sample
            cur = {"total": cpu, "io": 0.0, "vcpu": 0.0}
            samples.append(cur)
        elif cur is not None:
            name = cmd.lstrip("|_")
            if name.startswith("IO "):
                cur["io"] += cpu
            elif name.startswith("CPU ") and "KVM" in name:
                cur["vcpu"] += cpu
    samples = samples[-last_n:] if last_n else samples
    if not samples:
        return {}
    return {f"cpu_{k}": round(st.mean(s[k] for s in samples), 1)
            for k in ("total", "io", "vcpu")}


def read_hist(path):
    h = {}
    if not os.path.exists(path):
        return h
    for r in csv.DictReader(open(path)):
        h.setdefault(r["stage"], {})[int(r["bucket"])] = (int(r["lo_ns"]), int(r["count"]))
    return h


def bucket_lo(i):
    if i < 4:
        return i
    e, sub = i // 4 + 1, i % 4
    return (1 << e) + sub * (1 << (e - 2))


def quantile(hb, q):
    """hb: {bucket: (lo, count)}; linear interpolation inside the bucket (ns)."""
    total = sum(c for _, c in hb.values())
    if not total:
        return None
    target, acc = q * total, 0
    for b in sorted(hb):
        lo, c = hb[b]
        if acc + c >= target:
            hi = bucket_lo(b + 1)
            return lo + (hi - lo) * (target - acc) / c
        acc += c
    return float(bucket_lo(max(hb)))


# ---------------------------------------------------------------- per run

def parse_run(rdir):
    meta = json.load(open(os.path.join(rdir, "meta.json")))
    c = meta["config"]
    row = {"run": f"r{meta['round']}/{c['id']}", "round": meta["round"], "id": c["id"],
           "group": c["group"], "probes": c["probes"], "sample_n": c["sample_n"],
           "lat_ns": c["lat_ns"], "iodepth": c["iodepth"], "status": meta["status"]}
    if meta["status"] != "ok":
        row["checks"] = "run failed: " + str(meta.get("error"))
        return row, {}

    f = read_fio(os.path.join(rdir, "fio.json"))
    w = read_fio(os.path.join(rdir, "warmup.json"))
    row.update(f)
    n = f["total_ios"] or 1
    row["irq_per_req"] = round(meta["guest_irqs"] / n, 4) if meta.get("guest_irqs") is not None else None
    row["exit_per_req"] = round(meta["kvm_exits"] / n, 4) if meta.get("kvm_exits") is not None else None
    row.update(read_pidstat(os.path.join(rdir, "pidstat.txt"), int(meta["runtime"])))
    if "trace_bin_bytes" in meta:
        row["trace_mb"] = round(meta["trace_bin_bytes"] / 1e6, 1)

    problems = []
    if c["group"] in ("G2", "G3", "G4", "G5"):
        t = read_tracer(os.path.join(rdir, "tracer.log"))
        expect = (f["total_ios"] - f["merges"]) + (w["total_ios"] - w["merges"]) + BOOT_IOS
        push = t.get("push")
        row["a1_push"] = push
        row["a1_matched"] = t.get("matched")
        row["push_minus_expected"] = None if push is None else push - expect
        if push is None:
            problems.append("no FINAL line in tracer.log")
        else:
            if abs(push - expect) > 5:
                problems.append(f"push {push} != fio {expect}")
            for k in ("bad", "drop", "bad_events"):
                if t.get(k, 0):
                    problems.append(f"{k}={t[k]}")
            if t.get("inflight_left", 0) > c["iodepth"]:
                problems.append(f"inflight_left={t['inflight_left']}")
            if t.get("check_ns") not in (None, 0):
                problems.append(f"stage sum check {t['check_ns']} ns")
            if c["group"] == "G5" and t.get("pop"):
                ratio = t["matched"] / t["pop"]
                row["sample_ratio"] = round(ratio, 4)
                if abs(ratio * c["sample_n"] - 1) > 0.10:
                    problems.append(f"matched/pop {ratio:.4f} vs 1/{c['sample_n']}")
        for s in STAGES:
            cnt, mean = t["stage_mean"].get(s, (0, 0))
            row[f"{s}_count"] = cnt
            row[f"{s}_mean_ns"] = mean if cnt else None
    row["checks"] = "; ".join(problems) if problems else "ok"
    return row, read_hist(os.path.join(rdir, "hist.csv"))


# ---------------------------------------------------------------- main

def write_csv(path, rows, first=()):
    keys = list(first)
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(path, "w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=keys)
        wr.writeheader()
        wr.writerows(rows)


def mean_sd(vals):
    vals = [v for v in vals if v is not None]
    if not vals:
        return None, None
    return st.mean(vals), (st.stdev(vals) if len(vals) > 1 else 0.0)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("raw", help="results/raw/<dir> written by run_matrix.py")
    ap.add_argument("--out", help="default: results/summary/<dir>")
    args = ap.parse_args()

    raw = args.raw.rstrip("/")
    obs = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out = args.out or os.path.join(obs, "results", "summary", os.path.basename(raw))
    os.makedirs(out, exist_ok=True)

    runs, hists = [], {}
    for mpath in sorted(glob.glob(os.path.join(raw, "r*", "*", "meta.json"))):
        row, h = parse_run(os.path.dirname(mpath))
        runs.append(row)
        if row["status"] == "ok":
            agg = hists.setdefault(row["id"], {})
            for s, hb in h.items():
                for b, (lo, cnt) in hb.items():
                    old = agg.setdefault(s, {}).get(b, (lo, 0))
                    agg[s][b] = (lo, old[1] + cnt)
    if not runs:
        sys.exit(f"no runs found under {raw}")
    write_csv(os.path.join(out, "runs.csv"), runs,
              first=["id", "round", "group", "probes", "sample_n", "lat_ns", "iodepth",
                     "status", "checks"])

    # per config, over rounds
    ok = [r for r in runs if r["status"] == "ok"]
    configs = {}
    for r in ok:
        configs.setdefault(r["id"], []).append(r)
    base = {}                                   # (lat, qd) -> G0 mean IOPS / p99
    for cid, rs in configs.items():
        if rs[0]["group"] == "G0":
            base[(rs[0]["lat_ns"], rs[0]["iodepth"])] = (
                mean_sd([r["iops"] for r in rs])[0], mean_sd([r["clat_p99_us"] for r in rs])[0])
    summary = []
    for cid, rs in sorted(configs.items()):
        r0 = rs[0]
        s = {k: r0[k] for k in ("id", "group", "probes", "sample_n", "lat_ns", "iodepth")}
        s["n"] = len(rs)
        s["checks_failed"] = sum(1 for r in rs if r["checks"] != "ok")
        for k in ("iops", "clat_p50_us", "clat_p99_us", "lat_mean_us", "irq_per_req",
                  "exit_per_req", "cpu_total", "cpu_io", "cpu_vcpu"):
            m, sd = mean_sd([r.get(k) for r in rs])
            s[f"{k}_mean"] = None if m is None else round(m, 3)
            s[f"{k}_sd"] = None if sd is None else round(sd, 3)
        b = base.get((r0["lat_ns"], r0["iodepth"]))
        if b and b[0] and s["iops_mean"] is not None:
            s["iops_overhead_pct"] = round((b[0] - s["iops_mean"]) / b[0] * 100, 2)
            if b[1] and s["clat_p99_us_mean"] is not None:
                s["p99_overhead_pct"] = round((s["clat_p99_us_mean"] - b[1]) / b[1] * 100, 2)
        summary.append(s)
    write_csv(os.path.join(out, "summary.csv"), summary)

    # stages (merged histogram) + merged hist for plotting
    stages, hrows = [], []
    for cid, agg in sorted(hists.items()):
        rs = configs[cid]
        for stg in STAGES:
            hb = agg.get(stg, {})
            cnt = sum(c for _, c in hb.values())
            if not cnt:
                continue
            means = [(r[f"{stg}_mean_ns"], r[f"{stg}_count"])
                     for r in rs if r.get(f"{stg}_mean_ns")]          # weighted by count
            stages.append({"id": cid, "group": rs[0]["group"], "probes": rs[0]["probes"],
                           "sample_n": rs[0]["sample_n"], "lat_ns": rs[0]["lat_ns"],
                           "iodepth": rs[0]["iodepth"], "stage": stg, "count": cnt,
                           "mean_ns": (round(sum(m * k for m, k in means) /
                                             sum(k for _, k in means)) if means else None),
                           "p50_ns": round(quantile(hb, 0.50)),
                           "p90_ns": round(quantile(hb, 0.90)),
                           "p99_ns": round(quantile(hb, 0.99))})
            for b2 in sorted(hb):
                hrows.append({"id": cid, "stage": stg, "bucket": b2,
                              "lo_ns": hb[b2][0], "count": hb[b2][1]})
    if stages:
        write_csv(os.path.join(out, "stages.csv"), stages)
        write_csv(os.path.join(out, "hist.csv"), hrows)

    # console report
    print(f"{len(runs)} runs ({len(ok)} ok) -> {out}")
    print(f"{'config':<22}{'n':>3}{'IOPS':>9}{'sd':>7}{'ovh%':>7}{'p99us':>8}"
          f"{'irq/req':>8}{'exit/req':>9}{'cpuIO%':>7}  checks")
    for s in summary:
        def f(k, fmt):
            v = s.get(k)
            width = int(fmt.split(".")[0])
            return format(v, fmt) if v is not None else "-".rjust(width)
        print(f"{s['id']:<22}{s['n']:>3}{f('iops_mean', '9.0f')}{f('iops_sd', '7.0f')}"
              f"{f('iops_overhead_pct', '7.1f')}{f('clat_p99_us_mean', '8.0f')}"
              f"{f('irq_per_req_mean', '8.3f')}{f('exit_per_req_mean', '9.3f')}"
              f"{f('cpu_io_mean', '7.1f')}  "
              f"{'ok' if not s['checks_failed'] else str(s['checks_failed']) + ' failed'}")
    bad = [r for r in runs if r["checks"] != "ok"]
    if bad:
        print("\nruns with problems:")
        for r in bad:
            print(f"  r{r['round']} {r['id']}: {r['checks']}")
    else:
        print("\nall checks ok")


if __name__ == "__main__":
    main()
