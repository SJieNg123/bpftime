#!/usr/bin/env python3
"""
plot.py - draw the 5 figures of the A1 manual from parse.py output.

usage:  ./scripts/plot.py results/summary/<dir> [--latex | --plain]

style: SciencePlots 'science' + 'ieee' (pip install SciencePlots).
  default  uses 'no-latex' (no LaTeX installation needed)
  --latex  real LaTeX text rendering (needs texlive)
  --plain  plain matplotlib style (if SciencePlots is not installed)
reads summary.csv and stages.csv, writes PDF (vector, for the paper) and PNG
(quick look) into the same dir:
  fig1_iops_p99           G0..G5 IOPS and fio p99, one bar cluster per lat_ns
  fig2_probes             IOPS overhead vs number of probes (G1..G4)
  fig3_sampling           sampling: overhead (top) and p99 error vs G4 (bottom)
  fig4_breakdown          A1 stage medians (stacked) next to guest fio median latency
  fig5_cpu                QEMU process and iothread CPU usage
G1..G4 use their largest probe count, G5 uses sample_n=16 (or the smallest one).
Error bars are one standard deviation over rounds.
"""
import argparse
import csv
import os
import sys

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except ImportError:
    sys.exit("matplotlib is missing: sudo apt install -y python3-matplotlib")

STAGES = ["k2p", "p2s", "s2d", "d2p", "p2n"]
GROUPS = ["G0", "G1", "G2", "G3", "G4", "G5"]
# fixed categorical order (validated palette); G0 = baseline, neutral gray
SLOT = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]
GCOLOR = {"G0": "#8c8c8c", "G1": SLOT[0], "G2": SLOT[1], "G3": SLOT[2],
          "G4": SLOT[3], "G5": SLOT[4]}
SCOLOR = dict(zip(STAGES, SLOT))
GLABEL = {"G0": "G0 none", "G1": "G1 QEMU trace", "G2": "G2 kernel uprobe",
          "G3": "G3 bpftime rb", "G4": "G4 bpftime hist", "G5": "G5 bpftime sample"}
TEXT, GRID = "#191919", "#e6e6e6"
PANEL = (4.2, 3.0)              # inches per subplot; set_style() may change it
LATEX = False
LINE = {"lw": 2, "ms": 6, "markeredgecolor": "white", "markeredgewidth": 1.5}


def set_style(mode):
    """mode: 'science' (no LaTeX), 'latex' or 'plain'."""
    global PANEL, LATEX, LINE
    if mode in ("science", "latex"):
        try:
            import scienceplots  # noqa: F401  (registers the styles)
        except ImportError:
            sys.exit("SciencePlots is missing: pip install --user --break-system-packages "
                     "SciencePlots   (or run with --plain)")
        plt.style.use(["science", "ieee"] + ([] if mode == "latex" else ["no-latex"]))
        plt.rcParams.update({"legend.frameon": False, "savefig.dpi": 300,
                             "axes.axisbelow": True})
        PANEL, LATEX = (3.3, 2.4), mode == "latex"
        LINE = {"lw": 1.2, "ms": 4, "markeredgecolor": "white", "markeredgewidth": 0.8}
    else:
        plt.rcParams.update({
            "font.size": 9, "axes.edgecolor": "#b3b3b3", "axes.labelcolor": TEXT,
            "xtick.color": TEXT, "ytick.color": TEXT, "axes.grid": True,
            "axes.axisbelow": True, "grid.color": GRID, "grid.linewidth": 0.6,
            "axes.spines.top": False, "axes.spines.right": False, "legend.frameon": False,
        })


def T(s):
    """Escape text for LaTeX rendering."""
    return s.replace("%", r"\%").replace("_", r"\_") if LATEX else s


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def load(path):
    if not os.path.exists(path):
        return []
    rows = list(csv.DictReader(open(path)))
    for r in rows:
        for k in ("probes", "sample_n", "lat_ns", "iodepth"):
            r[k] = int(r[k])
    return rows


def rep_rows(summary):
    """(group, lat, qd) -> the row used in the per-group figures."""
    best = {}
    for r in summary:
        key = (r["group"], r["lat_ns"], r["iodepth"])
        cur = best.get(key)
        if r["group"] == "G5":
            score = (r["sample_n"] != 16, r["sample_n"])      # prefer 16, else smallest
            if cur is None or score < (cur["sample_n"] != 16, cur["sample_n"]):
                best[key] = r
        elif cur is None or r["probes"] > cur["probes"]:
            best[key] = r
    return best


def lat_label(ns):
    return f"lat {ns // 1000} us" if ns >= 1000 else f"lat {ns} ns"


def grid(nrows, ncols, w=None, h=None):
    w = PANEL[0] * (w or 1.0)
    h = PANEL[1] * (h or 1.0)
    fig, axes = plt.subplots(nrows, ncols, figsize=(w * ncols, h * nrows), squeeze=False)
    return fig, axes


