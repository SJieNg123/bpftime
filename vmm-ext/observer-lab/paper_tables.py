"""Human-readable evidence tables for a completed or diagnostic analysis."""

from collections import defaultdict
import csv
from statistics import median
from study import get


def read_rows(out, file):
    p = out / (file + ".csv")
    if not p.exists():
        return []
    with p.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def render(out):
    audit = get(out / "audit.json")
    label = audit["label"]
    lines = [f"# QEMU virtio-blk measurements · {label}", ""]
    if label != "FULL":
        lines += ["**For validation only. Exclude this report from manuscript results.**", ""]
    lines += [
        f"{audit['complete']} completed trials across {audit['rounds']} planned rounds. "
        f"Missing trials total {len(audit['missing'])}. The random seed was {audit['seed']}.",
        "",
        "Inspect the environment and per-trial audit before interpreting any difference. "
        "Missing measurements appear as an em dash. A negative loss denotes a gain.",
        "",
        "Plan SHA-256 \x60" + audit["source_plan_sha256"] + "\x60",
        "",
    ]
    if audit["issues"]:
        lines += ["## Review before use", ""] + ["- " + i for i in audit["issues"]] + [""]
    lines += [
        "Paired estimates use the mean of within-round differences or ratios. "
        "Brackets show 95% Student t confidence intervals for the mean over rounds "
        "when at least five values are present. The final number is the contributing round count. "
        "With five rounds the interval is exploratory.",
        "",
    ]

    def fmt(v, digits=2):
        return f"{float(v):,.{digits}f}" if v not in (None, "") else "—"

    def grid(title, sub, head, rows):
        if not rows:
            return
        lines.extend(
            [
                "## " + title,
                "",
                sub,
                "",
                "| " + " | ".join(head) + " |",
                "| " + " | ".join(["---"] * len(head)) + " |",
            ]
        )
        for row in rows:
            lines.append("| " + " | ".join(map(str, row)) + " |")
        lines.append("")

    def grouped(file, keys, keep=None):
        cells = defaultdict(dict)
        for r in read_rows(out, file):
            if keep and not keep(r):
                continue
            cells[tuple(r[k] for k in keys)][r["metric"]] = r
        return cells

    def estimate(data, m, digits=2):
        if m not in data:
            return "—"
        r = data[m]
        ci = (
            (" [" + fmt(r["low95"], digits) + ", " + fmt(r["high95"], digits) + "]")
            if r["low95"]
            else ""
        )
        return fmt(r["mean"], digits) + ci + " (n=" + r["n"] + ")"

    c = ("block", "backend", "qd", "lat_ns")

    def context(k):
        return [{"23": "E2/E3", "14": "E1/E4", "5": "E5"}[k[0]], k[1], k[2], int(k[3]) // 1000]

    header = ["Block", "Backend", "QD", "Delay µs"]
    cost = grouped("sampling_summary", c)
    grid(
        "How much throughput did 1/64 sampling recover?",
        "Each backend uses its own untraced baseline. Recovery is the G4 loss minus the G5 loss, in percentage points.",
        header + ["G4 loss %", "G5 loss %", "Recovery pp", "CPU saved ns/I/O"],
        [
            context(k)
            + [
                estimate(row, m)
                for m in ("full_loss_pct", "sample_loss_pct", "recovery_pp", "io_cpu_recovery_ns")
            ]
            for k, row in cost.items()
        ],
    )
    e2 = grouped(
        "paired_summary",
        c + ("contrast",),
        lambda r: r["block"] == "23"
        and r["contrast"]
        in {
            "agent vs G0",
            "empty vs agent",
            "clock vs empty",
            "hit vs clock",
            "miss vs clock",
            "count vs empty",
            "G3 vs G2",
            "G4 vs G3",
            "G5_64 vs G4",
            "count32 vs count",
            "hist32 vs G4",
        },
    )
    grid(
        "Probe costs and controlled handler work",
        "The first group is the treatment. CPU and p99 values are treatment minus reference. "
        "The comparisons do not form an additive breakdown.",
        ["QD", "Delay µs", "Contrast", "IOPS loss %", "Δ p99 µs", "Δ IOThread ns/I/O"],
        [
            [k[2], int(k[3]) // 1000, k[4]]
            + [
                estimate(row, m)
                for m in ("iops_loss_pct", "delta_p99_us", "delta_io_cpu_ns_per_io")
            ]
            for k, row in e2.items()
        ],
    )
    e3 = grouped("e3_interaction_summary", ("lat_ns", "contrast"))
    grid(
        "Does the response to handler work change with depth?",
        "Each entry subtracts the QD1 treatment effect from the QD32 treatment effect. "
        "The clock reads fall inside pop-to-submit. Inspect changes outside this interval separately.",
        [
            "Delay µs",
            "Contrast",
            "Δ pops/kick",
            "Δ pushes/notify",
            "Δ IRQ/I/O",
            "Δ exits/I/O",
            "Δ s2d p99 ns",
        ],
        [
            [int(k[0]) // 1000, k[1]]
            + [
                estimate(row, "qd32_minus_qd1_delta_" + m, 5 if m.endswith("_io") else 2)
                for m in (
                    "pop_per_kick",
                    "push_per_notify",
                    "irq_per_io",
                    "exits_per_io",
                    "s2d_p99_ns",
                )
            ]
            for k, row in e3.items()
        ],
    )

    def medians(file, keys, metrics, keep=None):
        cells = defaultdict(list)
        for r in read_rows(out, file):
            if not keep or keep(r):
                cells[tuple(r[k] for k in keys)].append(r)
        data = []
        for k, rows in cells.items():
            d = list(k)
            for m in metrics:
                v = [float(r[m]) for r in rows if r[m] != ""]
                d.append(fmt(median(v)) + f" (n={len(v)})" if v else "—")
            data.append(d)
        return data

    grid(
        "Sensitivity to the starting phase",
        "Medians across traces of within-trace median absolute p99 differences in ns. "
        "Phases share one execution. Each periodic sample has an equal-size random counterpart. "
        "p2n is measured per eligible notification.",
        ["QD", "Stage", "Period", "Periodic ns", "Random ns", "Paired excess ns"],
        medians(
            "e1_phase_spread",
            ("qd", "stage", "period"),
            ("periodic_med_abs_ns", "random_med_abs_ns", "excess_median_abs_ns"),
        ),
    )
    grid(
        "Histogram calibration and recording overhead",
        "Medians across runs. Histogram error compares the same records with the exact nearest-rank statistic. "
        "The final column also includes execution differences. Check stages.csv for lifetime comparisons.",
        ["QD", "Stage", "Exact p99 ns", "Histogram p99 ns", "Error %", "Capture − G4 ns"],
        medians(
            "e4_precision",
            ("qd", "stage"),
            ("exact_p99_ns", "hist_p99_ns", "p99_error_pct", "capture_vs_G4_p99_ns"),
        ),
    )
    grid(
        "Lifetime versus timed p99",
        "G4 medians across runs. A lifetime includes boot, warm-up and shutdown. Invalid lifetime contrasts are omitted.",
        ["QD", "Stage", "Timed count", "Lifetime count", "Timed p99 ns", "Lifetime change %"],
        medians(
            "stages",
            ("qd", "stage"),
            ("timed_n", "whole_n", "timed_p99_ns", "whole_vs_timed_pct"),
            lambda r: r["block"] == "14" and r["group"] == "G4",
        ),
    )
    e5 = grouped("e5_backend_summary", ("qd", "group"))
    grid(
        "Does the storage backend change the overhead?",
        "Each treatment first uses the G0 reference on its own backend. Entries are raw minus null-co.",
        [
            "QD",
            "Group",
            "IOPS loss difference pp",
            "p99 increase difference pp",
            "p99 cost difference µs",
        ],
        [
            list(k)
            + [
                estimate(row, m)
                for m in (
                    "raw_minus_null_iops_loss_pp",
                    "raw_minus_null_p99_increase_pp",
                    "raw_minus_null_p99_cost_us",
                )
            ]
            for k, row in e5.items()
        ],
    )
    absolute = grouped("summary", c + ("group",), lambda r: r["group"] != "mq")
    grid(
        "Absolute measurements",
        "The delay field is the configured null-co delay. Zero on raw means no injected delay. "
        "The two-queue identity check is excluded. IRQ and KVM exit counters cover different boundaries.",
        header + ["Group", "IOPS", "Guest p99 µs", "IRQ/I/O", "Exits/I/O"],
        [
            context(k)
            + [
                k[4],
                estimate(row, "iops", 0),
                estimate(row, "p99_us"),
                estimate(row, "irq_per_io", 5),
                estimate(row, "exits_per_io", 5),
            ]
            for k, row in absolute.items()
        ],
    )
    (out / "paper-results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
