#!/usr/bin/env python3
"""Compare two baseline runs of the same batch (before and after the long experiments).

usage: python3 vmm-ext/baseline/drift.py <run dir before> <run dir after> [--limit 5]

For each Table 3 row and environment, and for the MPK cost per uprobe hit, prints the
median of the per-round values in both runs and the change in percent. A change larger
than --limit percent is marked DRIFT: the machine did not stay the same across the batch.
"""
import argparse
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from plot_baseline import ROWS, collect  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("before")
    ap.add_argument("after")
    ap.add_argument("--limit", type=float, default=5.0, help="percent (default 5)")
    args = ap.parse_args()
    a, b = collect(args.before), collect(args.after)
    for run, path in ((a, args.before), (b, args.after)):
        if not run["n_rounds"]:
            sys.exit(f"no round* directories under {path}")
    rows = []
    for key, label, _, _ in ROWS:
        for env in ("kernel", "bpftime"):
            if key in a["t3"][env] and key in b["t3"][env]:
                rows.append((f"{label}, {env}", a["t3"][env][key], b["t3"][env][key]))
    up = "__bench_uprobe"
    if up in a["mpk_inv"] and up in b["mpk_inv"]:
        rows.append(("MPK cost per uprobe hit", a["mpk_inv"][up], b["mpk_inv"][up]))
    print(f"# Baseline drift: {os.path.basename(args.before.rstrip('/'))} -> "
          f"{os.path.basename(args.after.rstrip('/'))}\n")
    print(f"Rounds: {a['n_rounds']} before, {b['n_rounds']} after. "
          f"Medians of per-round values in ns. Limit: {args.limit:g}%.\n")
    for run, name in ((a, "before"), (b, "after")):
        up = run["t3"]["bpftime"].get("uprobe", [])
        if up and statistics.median(up) < 10:
            print(f"**WARNING: bpftime uprobe median {statistics.median(up):.2f} ns in the {name} run: "
                  "the userspace probes did not fire, so its bpftime rows are invalid.**\n")
    print("| Item | Before | After | Change | Status |")
    print("|---|---|---|---|---|")
    drifted = 0
    for name, va, vb in rows:
        ma, mb = statistics.median(va), statistics.median(vb)
        change = (mb - ma) / ma * 100 if ma else float("nan")
        bad = abs(change) > args.limit
        drifted += bad
        print(f"| {name} | {ma:.2f} | {mb:.2f} | {change:+.1f}% | {'DRIFT' if bad else 'ok'} |")
    print(f"\n{drifted} of {len(rows)} items changed by more than {args.limit:g}%.")


if __name__ == "__main__":
    main()
