#!/usr/bin/env python3
"""Summarize run_rounds.sh output and compare it with Table 3 of the bpftime OSDI'25 paper.

usage: python3 vmm-ext/baseline/summarize_results.py <run dir> [> summary.md]

How the paper's Table 3 rows map onto the repo benchmarks (checked against the
numbers in benchmark/uprobe/example_results.md and benchmark/syscall/README.md):
  * uprobe / uretprobe rows      = __bench_uprobe / __bench_uretprobe as reported
  * memory and map rows          = (__bench_X - __bench_uprobe) / 1000, because each
                                   probe hit runs the helper 1000 times in a loop
  * syscall tracepoint row       = traced time per syscall - native time per syscall
"""
import glob
import json
import os
import statistics
import sys

# Paper Table 3, in ns: (kernel eBPF, bpftime)
PAPER = {
    "Uprobe": (2561.57, 190.02),
    "Uretprobe": (3019.45, 187.10),
    "Syscall Tracepoint": (151, 232),
    "User memory read": (23.3, 1.5),
    "User memory write": (23.9, 1.4),
    "hash_map_update": (50.8, 23.8),
    "hash_map_delete": (19.5, 10.1),
    "hash_map_lookup": (9.8, 22.0),
}

# Table 3 row -> benchmark function whose per-op cost is derived by subtracting one uprobe hit
PER_OP_ROWS = {
    "User memory read": "__bench_read",
    "User memory write": "__bench_write",
    "hash_map_update": "__bench_hash_map_update",
    "hash_map_delete": "__bench_hash_map_delete",
    "hash_map_lookup": "__bench_hash_map_lookup",
}
LOOP = 1000


def load(path):
    with open(path) as f:
        return json.load(f)


def metric_means(section):
    """{metric: mean of raw_values} for one environment of one round."""
    out = {}
    for name, val in section.items():
        if isinstance(val, dict) and "raw_values" in val and val["raw_values"]:
            out[name] = statistics.mean(val["raw_values"])
    return out


def table3_for_env(up, sys_res, env):
    """Derive the Table 3 rows for one environment ('kernel' or 'bpftime') of one round."""
    rows = {}
    if not up:
        return rows
    uprobe = up.get("__bench_uprobe")
    if uprobe is not None:
        rows["Uprobe"] = uprobe
    if "__bench_uretprobe" in up:
        rows["Uretprobe"] = up["__bench_uretprobe"]
    for row, func in PER_OP_ROWS.items():
        if func in up and uprobe is not None:
            rows[row] = (up[func] - uprobe) / LOOP
    key = "kernel_tracepoint" if env == "kernel" else "userspace_syscall"
    native = sys_res.get("native", {}).get("avg")
    traced = sys_res.get(key, {}).get("avg")
    if native is not None and traced is not None:
        rows["Syscall Tracepoint"] = traced - native
    return rows


def spread(values):
    if not values:
        return None
    med = statistics.median(values)
    return med, min(values), max(values)


def fmt(s):
    if s is None:
        return "n/a"
    med, lo, hi = s
    return f"{med:.2f} [{lo:.2f}, {hi:.2f}]"


