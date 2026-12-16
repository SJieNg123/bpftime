#!/usr/bin/env python3
"""Draw the C2 neighbour-tax figure with SciencePlots (science + ieee), like the baseline figures.

usage: python3 vmm-ext/control/c2/plot_c2.py <c2 OUT dir> [--latex]

Reads <OUT dir>/c2.csv (c2_analyze.py) and writes <OUT dir>/fig_c2_ieee.pdf:
  left   IOPS, right  p99 completion latency, each as % of the same VMs' mean under N0
  per group: VM1 (the only traced VM) and VM2..N (neighbours, same QEMU binary)
Points are single fio runs (one per VM and round), bars their median.
Needs: pip install SciencePlots (and a LaTeX install only with --latex).
"""
import argparse
import csv
import os
import statistics

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

GROUPS = [("N0", "N0\nno tracing"),
          ("N1", "N1\nbpftrace,\nall + filter"),
          ("N2", "N2\nbpftrace -p"),
          ("N3", "N3\nbpftime")]
WHO = [("vm1", "VM1 (traced)", "#0072B2", "o"),
       ("nb", "VM2..N (neighbours)", "#D55E00", "^")]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("out", help="c2.sh output dir (with c2.csv)")
    ap.add_argument("--latex", action="store_true", help="use LaTeX text rendering")
    args = ap.parse_args()
    import scienceplots  # noqa: F401  registers the 'science' and 'ieee' styles
    with open(os.path.join(args.out, "c2.csv")) as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["who"] = "vm1" if r["vm"] == "1" else "nb"
    groups = [g for g in GROUPS if any(r["group"] == g[0] for r in rows)]
    nr = len({r["round"] for r in rows})
    nvm = len({r["vm"] for r in rows})
    with plt.style.context(["science", "ieee"] + ([] if args.latex else ["no-latex"])):
        plt.rcParams["figure.constrained_layout.use"] = True
        fig, axes = plt.subplots(1, 2, figsize=(7.16, 2.6))
        for ax, key, ylabel in ((axes[0], "iops", "IOPS (\\% of N0)" if args.latex else "IOPS (% of N0)"),
                                (axes[1], "p99_us", "p99 latency (\\% of N0)" if args.latex else "p99 latency (% of N0)")):
            for k, (who, label, color, marker) in enumerate(WHO):
                base = statistics.mean(float(r[key]) for r in rows
                                       if r["group"] == "N0" and r["who"] == who)
                for xi, (g, _) in enumerate(groups):
                    y = [float(r[key]) / base * 100 for r in rows
                         if r["group"] == g and r["who"] == who]
                    x0 = xi + (k - 0.5) * 0.36
                    ax.scatter([x0 + ((j * 7) % 11 - 5) * 0.012 for j in range(len(y))], y,
                               s=6, marker=marker, color=color, alpha=0.6, linewidths=0,
                               zorder=3, label=label if xi == 0 else None)
                    ax.plot([x0 - 0.13, x0 + 0.13], [statistics.median(y)] * 2,
                            color="black", ls="-", lw=1.0, zorder=4)
            ax.axhline(100, color="0.6", ls="-", lw=0.6, zorder=1)
            ax.set_xticks(range(len(groups)), [lb for _, lb in groups])
            ax.set_xlim(-0.5, len(groups) - 0.5)
            ax.tick_params(axis="x", which="both", top=False, bottom=False)
            ax.set_ylabel(ylabel)
        axes[0].set_title(f"{nvm} VMs, only VM1 traced ({nr} rounds)", loc="left")
        axes[1].legend(loc="upper left", frameon=False, markerscale=2, handletextpad=0.2)
        path = os.path.join(args.out, "fig_c2_ieee.pdf")
        fig.savefig(path)
        plt.close(fig)
    print("wrote", path)


if __name__ == "__main__":
    main()
