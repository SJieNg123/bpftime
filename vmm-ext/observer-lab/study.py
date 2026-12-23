"""Shared experiment plan and data contracts. No Linux dependencies."""

from __future__ import annotations
from pathlib import Path
import hashlib
import json
import random
import os

HERE = Path(__file__).resolve().parent
BASE = "fcfdde74a91bbb03f81480ce8489f3cf946b6fbf"
QEMU_COMMIT = "d82d183997549b1c62836a19621dad1cb48fbaf5"
SIZE = 8 * 1024**3
STAGES = ("k2p", "p2s", "s2d", "d2p", "p2n", "k2push")
MICRO = {"agent", "empty", "clock", "hit", "miss"}
COUNT = {"count", "countclock", "counthit", "countmiss", "count8", "count32"}
SAMPLES = {"G5_4": 4, "G5_16": 16, "G5_64": 64}
ALIASES = {
    "G0": None,
    "agent": "empty",
    "G2": "ring",
    "G3": "ring",
    "G4": "hist",
    "G5_4": "s4",
    "G5_16": "s16",
    "G5_64": "s64",
}
GROUPS = {
    2: (
        "G0",
        "agent",
        "empty",
        "clock",
        "hit",
        "miss",
        "count",
        "countclock",
        "counthit",
        "countmiss",
        "G2",
        "G3",
        "G4",
        "G5_64",
    ),
    3: ("G0", "count", "count8", "count32", "G2", "G3", "G4", "hist8", "hist32"),
    1: ("G4", "capture", "G5_4", "G5_16", "G5_64"),
    4: ("G4", "capture"),
    5: ("G0", "G2", "G3", "G4", "G5_64"),
}
ORDER = (2, 3, 1, 4, 5)
SCHEMA = 2  # 2: condition-blocked order, 16 histogram sub-buckets per power of two
SUB, NBUCKET = 16, 480  # must match OE_SUB and OE_NBUCKET in common.h
A1_SUB, A1_NBUCKET = 4, 128  # the original A1 histogram, for old data and calibration


