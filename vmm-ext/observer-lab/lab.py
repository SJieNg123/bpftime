#!/usr/bin/env python3
"""Plan, preflight and run the Observer Effect follow-up experiments."""

from __future__ import annotations
import argparse
from collections import Counter
import datetime as dt
import errno
import os
from pathlib import Path
import shutil
import sys
import time
from study import BatchStop, design, digest, get, put
import hostio


def options(argv):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("command", choices=("fixture", "quick", "full"))
    ap.add_argument("--experiments", default="2,3", help="2,3 (default), 1,4, 5, or all")
    ap.add_argument(
        "--plan", action="store_true", help="print planned runs, no build, no sudo, no VM"
    )
    ap.add_argument(
        "--out", type=Path, help="new output directory, or an existing batch with --resume"
    )
    ap.add_argument(
        "--resume",
        action="store_true",
        help="verify the plan and environment, retry incomplete trials only",
    )
    ap.add_argument("--rounds", type=int)
    ap.add_argument("--seed", type=int, default=2526)
    ap.add_argument("--depths", help="1,32 for full, 32 for quick")
    ap.add_argument("--lat-ns", help="E2/E3 only: full 0,10000,100000; quick 0")
    ap.add_argument("--warmup", type=int)
    ap.add_argument("--seconds", type=int, help="E2/E3/E5 timed seconds")
    ap.add_argument("--reads", type=int, help="E1/E4 exact number of 4 KiB reads")
    ap.add_argument("--raw-image", help="existing fully initialized read-only 8 GiB SSD test file")
    ap.add_argument(
        "--mq-check", action="store_true", help="add a two-queue identity check at depth 32 for E5"
    )
    ap.add_argument("--port", type=int, default=2222)
    ap.add_argument("--qemu")
    ap.add_argument("--guest")
    ap.add_argument("--bpftime-dir")
    ap.add_argument("--ssh-key")
    ap.add_argument(
        "--allow-no-exits",
        action="store_true",
        help="explicitly omit KVM exit metrics if unavailable",
    )
    ap.add_argument(
        "--nested-smoke",
        action="store_true",
        help="allow quick functional check in a VM, never full",
    )
    ap.add_argument(
        "--attempts",
        type=int,
        default=3,
        help="tries per trial before it is recorded as missing and the batch goes on (default 3)",
    )
    ap.add_argument(
        "--pin",
        metavar="IO,VCPU0,VCPU1,LOADER,MAIN",
        help="five host CPUs on separate cores of one type; default: first P-cores after CPU 0",
    )
    ap.add_argument("--no-pin", action="store_true", help="leave thread placement to the kernel")
    ap.add_argument(
        "--keep-cpu-policy",
        action="store_true",
        help="do not set governor=performance and turbo off for the batch",
    )
    ap.add_argument(
        "--preflight-only",
        action="store_true",
        help="check host and exercise both fixture runtimes without booting guest",
    )
    return ap.parse_args(argv)


def stamp():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")


def check_prereqs():
    import numpy
    import matplotlib

    return dict(numpy=numpy.__version__, matplotlib=matplotlib.__version__)


def validate_resume(out, plan, info):
    if get(out / "plan.json") != plan:
        raise ValueError("plan changed, choose a new --out")
    old = get(out / "environment.json")
    keys = (
        "sha256",
        "hostname",
        "kernel",
        "virt",
        "repo",
        "qemu_commit",
        "qemu_version",
        "config",
        "guest_stat",
        "governors",
        "pinning",
        "affinity",
        "storage",
        "packages",
        "bpftime_version",
        "compiler",
        "python",
    )
    diff = [k for k in keys if info.get(k) != old.get(k)]
    if diff:
        raise ValueError("environment changed, use new --out: " + ",".join(diff))


def required_files(spec):
    names = {
        "result.json",
        "measurement.json",
        "fio.json",
        "guest.json",
        "host.json",
        "warmup.json",
        "commands.json",
    }
    if spec["group"] != "G0":
        names.update(["before.txt", "after.txt", "whole.txt"])
    if spec["group"] == "capture":
        names.add("window.bin")
    return names