def save(fig, out, name, title):
    fig.suptitle(T(title))
    fig.tight_layout()
    for ext in ("pdf", "png"):
        path = os.path.join(out, f"{name}.{ext}")
        fig.savefig(path)
        print("wrote", path)
    plt.close(fig)


# ---------------------------------------------------------------- figures

def fig1(summary, lats, qds, out):
    rep = rep_rows(summary)
    fig, axes = grid(2, len(qds), w=max(1.1, 0.55 * len(lats)))
    width = 0.8 / len(GROUPS)
    for j, qd in enumerate(qds):
        for i, (metric, ylabel) in enumerate((("iops", "IOPS"), ("clat_p99_us", "fio p99 (us)"))):
            ax = axes[i][j]
            for gi, g in enumerate(GROUPS):
                xs, ys, es = [], [], []
                for li, lat in enumerate(lats):
                    r = rep.get((g, lat, qd))
                    if r and num(r[f"{metric}_mean"]) is not None:
                        xs.append(li + (gi - (len(GROUPS) - 1) / 2) * width)
                        ys.append(num(r[f"{metric}_mean"]))
                        es.append(num(r[f"{metric}_sd"]) or 0)
                if xs:
                    ax.bar(xs, ys, width * 0.92, yerr=es, color=GCOLOR[g], label=GLABEL[g],
                           edgecolor="white", linewidth=0.8, error_kw={"lw": 0.8})
            ax.set_xticks(range(len(lats)), [lat_label(x) for x in lats])
            ax.grid(axis="x", visible=False)
            ax.set_ylabel(ylabel)
            ax.set_title(f"iodepth {qd}", fontsize=9)
    axes[0][-1].legend(fontsize=7, loc="upper left", bbox_to_anchor=(1.0, 1.0))
    save(fig, out, "fig1_iops_p99", "Fig 1  IOPS and p99 latency per group")


def fig2(summary, lats, qds, out):
    fig, axes = grid(len(qds), len(lats))
    for i, qd in enumerate(qds):
        for j, lat in enumerate(lats):
            ax = axes[i][j]
            for g in ("G1", "G2", "G3", "G4"):
                pts = sorted((r["probes"], num(r.get("iops_overhead_pct")))
                             for r in summary if r["group"] == g and r["lat_ns"] == lat
                             and r["iodepth"] == qd and num(r.get("iops_overhead_pct")) is not None)
                if pts:
                    ax.plot([p for p, _ in pts], [v for _, v in pts], "-o",
                            color=GCOLOR[g], label=GLABEL[g], **LINE)
            ax.axhline(0, color="#b3b3b3", lw=0.8)
            ax.set_xticks([1, 2, 4, 6])
            ax.set_xlabel("probes attached")
            ax.set_ylabel(T("IOPS overhead vs G0 (%)"))
            ax.set_title(f"{lat_label(lat)}, iodepth {qd}", fontsize=9)
    axes[0][-1].legend(fontsize=7, loc="upper left", bbox_to_anchor=(1.0, 1.0))
    save(fig, out, "fig2_probes", "Fig 2  Overhead vs number of probes")


def fig3(summary, stages, lats, qds, out):
    fig, axes = grid(2 * len(qds), len(lats), h=0.87)
    for i, qd in enumerate(qds):
        for j, lat in enumerate(lats):
            top, bot = axes[2 * i][j], axes[2 * i + 1][j]
            # sample_n = 1 is G4 (full tracing, hist mode) = ground truth
            g4 = [r for r in summary if r["group"] == "G4" and r["probes"] == 6
                  and r["lat_ns"] == lat and r["iodepth"] == qd]
            g5 = [r for r in summary if r["group"] == "G5"
                  and r["lat_ns"] == lat and r["iodepth"] == qd]
            pts = sorted([(1, r) for r in g4] + [(r["sample_n"], r) for r in g5],
                         key=lambda t: t[0])
            pts = [(n, r) for n, r in pts if num(r.get("iops_overhead_pct")) is not None]
            if pts:
                top.plot([n for n, _ in pts], [num(r["iops_overhead_pct"]) for _, r in pts],
                         "-o", color=GCOLOR["G5"], **LINE)
            top.axhline(0, color="#b3b3b3", lw=0.8)
            top.set_ylabel(T("IOPS overhead (%)"))
            top.set_title(f"{lat_label(lat)}, iodepth {qd}", fontsize=9)
            truth = {s["stage"]: num(s["p99_ns"]) for s in stages
                     if g4 and s["id"] == g4[0]["id"]}
            for stg in STAGES:
                e = []
                for r in sorted(g5, key=lambda r: r["sample_n"]):
                    p = [num(s["p99_ns"]) for s in stages
                         if s["id"] == r["id"] and s["stage"] == stg]
                    if p and truth.get(stg):
                        e.append((r["sample_n"], abs(p[0] - truth[stg]) / truth[stg] * 100))
                if e and truth.get(stg):
                    xs = [1] + [n for n, _ in e]
                    ys = [0.0] + [v for _, v in e]
                    bot.plot(xs, ys, "-o", color=SCOLOR[stg], label=stg, **LINE)
            bot.set_ylabel(T("p99 error vs G4 (%)"))
            for ax in (top, bot):
                ax.set_xscale("log", base=2)
                ax.set_xticks([1] + sorted({r["sample_n"] for r in g5}) or [1])
                ax.get_xaxis().set_major_formatter(matplotlib.ticker.FuncFormatter(
                    lambda v, _: "1 (G4)" if v == 1 else f"1/{int(v)}"))
            bot.set_xlabel("sampling rate")
    axes[1][-1].legend(fontsize=7, title="stage", title_fontsize=7,
                       loc="upper left", bbox_to_anchor=(1.0, 1.0))
    save(fig, out, "fig3_sampling", "Fig 3  Sampling trade-off (G4 = ground truth)")