class BatchStop(Exception):
    """The host or an input changed. Retrying a trial cannot help, so end the batch."""


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def put(path, obj):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(
        json.dumps(obj, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def get(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def comma(s):
    parts = [int(x.strip()) for x in s.split(",")]
    if len(set(parts)) != len(parts):
        raise ValueError("duplicate values")
    return parts


def design(args):
    quick = args.command == "quick"
    which = set(ORDER if args.experiments == "all" else comma(args.experiments))
    if not which or which - set(ORDER):
        raise ValueError("experiments must be 1..5 or all")
    if args.mq_check and 5 not in which:
        raise ValueError("--mq-check requires Experiment 5")
    rounds = args.rounds if args.rounds is not None else (1 if quick else 5)
    depths = comma(args.depths or ("32" if quick else "1,32"))
    delays = comma(args.lat_ns or ("0" if quick else "0,10000,100000"))
    warm = args.warmup if args.warmup is not None else (2 if quick else 10)
    seconds = args.seconds if args.seconds is not None else (4 if quick else 30)
    reads = args.reads if args.reads is not None else (16384 if quick else 262144)
    if not 1 <= rounds <= 100 or set(depths) - {1, 32} or set(delays) - {0, 10000, 100000}:
        raise ValueError("rounds 1..100, depths 1/32, latencies 0/10000/100000 ns")
    if not (1 <= warm <= 600 and 1 <= seconds <= 600 and 4096 <= reads <= 1048576):
        raise ValueError("warm-up/runtime 1..600 s, reads 4096..1048576")
    if not (1 <= args.seed < 2**31):
        raise ValueError("seed must be a positive 31-bit integer")
    runs = []
    for block, ids in (("23", (2, 3)), ("14", (1, 4)), ("5", (5,))):
        selected = [i for i in ids if i in which]
        if not selected:
            continue
        groups = list(dict.fromkeys(g for i in selected for g in GROUPS[i]))
        for rnd in range(1, rounds + 1):
            # Every group of one condition runs back to back, so a treatment and its
            # reference are minutes apart. Both depths of a delay are neighbours because
            # E3 subtracts them. Conditions and groups are each shuffled per round.
            order = random.Random(args.seed + 1000 * int(block) + rnd)
            for lat in order.sample(delays, len(delays)) if block == "23" else [0]:
                for depth in order.sample(depths, len(depths)):
                    cells = []
                    for tag in groups + (
                        ["mq"] if block == "5" and args.mq_check and depth == 32 else []
                    ):
                        spec = dict(
                            block=block,
                            round=rnd,
                            group=tag,
                            qd=depth,
                            lat_ns=lat,
                            backend="raw" if block == "5" else "null",
                            queues=2 if tag == "mq" else 1,
                            object=ALIASES.get(tag, tag),
                            runtime="none" if tag == "G0" else "kernel" if tag == "G2" else "user",
                            sample=SAMPLES.get(tag, 1),
                            warmup=warm,
                            seconds=seconds if block != "14" else 0,
                            reads=reads if block == "14" else 0,
                            randseed=1 + (args.seed + 7919 * rnd + depth + lat) % (2**31 - 1),
                        )
                        spec["id"] = f"b{block}-r{rnd:02d}-q{depth}-l{lat}-{tag}"
                        cells.append(spec)
                        if block == "5" and tag != "mq":
                            control = dict(spec, backend="null", id=spec["id"] + "-null")
                            cells.append(control)
                    order.shuffle(cells)
                    runs.extend(cells)
    if args.mq_check and 32 not in depths:
        raise ValueError("MQ validation requires depth 32")
    return dict(
        schema=SCHEMA,
        mode=args.command,
        seed=args.seed,
        rounds=rounds,
        experiments=[i for i in ORDER if i in which],
        runs=runs,
    )


def window(snapshot):
    """Read a loader snapshot, including sparse per-stage histograms."""
    counts, hist = {}, [[0] * NBUCKET for _ in STAGES]
    seen = set()
    for row in Path(snapshot).read_text().splitlines():
        k, v = row.split()
        if k in seen:
            raise ValueError(f"duplicate {k} in {snapshot}")
        seen.add(k)
        v = int(v)
        if v < 0:
            raise ValueError("negative counter")
        if k.startswith("h") and "_" in k and k[1].isdigit():
            st, b = map(int, k[1:].split("_"))
            if not 0 <= st < len(hist) or not 0 <= b < NBUCKET:
                raise ValueError("bad histogram key")
            hist[st][b] = v
        else:
            counts[k] = v
    if counts["end_ns"] < counts["begin_ns"]:
        raise ValueError("backwards snapshot")
    return counts, hist


def difference(first, second):
    a, x = first
    b, y = second
    if a.keys() != b.keys() or b["begin_ns"] < a["end_ns"]:
        raise ValueError("incompatible snapshots")
    c = {k: b[k] - a[k] for k in b if not k.endswith("_ns")}
    h = [[v - u for u, v in zip(p, q)] for p, q in zip(x, y)]
    if min(c.values()) < 0 or any(min(row) < 0 for row in h):
        raise ValueError("counter reset during window")
    return c, h


def expected(start, total, n):
    """Number of multiples of n in [start,start+total)."""
    return (start + total + n - 1) // n - (start + n - 1) // n


def trace_data(path, spec, reads):
    tag = spec["group"]
    if tag == "G0":
        return None
    pre = window(path / "before.txt")
    post = window(path / "after.txt")
    whole = window(path / "whole.txt")
    c, h = difference(pre, post)
    difference(post, whole)
    first = pre[0]

    def need(ok, msg):
        if not ok:
            raise ValueError(f"{tag}: {msg}")

    for k in ("bad", "partial", "drop", "ev_bad", "insert_err", "delete_err", "wrong_q"):
        need(c[k] == 0, f"{k}={c[k]}")
    if tag in MICRO:
        need(c["pop"] == 0 and c["push"] == 0, "micro profile contains accounting")
    else:
        need(
            c["pop"] == c["push"] == reads > 0,
            f"pop {c['pop']} push {c['push']} block reads {reads}",
        )
        if tag == "mq":
            need(
                c["matched"] == reads
                and c["q0pop"] == c["q0push"] > 0
                and c["q1pop"] == c["q1push"] > 0
                and c["q0pop"] + c["q1pop"] == reads,
                "two active queues with matched pointers required",
            )
        else:
            need(
                c["done"] == reads
                and c["sub_r"] >= reads
                and c["kick"] > 0
                and c["pop_calls"] >= reads
                and c["notify"] > 0,
                "inactive site or device mismatch",
            )
            if tag not in COUNT:
                need(
                    c["matched"] == expected(first["pop"], reads, spec["sample"]),
                    "sample count/phase mismatch",
                )
                need(
                    c["nsample"] == expected(first["eligible"], c["eligible"], spec["sample"])
                    and c["eligible"] <= c["notify"],
                    "notification sample mismatch",
                )
                for st, row in enumerate(h):
                    need(
                        sum(row) == c["nsample" if st == 4 else "matched"],
                        f"histogram count for {STAGES[st]}",
                    )
                if tag in ("G2", "G3", "capture"):
                    need(
                        c["ev_req"] == c["matched"] and c["ev_notify"] == c["nsample"],
                        "ring consumer count mismatch",
                    )
                if tag == "capture":
                    need(
                        c["written"] == c["matched"] + c["nsample"]
                        and (path / "window.bin").stat().st_size == c["written"] * 56,
                        "incomplete ordered trace",
                    )
    return dict(
        counters=c,
        hist=h,
        first=first,
        whole=whole[1],
        whole_counts=whole[0],
        begin_edge_ns=first["end_ns"],
        end_edge_ns=post[0]["begin_ns"],
    )


def b_lo(i, sub=SUB):
    if i < sub:
        return i
    return (sub + i % sub) << (i // sub - 1)


def quantile(row, p=99, sub=SUB):
    total = sum(row)
    if not total:
        return None
    before = 0
    for i, v in enumerate(row):
        if v and 100 * (before + v) >= p * total:
            if i == len(row) - 1:
                return None  # top bucket is open-ended
            lo, hi = b_lo(i, sub), b_lo(i + 1, sub)
            return lo + (hi - lo) * (p * total - 100 * before) / (100 * v)
        before += v
    raise ValueError("invalid histogram")