def check_completed(path, spec):
    mark = path / "complete.json"
    if not mark.is_file():
        return False
    meta = get(mark)
    if get(path / "result.json")["spec"] != spec:
        raise ValueError("trial manifest mismatch")
    if set(meta["checksums"]) != required_files(spec):
        raise ValueError("incomplete trial file list")
    for name, h in meta["checksums"].items():
        if digest(path / name) != h:
            raise ValueError(f"modified result file {path / name}")
    return True


def mark_complete(path):
    names = required_files(get(path / "result.json")["spec"])
    put(
        path / "complete.json",
        dict(finished=stamp(), checksums={p: digest(path / p) for p in names}),
    )


def overview(plan):
    runs = plan["runs"]
    print(
        f"{plan['mode']}  experiments={plan['experiments']}  rounds={plan['rounds']}  trials={len(runs)}"
    )
    for block in dict.fromkeys(r["block"] for r in runs):
        cells = Counter(r["group"] for r in runs if r["block"] == block)
        print("block", block, ":", ", ".join(f"{k} x{v}" for k, v in sorted(cells.items())))
    nbytes = sum(56 * (2 * r["reads"] + 2048) for r in runs if r["group"] == "capture")
    secs = sum(r["seconds"] + r["warmup"] for r in runs)
    print(
        f"Raw trace cap {nbytes / 2**20:.1f} MiB. Timed fio {secs}s plus boot, shutdown, fixed-count reads and analysis."
    )
    return nbytes


def attempt_trial(path, spec, info):
    hostio.hold_policy(info)
    with hostio.deadline(1800):
        result = hostio.trial(path, spec, info)
    if spec["group"] == "capture":
        from analyze import raw_stages

        # Validate every bin and ordinal before considering this run complete.
        for _ in raw_stages(path, result["trace"]):
            pass
    hostio.check_policy(info)
    mark_complete(path)
    return result


def finished(path, spec):
    try:
        return check_completed(path, spec)
    except (ValueError, KeyError, OSError) as exc:
        # For example a file cut short by a power loss. The old directory is kept.
        print(f"  {spec['id']} is damaged and runs again: {exc!r}", flush=True)
        return False


def run_trials(plan, out, info, attempts=3, pause=10, give_up=20):
    """Run every incomplete trial and return the ids that never passed.

    A trial is repeated only because a validity check failed, never because of its
    performance. Every failed attempt is kept in attempts/ and counted in the report.
    The batch goes on after a failure. After give_up failures in a row the rest is left out
    and the finished trials are still reported. A full disk or a changed SSD image raises.
    """
    failed, streak = [], 0

    def archive(path, n):
        target = out / "attempts" / f"{path.name}-{stamp()}-{n}"
        target.parent.mkdir(parents=True, exist_ok=True)
        path.rename(target)

    # After a resume, trials that never had a chance go before those that failed.
    tried = {
        p.name.rsplit("-", 2)[0]
        for p in out.glob("attempts/*")
        if not p.name.endswith("-0")
    }
    queue = sorted(enumerate(plan["runs"], 1), key=lambda x: x[1]["id"] in tried)
    for i, spec in queue:
        path = out / "runs" / spec["id"]
        if path.exists():
            if finished(path, spec):
                continue
            archive(path, 0)  # interrupted before this run
        # When several trials in a row fail, wait longer and stop repeating each one.
        trouble = streak >= 3
        tries = 1 if trouble else attempts
        if trouble:
            time.sleep(6 * pause)
        for n in range(1, tries + 1):
            path.mkdir(parents=True)
            put(path / "spec.json", spec)
            print(f"[{i}/{len(plan['runs'])}] {spec['id']}", flush=True)
            try:
                result = attempt_trial(path, spec, info)
                print("  ok", round(result["metrics"]["iops"]), "IOPS", flush=True)
                streak = 0
                break
            except BaseException as exc:
                stopped = not isinstance(exc, Exception)  # Ctrl+C, SIGTERM or SIGHUP
                put(
                    path / "failure.json",
                    dict(at=stamp(), attempt=n, error=repr(exc), interrupted=stopped),
                )
                full = isinstance(exc, OSError) and exc.errno == errno.ENOSPC
                if full or stopped or isinstance(exc, BatchStop):
                    raise
                archive(path, n)
                print(f"  failed attempt {n}/{tries}: {exc!r}", flush=True)
                if n < tries:
                    time.sleep(pause)
        else:
            failed.append(spec["id"])
            streak += 1
            if streak >= give_up:
                print(f"{streak} trials in a row failed. Leaving the rest for --resume.", flush=True)
                return [r["id"] for r in plan["runs"] if not finished(out / "runs" / r["id"], r)]
    return failed