def fig4(summary, stages, lats, qds, out):
    rep = rep_rows(summary)
    fig, axes = grid(len(qds), len(lats), w=1.15)
    for i, qd in enumerate(qds):
        for j, lat in enumerate(lats):
            ax = axes[i][j]
            ticks, labels = [], []
            x = 0
            for g in ("G2", "G3", "G4", "G5"):
                r = rep.get((g, lat, qd))
                if not r:
                    continue
                med = {s["stage"]: num(s["p50_ns"]) / 1000 for s in stages
                       if s["id"] == r["id"] and num(s["p50_ns"]) is not None}
                if not med:
                    continue
                bottom = 0.0
                for stg in STAGES:
                    v = med.get(stg, 0.0)
                    ax.bar(x, v, 0.6, bottom=bottom, color=SCOLOR[stg], edgecolor="white",
                           linewidth=1.0, label=stg if not ticks else None)
                    bottom += v
                fio = num(r.get("clat_p50_us_mean"))
                if fio is not None:
                    ax.bar(x + 0.65, fio, 0.6, color="#b3b3b3", edgecolor="white",
                           linewidth=1.0, label="guest fio p50" if not ticks else None)
                ticks.append(x + 0.32)
                labels.append(f"G5 1/{r['sample_n']}" if g == "G5" else g)
                x += 1.8
            ax.set_xticks(ticks, labels)
            ax.grid(axis="x", visible=False)
            ax.set_ylabel("latency (us)")
            ax.set_title(f"{lat_label(lat)}, iodepth {qd}", fontsize=9)
    axes[0][-1].legend(fontsize=7, loc="upper left", bbox_to_anchor=(1.0, 1.0))
    save(fig, out, "fig4_breakdown",
         "Fig 4  Stage medians (stacked) vs guest fio median")


def fig5(summary, lats, qds, out):
    rep = rep_rows(summary)
    fig, axes = grid(len(qds), len(lats), w=1.15)
    metrics = (("cpu_total", "QEMU process", SLOT[0]), ("cpu_io", "iothread", SLOT[1]))
    for i, qd in enumerate(qds):
        for j, lat in enumerate(lats):
            ax = axes[i][j]
            present = [g for g in GROUPS if rep.get((g, lat, qd))]
            for mi, (k, label, color) in enumerate(metrics):
                xs, ys, es = [], [], []
                for gi, g in enumerate(present):
                    r = rep[(g, lat, qd)]
                    if num(r.get(f"{k}_mean")) is not None:
                        xs.append(gi + (mi - 0.5) * 0.38)
                        ys.append(num(r[f"{k}_mean"]))
                        es.append(num(r.get(f"{k}_sd")) or 0)
                if xs:
                    ax.bar(xs, ys, 0.36, yerr=es, color=color, label=label,
                           edgecolor="white", linewidth=0.8, error_kw={"lw": 0.8})
            ax.set_xticks(range(len(present)), present)
            ax.grid(axis="x", visible=False)
            ax.set_ylabel(T("CPU (% of one core)"))
            ax.set_title(f"{lat_label(lat)}, iodepth {qd}", fontsize=9)
    axes[0][-1].legend(fontsize=7, loc="upper left", bbox_to_anchor=(1.0, 1.0))
    save(fig, out, "fig5_cpu", "Fig 5  QEMU CPU usage during the measured run")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir", help="results/summary/<dir> written by parse.py")
    m = ap.add_mutually_exclusive_group()
    m.add_argument("--latex", action="store_true", help="LaTeX text rendering")
    m.add_argument("--plain", action="store_true", help="no SciencePlots")
    args = ap.parse_args()
    set_style("latex" if args.latex else "plain" if args.plain else "science")
    d = args.dir
    summary = load(os.path.join(d, "summary.csv"))
    stages = load(os.path.join(d, "stages.csv"))
    if not summary:
        sys.exit(f"no summary.csv in {d} (run parse.py first)")
    lats = sorted({r["lat_ns"] for r in summary})
    qds = sorted({r["iodepth"] for r in summary})
    fig1(summary, lats, qds, d)
    fig2(summary, lats, qds, d)
    fig3(summary, stages, lats, qds, d)
    fig4(summary, stages, lats, qds, d)
    fig5(summary, lats, qds, d)


if __name__ == "__main__":
    main()
