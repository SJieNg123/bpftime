#!/usr/bin/env python3
"""Draw the bpftime baseline figures from run_rounds.sh output with SciencePlots.

usage: python3 vmm-ext/baseline/plot_baseline.py <run dir> [--latex]

Writes two PDFs into the run folder:
  fig_table3.pdf  cost per operation and kernel/bpftime ratio, ours vs Table 3 of the paper
  fig_mpk.pdf     time that MPK adds, per probe hit and per helper call
A round's value is that round's mean, as in summarize_results.py. Markers show the
median over rounds and whiskers the min and max (none when there is one round).
Needs: pip install SciencePlots (and a LaTeX install only with --latex).
"""
import argparse
import glob
import json
import os
import statistics

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

LOOP = 1000  # each probe hit runs the helper this many times in benchmark/uprobe
# (key, axis label, paper kernel ns, paper bpftime ns), paper values from Table 3
ROWS = [
    ("uprobe", "uprobe", 2561.57, 190.02),
    ("uretprobe", "uretprobe", 3019.45, 187.10),
    ("syscall", "syscall tracepoint", 151, 232),
    ("read", "user memory read", 23.3, 1.5),
    ("write", "user memory write", 23.9, 1.4),
    ("hash_update", "hash map update", 50.8, 23.8),
    ("hash_delete", "hash map delete", 19.5, 10.1),
    ("hash_lookup", "hash map lookup", 9.8, 22.0),
]
PER_OP = {"read": "__bench_read", "write": "__bench_write",
          "hash_update": "__bench_hash_map_update", "hash_delete": "__bench_hash_map_delete",
          "hash_lookup": "__bench_hash_map_lookup"}
INVOCATION = [("__bench_uprobe", "uprobe"), ("__bench_uretprobe", "uretprobe"),
              ("__bench_uprobe_uretprobe", "uprobe + uretprobe")]
HELPER = [(f"__bench_{m}_{op}", f"{name} {op}")
          for m, name in (("array_map", "array"), ("per_cpu_array_map", "per-CPU array"),
                          ("hash_map", "hash"), ("per_cpu_hash_map", "per-CPU hash"))
          for op in ("lookup", "update", "delete")]
HELPER += [("__bench_read", "memory read"), ("__bench_write", "memory write")]
KERNEL_C, BPFTIME_C, RATIO_C = "#D55E00", "#0072B2", "#333333"


def _load(path):
    with open(path) as f:
        return json.load(f)


def _means(section):
    return {k: statistics.mean(v["raw_values"]) for k, v in section.items()
            if isinstance(v, dict) and v.get("raw_values")}


def collect(run_dir):
    """Per-round values: Table 3 rows per environment, their ratio, and MPK minus standard."""
    rounds = sorted(glob.glob(os.path.join(run_dir, "round*")),
                    key=lambda p: int(p.rsplit("round", 1)[1]))
    t3 = {"kernel": {}, "bpftime": {}}
    ratio, inv, helper = {}, {}, {}
    for rd in rounds:
        up = _load(os.path.join(rd, "uprobe.json"))
        sys_files = glob.glob(os.path.join(rd, "syscall_benchmark_results_*.json"))
        sys_res = _load(sys_files[0]).get("results", {}) if sys_files else {}
        native = sys_res.get("native", {}).get("avg")
        this = {}
        for env, key, sys_key in (("kernel", "kernel_uprobe", "kernel_tracepoint"),
                                  ("bpftime", "userspace_uprobe", "userspace_syscall")):
            m = _means(up.get(key, {}))
            u = m.get("__bench_uprobe")
            vals = {}
            if u is not None:
                vals["uprobe"] = u
            if "__bench_uretprobe" in m:
                vals["uretprobe"] = m["__bench_uretprobe"]
            for row, func in PER_OP.items():
                if func in m and u is not None:
                    vals[row] = (m[func] - u) / LOOP
            traced = sys_res.get(sys_key, {}).get("avg")
            if native is not None and traced is not None:
                vals["syscall"] = traced - native
            for k, v in vals.items():
                t3[env].setdefault(k, []).append(v)
            this[env] = vals
        for k in this["kernel"]:
            if this["bpftime"].get(k):
                ratio.setdefault(k, []).append(this["kernel"][k] / this["bpftime"][k])
        mpk_path = os.path.join(rd, "mpk.json")
        if os.path.exists(mpk_path):
            mj = _load(mpk_path)
            on, off = _means(mj.get("mpk", {})), _means(mj.get("standard", {}))
            diff = {f: on[f] - off[f] for f in on if f in off}
            for f, _ in INVOCATION:
                if f in diff:
                    inv.setdefault(f, []).append(diff[f])
            du = diff.get("__bench_uprobe")
            for f, _ in HELPER:
                if f in diff and du is not None:
                    helper.setdefault(f, []).append((diff[f] - du) / LOOP)
    return {"n_rounds": len(rounds), "t3": t3, "ratio": ratio,
            "mpk_inv": inv, "mpk_helper": helper}


def _stat(values):
    med = statistics.median(values)
    return med, med - min(values), max(values) - med


def _rounds_note(n):
    return "single round" if n == 1 else f"median of {n} rounds, whiskers min to max"


def _categorical_y(ax, labels):
    ax.set_yticks(range(len(labels)))
    ax.set_yticklabels(labels)
    ax.tick_params(axis="y", which="both", length=0)
    ax.set_ylim(-0.6, len(labels) - 0.4)
    ax.invert_yaxis()


