#!/usr/bin/env python3
"""Draw the C1 figures, with and without an iothread, with SciencePlots (science + ieee).

usage: python3 vmm-ext/control/c1/plot_c1.py <c1 dir> <c1 no-iothread dir> <out dir> [--latex]

Each input dir is a c1.sh run that c1_analyze.py has gone over (events.csv, ctrl.csv).
Writes three PDFs into <out dir>:
  fig_c1_stall.pdf  largest gap between guest I/O completions around each event,
                    next to windows of the same length with no event (control)
  fig_c1_cmd.pdf    duration of the bpftime attach / detach command
  fig_c1_order.pdf  the stall of every attach, by round and by its order in the round
Points are single events, bars their median. stall_ms cannot go below 1 ms (fio's
per-I/O log has 1 ms resolution), so 1 ms means no gap was seen.
Needs: pip install SciencePlots (and a LaTeX install only with --latex).
"""
import argparse
import csv
import os
import statistics

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LogNorm
from matplotlib.ticker import NullFormatter

KINDS = [("attach_cold", "first attach", "#0072B2"),
         ("attach_warm", "later attach", "#D55E00"),
         ("detach", "detach", "#009E73"),
         ("ctrl", "no event (control)", "#999999")]


def load(d):
    def rd(name):
        with open(os.path.join(d, name)) as f:
            return list(csv.DictReader(f))
    ev = rd("events.csv")
    for r in rd("ctrl.csv"):
        r["kind"] = "ctrl"
        ev.append(r)
    for r in ev:
        r["vcpus"], r["round"] = int(r["vcpus"]), int(r["round"])
        for k in ("cmd_ms", "stall_ms", "maxlat_us"):
            if r.get(k) not in (None, ""):
                r[k] = float(r[k])
    return ev


def strips(ax, ev, field, kinds):
    vs = sorted({r["vcpus"] for r in ev})
    w = 0.8 / len(kinds)
    for si, (k, label, color) in enumerate(kinds):
        for xi, v in enumerate(vs):
            y = [r[field] for r in ev if r["kind"] == k and r["vcpus"] == v]
            x0 = xi - 0.4 + w * (si + 0.5)
            ax.scatter([x0 + ((j * 7) % 11 - 5) * w * 0.06 for j in range(len(y))], y,
                       s=4, color=color, alpha=0.6, linewidths=0,
                       label=label if xi == 0 else None, zorder=3)
            if y:
                ax.plot([x0 - w * 0.4, x0 + w * 0.4], [statistics.median(y)] * 2,
                        color="black", ls="-", lw=1.0, zorder=4)
    ax.set_xticks(range(len(vs)), [f"{v} vCPU" for v in vs])
    ax.set_xlim(-0.5, len(vs) - 0.5)
    ax.set_yscale("log")
    ax.minorticks_off()
    ax.tick_params(axis="x", which="both", top=False, bottom=False)


def titles(on, off):
    n = lambda ev: len({r["round"] for r in ev if r["kind"] != "ctrl"})
    return [f"with iothread ({n(on)} rounds)", f"without iothread ({n(off)} rounds)"]


def fig_metric(on, off, field, ylabel, kinds, ticks, path):
    fig, axes = plt.subplots(1, 2, figsize=(7.16, 2.6), sharey=True)
    for ax, ev, t in zip(axes, (on, off), titles(on, off)):
        strips(ax, ev, field, kinds)
        ax.set_title(t, loc="left")
    axes[0].set_yticks(ticks, [f"{t:g}" for t in ticks])
    axes[0].yaxis.set_minor_formatter(NullFormatter())
    axes[0].set_ylabel(ylabel)
    axes[1].legend(loc="upper left", bbox_to_anchor=(1.0, 1.0), frameon=False,
                   markerscale=2.5, handletextpad=0.2)
    fig.savefig(path)
    plt.close(fig)
    print("wrote", path)


def fig_order(on, off, path):
    vs = sorted({r["vcpus"] for r in on + off})
    fig, axes = plt.subplots(2, len(vs), figsize=(7.16, 3.6), sharex=True,
                             gridspec_kw={"height_ratios": [
                                 len({r["round"] for r in on if r["kind"] != "ctrl"}),
                                 len({r["round"] for r in off if r["kind"] != "ctrl"})]})
    norm = LogNorm(1, 100)
    for row, (ev, t) in enumerate(zip((on, off), titles(on, off))):
        att = [r for r in ev if r["kind"] in ("attach_cold", "attach_warm")]
        rounds = sorted({r["round"] for r in att})
        for col, v in enumerate(vs):
            ax = axes[row][col]
            grid = []
            for rd in rounds:
                seq = sorted((r for r in att if r["vcpus"] == v and r["round"] == rd),
                             key=lambda r: r["idx"])
                grid.append([min(max(r["stall_ms"], 1), 100) for r in seq])
            im = ax.imshow(grid, aspect="auto", cmap="viridis", norm=norm,
                           interpolation="nearest",
                           extent=(0.5, len(grid[0]) + 0.5, len(rounds) + 0.5, 0.5))
            ax.set_yticks([1, len(rounds)])
            ax.minorticks_off()
            ax.tick_params(which="both", top=False, right=False)
            if row == 0:
                ax.set_title(f"{v} vCPU")
            if col == 0:
                ax.set_ylabel(f"{t.split(' (')[0]}\nround")
            if row == 1:
                ax.set_xticks([1, 5, 10])
                ax.set_xlabel("attach order in round")
    cb = fig.colorbar(im, ax=axes, fraction=0.025, pad=0.02)
    cb.set_label("stall (ms, 1 = none)")
    fig.savefig(path)
    plt.close(fig)
    print("wrote", path)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("on", help="c1.sh output dir with an iothread")
    ap.add_argument("off", help="c1.sh output dir without an iothread (IOTHREADS=0)")
    ap.add_argument("out", help="where to write the figures")
    ap.add_argument("--latex", action="store_true", help="use LaTeX text rendering")
    args = ap.parse_args()
    import scienceplots  # noqa: F401  registers the 'science' and 'ieee' styles
    on, off = load(args.on), load(args.off)
    os.makedirs(args.out, exist_ok=True)
    with plt.style.context(["science", "ieee"] + ([] if args.latex else ["no-latex"])):
        plt.rcParams["figure.constrained_layout.use"] = True
        fig_metric(on, off, "stall_ms", "largest I/O gap (ms)", KINDS, [1, 2, 5, 10, 20, 50, 100],
                   os.path.join(args.out, "fig_c1_stall.pdf"))
        fig_metric(on, off, "cmd_ms", "command time (ms)", KINDS[:3], [10, 20, 50, 100, 200],
                   os.path.join(args.out, "fig_c1_cmd.pdf"))
        fig_order(on, off, os.path.join(args.out, "fig_c1_order.pdf"))


if __name__ == "__main__":
    main()