def ratio(kernel, bpftime):
    if kernel is None or bpftime is None or bpftime == 0:
        return "n/a"
    return f"{kernel / bpftime:.2f}x"


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    run_dir = sys.argv[1]
    rounds = sorted(glob.glob(os.path.join(run_dir, "round*")),
                    key=lambda p: int(p.rsplit("round", 1)[1]))
    if not rounds:
        sys.exit(f"no round* directories under {run_dir}")

    t3 = {"kernel": {}, "bpftime": {}}
    mpk = {"mpk": {}, "standard": {}}
    native = []
    per_round = []
    for rd in rounds:
        order_path = os.path.join(rd, "order.txt")
        order = open(order_path).read().strip() if os.path.exists(order_path) else "normal"
        row = {"round": os.path.basename(rd), "order": order}
        up = load(os.path.join(rd, "uprobe.json"))
        sys_files = glob.glob(os.path.join(rd, "syscall_benchmark_results_*.json"))
        sys_res = load(sys_files[0]).get("results", {}) if sys_files else {}
        if "native" in sys_res and "avg" in sys_res["native"]:
            native.append(sys_res["native"]["avg"])
        envs = {"kernel": metric_means(up.get("kernel_uprobe", {})),
                "bpftime": metric_means(up.get("userspace_uprobe", {}))}
        for env, means in envs.items():
            derived = table3_for_env(means, sys_res, env)
            for name, v in derived.items():
                t3[env].setdefault(name, []).append(v)
            row[f"uprobe_{env}"] = derived.get("Uprobe")
        mpk_path = os.path.join(rd, "mpk.json")
        if os.path.exists(mpk_path):
            m = load(mpk_path)
            means = {env: metric_means(m.get(env, {})) for env in mpk}
            for env in mpk:
                for name, v in means[env].items():
                    mpk[env].setdefault(name, []).append(v)
            for func in ("__bench_uprobe", "__bench_hash_map_lookup"):
                a, b = means["mpk"].get(func), means["standard"].get(func)
                row[f"mpk_diff{func}"] = (a - b) if a is not None and b is not None else None
        per_round.append(row)

    print(f"# bpftime micro-benchmark reproduction: {os.path.basename(run_dir.rstrip('/'))}\n")
    for meta in ("commit.txt", "env.txt", "git-status.txt"):
        p = os.path.join(run_dir, meta)
        if os.path.exists(p):
            print(f"**{meta}**\n```\n{open(p).read().strip()}\n```\n")
    print(f"Rounds: {len(rounds)}. Cells show median of per-round means [min, max] in ns.\n")
    up = t3["bpftime"].get("Uprobe", [])
    if up and statistics.median(up) < 10:
        print(f"**WARNING: bpftime uprobe median {statistics.median(up):.2f} ns. A uprobe costs far more "
              "than a plain call, so the userspace probes did not fire and every bpftime number below "
              "is invalid. See vmm-ext/baseline/README.md.**\n")

    print("## Table 3 comparison\n")
    print("| Operation | Paper kernel | Paper bpftime | Paper kernel/bpftime "
          "| Ours kernel | Ours bpftime | Ours kernel/bpftime |")
    print("|---|---|---|---|---|---|---|")
    for row, (pk, pb) in PAPER.items():
        k = spread(t3["kernel"].get(row, []))
        b = spread(t3["bpftime"].get(row, []))
        print(f"| {row} | {pk} | {pb} | {ratio(pk, pb)} | {fmt(k)} | {fmt(b)} "
              f"| {ratio(k[0] if k else None, b[0] if b else None)} |")
    if native:
        print(f"\nNative syscall time (subtracted above): {fmt(spread(native))} ns\n")

    if mpk["mpk"]:
        print("## MPK on vs off (bpftime, raw benchmark function time)\n")
        print("| Function | MPK | Standard | MPK - Standard (median) |")
        print("|---|---|---|---|")
        for name in sorted(mpk["mpk"]):
            a = spread(mpk["mpk"][name])
            s = spread(mpk["standard"].get(name, []))
            if a and s:
                diff = a[0] - s[0]
                print(f"| {name} | {fmt(a)} | {fmt(s)} | {diff:+.2f} ({diff / s[0] * 100:+.1f}%) |")

    print("\n## Per-round check (order effect)\n")
    print("normal = kernel before bpftime and MPK before standard, reverse = the opposite.\n")
    print("| Round | Order | Uprobe kernel | Uprobe bpftime | MPK - std, __bench_uprobe "
          "| MPK - std, __bench_hash_map_lookup |")
    print("|---|---|---|---|---|---|")
    num = lambda v: "n/a" if v is None else f"{v:.2f}"
    for r in per_round:
        print(f"| {r['round']} | {r['order']} | {num(r.get('uprobe_kernel'))} | {num(r.get('uprobe_bpftime'))} "
              f"| {num(r.get('mpk_diff__bench_uprobe'))} | {num(r.get('mpk_diff__bench_hash_map_lookup'))} |")


if __name__ == "__main__":
    main()