def plot_table3(data, path):
    rows = [r for r in ROWS if r[0] in data["t3"]["kernel"] and r[0] in data["t3"]["bpftime"]]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.16, 2.9), sharey=True,
                                   gridspec_kw={"wspace": 0.06})
    for i, (key, _, pk, pb) in enumerate(rows):
        for env, color, paper, dy in (("kernel", KERNEL_C, pk, -0.2), ("bpftime", BPFTIME_C, pb, 0.2)):
            med, lo, hi = _stat(data["t3"][env][key])
            ax1.errorbar(med, i + dy - 0.07, xerr=[[lo], [hi]], fmt="o", ms=3.2, color=color,
                         elinewidth=0.8, capsize=0)
            ax1.plot(paper, i + dy + 0.07, "o", ms=3.2, mfc="white", mec=color, mew=0.8)
        med, lo, hi = _stat(data["ratio"][key])
        ax2.errorbar(med, i - 0.1, xerr=[[lo], [hi]], fmt="o", ms=3.2, color=RATIO_C,
                     elinewidth=0.8, capsize=0)
        ax2.plot(pk / pb, i + 0.1, "o", ms=3.2, mfc="white", mec=RATIO_C, mew=0.8)
    _categorical_y(ax1, [r[1] for r in rows])
    ax1.set_xscale("log")
    ax1.set_xlabel("Time per operation (ns)")
    ax1.set_title("(a) Cost per operation", loc="left")
    ax2.set_xscale("log")
    ax2.axvline(1, color="0.55", lw=0.6, ls="--", zorder=0)
    ax2.set_xlabel("Kernel time / bpftime time (above 1: bpftime faster)")
    ours = sum(statistics.median(data["ratio"][r[0]]) > 1 for r in rows)
    paper = sum(r[2] / r[3] > 1 for r in rows)
    ax2.set_title(f"(b) bpftime faster on {ours} of {len(rows)} operations (paper: {paper})",
                  loc="left")
    lo_x, hi_x = ax2.get_xlim()
    ax2.set_xlim(min(lo_x, 0.2), max(hi_x, 40))
    for ax in (ax1, ax2):
        ax.margins(x=0.08)
    handles = [Line2D([], [], ls="none", marker="o", ms=3.2, color=KERNEL_C),
               Line2D([], [], ls="none", marker="o", ms=3.2, mfc="white", mec=KERNEL_C),
               Line2D([], [], ls="none", marker="o", ms=3.2, color=BPFTIME_C),
               Line2D([], [], ls="none", marker="o", ms=3.2, mfc="white", mec=BPFTIME_C)]
    labels = ["kernel eBPF, ours", "kernel eBPF, paper", "bpftime, ours", "bpftime, paper"]
    fig.legend(handles, labels, loc="upper center", ncol=4, bbox_to_anchor=(0.5, 0.0),
               handletextpad=0.3, columnspacing=1.2)
    fig.text(0.5, -0.09, "Filled: our runs (" + data.get("note_table3", _rounds_note(data["n_rounds"])) +
             "). Open: Table 3 of the paper. In (b), filled = ours, open = paper.",
             ha="center", va="top", fontsize=7, color="0.3")
    fig.savefig(path)
    return fig


def _lollipop(ax, items, color):
    right = 0
    for i, values in enumerate(items):
        med, lo, hi = _stat(values)
        ax.hlines(i, 0, med, color=color, lw=0.8, alpha=0.45)
        ax.errorbar(med, i, xerr=[[lo], [hi]], fmt="o", ms=3.2, color=color,
                    elinewidth=0.8, capsize=0)
        right = max(right, med + hi)
    ax.set_xlim(0, right * 1.08)


def plot_mpk(data, path):
    inv = [(f, lab) for f, lab in INVOCATION if f in data["mpk_inv"]]
    hel = [(f, lab) for f, lab in HELPER if f in data["mpk_helper"]]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.16, 2.7),
                                   gridspec_kw={"width_ratios": [1, 1.2], "wspace": 0.75})
    _lollipop(ax1, [data["mpk_inv"][f] for f, _ in inv], BPFTIME_C)
    _categorical_y(ax1, [lab for _, lab in inv])
    ax1.set_xlabel("Time MPK adds per probe hit (ns)")
    up = statistics.median(data["mpk_inv"]["__bench_uprobe"])
    ax1.set_title(f"(a) MPK adds {up:.0f} ns per uprobe hit", loc="left")
    _lollipop(ax2, [data["mpk_helper"][f] for f, _ in hel], BPFTIME_C)
    _categorical_y(ax2, [lab for _, lab in hel])
    ax2.set_xlabel("Time MPK adds per helper call (ns)")
    maps = [statistics.median(data["mpk_helper"][f]) for f, _ in hel if "_map_" in f]
    ax2.set_title(f"(b) MPK adds {min(maps):.1f} to {max(maps):.1f} ns per map call", loc="left")
    fig.text(0.5, -0.02, "bpftime built with MPK minus the standard build. "
             + data.get("note_mpk", _rounds_note(data["n_rounds"])).capitalize() + ".\nPer helper call = (difference per"
             " probe hit with 1000 helper calls - difference for a bare uprobe) / 1000.",
             ha="center", va="top", fontsize=7, color="0.3", linespacing=1.3)
    fig.savefig(path)
    return fig


def styles(latex=False):
    return ["science", "ieee"] + ([] if latex else ["no-latex"])


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run_dir")
    ap.add_argument("--latex", action="store_true", help="use LaTeX text rendering")
    args = ap.parse_args()
    data = collect(args.run_dir)
    import scienceplots  # noqa: F401  registers the 'science' and 'ieee' styles
    with plt.style.context(styles(args.latex)):
        plt.rcParams["pdf.fonttype"] = 42
        for name, fn in (("fig_table3.pdf", plot_table3), ("fig_mpk.pdf", plot_mpk)):
            out = os.path.join(args.run_dir, name)
            plt.close(fn(data, out))
            print("wrote", out)


if __name__ == "__main__":
    main()
