#!/usr/bin/env python3
"""Exit 0 only when a finished batch still holds every planned result, unmodified."""

import argparse
from pathlib import Path
from study import get


def missing(out):
    """Planned runs of an E1-E5 batch or of A's matrix without a valid result."""
    plan = get(out / "plan.json")
    if "runs" not in plan:
        from run_a1 import failures

        return [b["run"] for b in failures(out)]
    from lab import check_completed

    if not (out / "complete.json").is_file():
        return ["complete.json"]
    bad = []
    for spec in plan["runs"]:
        try:
            ok = check_completed(out / "runs" / spec["id"], spec)
        except (ValueError, KeyError, OSError):
            ok = False
        if not ok:
            bad.append(spec["id"])
    return bad


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("out", type=Path)
    path = ap.parse_args().out
    try:
        bad = missing(path)
    except (ValueError, KeyError, OSError) as exc:
        raise SystemExit(f"{path}: {exc!r}")
    if bad:
        raise SystemExit(f"{path}: {len(bad)} results missing or changed, first: {bad[0]}")
