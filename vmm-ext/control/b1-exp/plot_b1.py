#!/usr/bin/env python3
"""Draw the B-1 rule-change figure with SciencePlots (science + ieee), like the baseline figures.

usage: python3 vmm-ext/control/b1-exp/plot_b1.py <b1exp OUT dir> [--latex]

Reads <OUT dir>/changes.csv (analyze.py) and writes <OUT dir>/fig_b1_change.pdf:
  left   time the rule-change command took on the host, per method
  right  command start -> the guest's probe sees the new behaviour, rule on / rule off
Points are single rule changes, bars their median. The probe reads every 1 ms while
reads succeed and every 20 ms while they fail, so an effect time holds up to 1 ms
(rule on) or 20 ms (rule off) of probe wait.
Needs: pip install SciencePlots (and a LaTeX install only with --latex).
"""
import argparse
import csv
import os
import statistics

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.ticker import NullFormatter

METHODS = [("R1", "R1\nblkdebug", "#0072B2"),
           ("R3", "R3\nmap write", "#009E73"),
           ("R2", "R2\nprog swap\n(attach)", "#D55E00"),
           ("R4", "R4\nprog swap\n(agent)", "#CC79A7")]


def jit(n, w):
    return [((j * 7) % 11 - 5) * w / 10 for j in range(n)]


def strip(ax, rows, field, groups):
    for xi, (m, _, color) in enumerate(METHODS):
        for dx, d, marker in groups:
            y = [float(r[field]) for r in rows
                 if r["method"] == m and r[field] != "" and (d is None or r["dir"] == d)]
            if not y:
                continue
            x0 = xi + dx
            ax.scatter([x0 + j for j in jit(len(y), 0.14)], y, s=5, marker=marker,
                       color=color, alpha=0.6, linewidths=0, zorder=3)
            ax.plot([x0 - 0.12, x0 + 0.12], [statistics.median(y)] * 2, color="black", ls="-",
                    lw=1.0, zorder=4)
    ax.set_xticks(range(len(METHODS)), [lb for _, lb, _ in METHODS])
    ax.set_xlim(-0.5, len(METHODS) - 0.5)
    ax.set_yscale("log")
    ticks = [0.5, 1, 2, 5, 10, 20, 50, 100, 200]
    lo, hi = ax.get_ylim()
    ax.set_yticks([t for t in ticks if lo <= t <= hi], [f"{t:g}" for t in ticks if lo <= t <= hi])
    ax.yaxis.set_minor_formatter(NullFormatter())
    ax.tick_params(axis="x", which="both", top=False, bottom=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("out", help="b1-exp/run.sh output dir (with changes.csv)")
    ap.add_argument("--latex", action="store_true", help="use LaTeX text rendering")
    args = ap.parse_args()
    import scienceplots  # noqa: F401  registers the 'science' and 'ieee' styles
    with open(os.path.join(args.out, "changes.csv")) as f:
        rows = list(csv.DictReader(f))
    n = len({r["round"] for r in rows})
    with plt.style.context(["science", "ieee"] + ([] if args.latex else ["no-latex"])):
        plt.rcParams["figure.constrained_layout.use"] = True
        fig, (a, b) = plt.subplots(1, 2, figsize=(7.16, 2.8))
        strip(a, rows, "cmd_ms", [(0, None, "o")])
        a.set_ylabel("command time (ms)")
        a.set_title(f"rule-change command ({n} rounds)", loc="left")
        strip(b, rows, "effect_ms", [(-0.18, "on", "o"), (0.18, "off", "^")])
        b.set_ylabel("command start to guest sees it (ms)")
        b.set_title("effect in the guest", loc="left")
        b.legend(handles=[Line2D([], [], ls="", marker=mk, color="0.35", label=lb)
                          for mk, lb in (("o", "rule on (first EIO)"), ("^", "rule off (first OK)"))],
                 loc="upper left", frameon=False, handletextpad=0.2)
        path = os.path.join(args.out, "fig_b1_change.pdf")
        fig.savefig(path)
        plt.close(fig)
    print("wrote", path)


if __name__ == "__main__":
    main()