def pretest(out, config, attempts=3):
    for n in range(1, attempts + 1):
        try:
            return hostio.pretest(out / "fixtures" / stamp(), config)
        except Exception as exc:
            print(f"fixture attempt {n}/{attempts} failed: {exc!r}", flush=True)
            if n == attempts:
                raise


def execute(args, plan, out):
    import fcntl

    mods = check_prereqs()
    info = hostio.preflight(args, plan)
    info.update(experiments=plan["experiments"], packages=mods, created=stamp())
    # Use a kernel lock on this runner only. Do not touch other bpftime jobs.
    with open("/run/observer-lab.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not args.resume:
            out.mkdir(parents=True, exist_ok=False)
            put(out / "plan.json", plan)
        elif get(out / "plan.json") != plan:
            raise ValueError("plan changed, choose a new --out")
        with hostio.cpu_policy(out / "cpu-policy.json", args.keep_cpu_policy) as policy:
            info.update(governors=hostio.cpustate(), cpu_policy=policy)
            if args.resume:
                validate_resume(out, plan, info)
            else:
                put(out / "environment.json", info)
            print("Batch:", out, flush=True)
            print("CPU policy:", policy["mode"], " pinning:", info["pinning"], flush=True)
            if info["pinning"]:
                # SSH and this runner stay off the measured cores. Children inherit this.
                os.sched_setaffinity(0, info["pinning"]["rest"])
            run_locked(args, plan, out, info)


def run_locked(args, plan, out, info):
    if args.command != "fixture":
        cap = sum(56 * (2 * r["reads"] + 2048) for r in plan["runs"] if r["group"] == "capture")
        if shutil.disk_usage(out).free < cap + 2**30:
            raise OSError("insufficient result space")
    pretest(out, info["config"])
    if args.preflight_only or args.command == "fixture":
        return
    failed = run_trials(plan, out, info, args.attempts)
    if info.get("storage") and digest(info["config"]["raw"]) != info["storage"]["sha256"]:
        raise RuntimeError("SSD image contents changed; reject the batch")
    from analyze import analyze

    analyze(out, out / "reports" / stamp(), partial=bool(failed))
    if failed:
        raise SystemExit(
            f"{len(failed)} trials have no valid result, so the report is PARTIAL: "
            f"{', '.join(failed)}. See attempts/, then repeat the same command with --resume."
        )
    put(out / "complete.json", dict(at=stamp(), trials=len(plan["runs"])))
    print("Validated batch:", out, flush=True)


def main():
    args = options(sys.argv[1:])
    if args.command == "fixture" and args.plan:
        print(
            "Kernel and bpftime fixture. 19 BPF profiles plus userspace agent control. No QEMU guest."
        )
        return
    if args.command == "fixture" and not args.plan:
        if args.resume:
            raise ValueError("fixture requires a fresh output directory")
        # Does not depend on KVM, QEMU or a guest image.
        import pwd

        u = os.getenv("SUDO_USER") or pwd.getpwuid(os.getuid()).pw_name
        home = Path(pwd.getpwnam(u).pw_dir)
        cfg = dict(bt=str(Path(args.bpftime_dir or home / ".bpftime").resolve()))
        target = (args.out or Path.cwd() / ("fixture-" + stamp())).absolute()
        target.mkdir(parents=True, exist_ok=False)
        hostio.pretest(target, cfg)
        print("Fixture logs:", target)
        return
    if args.attempts < 1 or (args.pin and args.no_pin):
        raise ValueError("--attempts must be positive; use --pin or --no-pin, not both")
    plan = design(args)
    overview(plan)
    if args.plan:
        if args.out:
            args.out.mkdir(parents=True, exist_ok=False)
            put(args.out / "plan.json", plan)
        else:
            for r in plan["runs"]:
                print(r["id"])
        return
    if args.resume and not args.out:
        raise ValueError("--resume needs --out")
    if args.out and args.out.is_symlink():
        raise ValueError("refusing output symlink")
    out = (args.out or Path.cwd() / ("observer-" + stamp())).resolve()
    hostio.unwind_on_signals()
    execute(args, plan, out)


if __name__ == "__main__":
    main()
