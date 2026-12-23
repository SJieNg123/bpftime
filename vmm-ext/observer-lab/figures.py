"""Descriptive plots. Every marker is a round (or a replay phase), not an I/O."""

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from study import STAGES

SEA = "#007574"
BLUE = "#32548b"
OCHRE = "#ba5626"
SLATE = "#425363"


def draw(out, label, runs, pairs, phases, precision, windows):
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 9,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.edgecolor": "#c3cbd1",
            "text.color": "#173848",
            "xtick.color": SLATE,
            "ytick.color": SLATE,
            "pdf.fonttype": 42,
            "figure.dpi": 120,
        }
    )

    def save(fig, name, title, sub):
        fig.text(0.025, 0.953, title, ha="left", va="top", weight="bold", fontsize=13)
        fig.text(0.025, 0.897, sub, ha="left", va="top", color=SLATE, fontsize=8.5)
        fig.text(0.975, 0.953, label, ha="right", va="top", fontsize=8, color=OCHRE, weight="bold")
        fig.tight_layout(rect=(0.01, 0.015, 0.99, 0.846), w_pad=2.6, h_pad=2)
        fig.savefig(out / (name + ".png"), dpi=180)
        fig.savefig(out / (name + ".pdf"))
        plt.close(fig)

    def strip(ax, groups, ys, title, color=SEA, zero=False):
        for i, g in enumerate(groups):
            vals = [y for y in ys(g) if y is not None and np.isfinite(y)]
            if vals:
                x = np.linspace(i - 0.11, i + 0.11, len(vals)) if len(vals) > 1 else [i]
                ax.scatter(x, vals, s=13, color=color, alpha=0.63, zorder=2)
                ax.plot(
                    [i - 0.22, i + 0.22], [np.median(vals)] * 2, lw=1.35, color="#152d3a", zorder=3
                )
        if zero:
            ax.axhline(0, color=SLATE, lw=0.65, ls="--")
        ax.set_xticks(
            range(len(groups)),
            groups,
            rotation=32 if len(groups) > 5 else 0,
            ha="right" if len(groups) > 5 else "center",
        )
        ax.set_xlim(-0.55, len(groups) - 0.45)
        ax.set_title(title, fontsize=9.5, loc="left")
        ax.grid(axis="y", alpha=0.23)

    for block, qd, lat, backend in sorted(
        {(r["block"], r["qd"], r["lat_ns"], r["backend"]) for r in runs}
    ):

        def take(rows, selection=(block, qd, lat, backend)):
            return [
                r for r in rows if (r["block"], r["qd"], r["lat_ns"], r["backend"]) == selection
            ]

        cell = take(runs)
        loss = [r for r in take(pairs) if r["reference"] == "G0"]
        groups = {r["group"] for r in cell}
        key = f"{backend}_qd{qd}_ns{lat}"
        desc = f"QD {qd}   /   " + (
            "raw image" if backend == "raw" else f"null-co, {lat / 1000:g} us delay"
        )
        if block in ("23", "5") and loss and (block == "5" or "empty" in groups):
            ordered = [
                g
                for g in (
                    "agent",
                    "empty",
                    "clock",
                    "hit",
                    "miss",
                    "count",
                    "G2",
                    "G3",
                    "G4",
                    "G5_64",
                )
                if g in groups
            ]
            fig, axes = plt.subplots(3, 1, figsize=(8.5, 8.5))
            if block == "23":
                ordered[6:6] = [g for g in ("countclock", "counthit", "countmiss") if g in groups]
            for ax, m, y, c in zip(
                axes,
                ["iops_loss_pct", "p99_increase_pct", "delta_io_cpu_ns_per_io"],
                [
                    "Throughput loss (%)",
                    "Guest p99 increase (%)",
                    "Additional IOThread CPU time (ns per guest I/O)",
                ],
                [SEA, BLUE, OCHRE],
            ):
                strip(
                    ax,
                    ordered,
                    lambda g, m=m, loss=loss: [r[m] for r in loss if r["group"] == g],
                    y,
                    c,
                    True,
                )
            save(
                fig,
                ("e2_" if block == "23" else "e5_") + key,
                "Tracing cost relative to the untraced guest",
                desc
                + "   /   Paired rounds. Horizontal ticks show medians. Positive values mean degradation.",
            )
        if block == "23" and "hist8" in groups:
            fig, axes = plt.subplots(2, 3, figsize=(10, 6.2))
            for ax, (metric, title) in zip(
                axes.flat,
                [
                    ("pop_per_kick", "Pops per kick handler"),
                    ("push_per_notify", "Pushes per deferred notify"),
                    ("irq_per_io", "Guest IRQs per I/O"),
                    ("exits_per_io", "KVM exits per I/O"),
                    ("s2d_p99_ns", "Submit to done p99 (ns)"),
                    ("iops", "Guest IOPS"),
                ],
            ):
                for tags, color, legend in [
                    (["count", "count8", "count32"], SEA, "Counters"),
                    (["G4", "hist8", "hist32"], OCHRE, "Histograms"),
                ]:
                    meds = []
                    for x, g in zip([0, 8, 32], tags):
                        y = [
                            r[metric] for r in cell if r["group"] == g and r.get(metric) is not None
                        ]
                        ax.scatter([x] * len(y), y, s=12, color=color, alpha=0.45)
                        meds.append(np.median(y) if y else np.nan)
                    if np.isfinite(meds).any():
                        ax.plot([0, 8, 32], meds, "o-", color=color, lw=1.4, ms=3, label=legend)
                baseline = [
                    r[metric] for r in cell if r["group"] == "G0" and r.get(metric) is not None
                ]
                if baseline:
                    ax.axhline(np.median(baseline), color=SLATE, lw=0.9, ls="--")
                ax.set_title(title, loc="left", fontsize=9.5)
                if not any(r.get(metric) is not None for r in cell):
                    ax.text(0.5, 0.5, "Unavailable", ha="center", transform=ax.transAxes)
                ax.set_xticks([0, 8, 32])
                ax.grid(axis="y", alpha=0.2)
            axes[0, 0].legend(fontsize=7, frameon=False)
            save(
                fig,
                "e3_" + key,
                "Batching and guest-visible cost as handler work increases",
                desc
                + "   /   Extra clocks per pop. Dashes show G0 medians where available. KVM scope "
                + cell[0]["exit_scope"]
                + ".",
            )
        if block == "5" and backend == "raw":
            data = [r for r in runs if r["block"] == "5" and r["qd"] == qd]
            tags = ["G0", "G2", "G3", "G4", "G5_64"]
            fig, axes = plt.subplots(1, 2, figsize=(9.4, 4.9))
            for ax, (metric, title) in zip(
                axes, [("iops", "Guest IOPS"), ("p99_us", "Guest p99 (µs)")]
            ):
                for j, (be, color, label_name) in enumerate(
                    [("null", SEA, "null-co"), ("raw", OCHRE, "raw")]
                ):
                    for i, g in enumerate(tags):
                        values = [r[metric] for r in data if r["group"] == g and r["backend"] == be]
                        if not values:
                            continue
                        x = i + (-0.15 if j == 0 else 0.15)
                        ax.scatter(
                            np.linspace(x - 0.055, x + 0.055, len(values))
                            if len(values) > 1
                            else [x],
                            values,
                            color=color,
                            s=17,
                            alpha=0.7,
                            label=label_name if i == 0 else None,
                        )
                        ax.hlines(np.median(values), x - 0.12, x + 0.12, color=color, lw=2)
                ax.set_title(title, fontsize=10, loc="left")
                ax.set_xticks(range(len(tags)), tags)
                ax.grid(axis="y", alpha=0.2)
                ax.set_ylim(bottom=0)
            axes[0].legend(fontsize=8, frameon=False)
            save(
                fig,
                f"e5_absolute_qd{qd}",
                "Guest performance by storage backend",
                f"QD {qd}   /   One dot per round. Horizontal ticks show medians. Each backend has its own G0.",
            )
        if block == "14" and take(phases):
            fig, axes = plt.subplots(2, 3, figsize=(10, 6))
            data = take(phases)
            for st, ax in zip(STAGES, axes.flat):
                for x, n in enumerate((4, 16, 64)):
                    for shift, k, c in [(-0.16, "periodic_pct", SEA), (0.16, "random_pct", OCHRE)]:
                        ys = [
                            r[k]
                            for r in data
                            if r["stage"] == st and r["period"] == n and r[k] is not None
                        ]
                        if ys:
                            ax.scatter(
                                np.linspace(x + shift - 0.08, x + shift + 0.08, len(ys)),
                                ys,
                                color=c,
                                s=5,
                                alpha=0.45,
                            )
                            ax.plot(
                                [x + shift - 0.1, x + shift + 0.1],
                                [np.median(ys)] * 2,
                                color=c,
                                lw=2,
                            )
                ax.set_title(
                    st + (" (notification)" if st == "p2n" else " (request)"),
                    loc="left",
                    fontsize=9.5,
                )
                ax.axhline(0, ls="--", lw=0.7, color=SLATE)
                ax.set_xticks([0, 1, 2], ["1/4", "1/16", "1/64"])
                ax.grid(axis="y", alpha=0.15)
            save(
                fig,
                "e1_" + key,
                "Signed p99 difference from the same full trace (%)",
                desc
                + "   /   Teal: every starting phase. Orange: matched random subsets. Phases within a run are dependent.",
            )
        if block == "14" and take(precision):
            fig, axes = plt.subplots(2, 1, figsize=(8.1, 5.7))
            all_precision, all_windows = take(precision), take(windows)
            strip(
                axes[0],
                STAGES,
                lambda g, cell=all_precision: [r["p99_error_pct"] for r in cell if r["stage"] == g],
                "Interpolated histogram vs. exact p99 on the same records (%)",
                SEA,
                True,
            )
            strip(
                axes[1],
                STAGES,
                lambda g, cell=all_windows: [
                    r["whole_vs_timed_pct"] for r in cell if r["stage"] == g and r["group"] == "G4"
                ],
                "G4 lifetime histogram vs. timed window p99 (%)",
                BLUE,
                True,
            )
            save(
                fig,
                "e4_" + key,
                "Quantization and observation-window effects",
                desc
                + "   /   One dot per round. Horizontal ticks show medians. p2n is per notification.",
            )
