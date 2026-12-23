#!/usr/bin/env python3
"""Run A1's own matrix (G0..G5, including QEMU's native tracing as G1) for the paper.

vmm-ext/observe is not modified. Its runner is loaded as a module and gets this suite's
CPU policy, core placement and blocked order, so both batches run under the same conditions.
Failed runs are repeated. Use through run_paper.sh, or with sudo from any directory.
"""

from __future__ import annotations
import argparse
import contextlib
import importlib.util
import os
from pathlib import Path
import random
import secrets
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import hostio
from study import digest, get, put

RUNNER = hostio.REPO / "vmm-ext/observe/scripts/run_matrix.py"


class BlockedRandom(random.Random):
    """Shuffle conditions, then the groups inside each one, as study.design does."""

    def shuffle(self, configs):
        cells = {}
        for c in configs:
            cells.setdefault((c["lat_ns"], c["iodepth"]), []).append(c)
        order = list(cells)
        super().shuffle(order)
        for key in order:
            super().shuffle(cells[key])
        configs[:] = [c for key in order for c in cells[key]]


def load_runner(path=RUNNER):
    spec = importlib.util.spec_from_file_location("a1_run_matrix", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BoundedSubprocess:
    """subprocess for the runner, with a limit on stop_vm.sh, which waits for a dead guest."""

    def __getattr__(self, name):
        return getattr(subprocess, name)

    def run(self, cmd, **kw):
        if str(cmd[0]).endswith("stop_vm.sh"):
            kw.setdefault("timeout", 120)
        return subprocess.run(cmd, **kw)


def reap(rm, live):
    """The runner's own clean-up failed. End the VM and tracer that this run started."""
    pidfile = Path(rm.VM_DIR) / "qemu.pid"
    with contextlib.suppress(OSError, ValueError):
        pid = int(pidfile.read_text())
        if Path(f"/proc/{pid}/exe").samefile(rm.QEMU):
            os.kill(pid, signal.SIGKILL)
        pidfile.unlink()
    if live.get("loader"):
        with contextlib.suppress(OSError):
            os.killpg(live["loader"].pid, signal.SIGKILL)


def read_json(path):
    try:
        got = get(path)
        return got if isinstance(got, dict) else {}
    except (ValueError, OSError):
        return {}


def read_meta(path):
    meta = read_json(path)
    return meta if "status" in meta else {}


def set_aside(path, out):
    """Keep an earlier attempt apart. The runner would mix its files with those of the next."""
    if not path.is_dir() or not any(path.iterdir()):
        return
    with contextlib.suppress(FileNotFoundError):
        (path / "trace.bin").unlink()  # G1's trace can be huge; the runner drops it as well
    target = out / "attempts" / f"{path.parent.name}-{path.name}-{time.time_ns()}"
    target.parent.mkdir(exist_ok=True)
    path.rename(target)


def seal(path):
    """Checksums of a valid run, so that a later change or a lost file is noticed."""
    files = [p for p in path.iterdir() if p.is_file() and p.name != "checksums.json"]
    put(path / "checksums.json", {p.name: digest(p) for p in files})


def drop_stale_pidfile(rm):
    """After a power loss qemu.pid can name an unrelated process, which stop_vm.sh would kill."""
    pidfile = Path(rm.VM_DIR) / "qemu.pid"
    if not pidfile.is_file():
        return
    with contextlib.suppress(OSError, ValueError):
        if Path(f"/proc/{int(pidfile.read_text())}/exe").samefile(rm.QEMU):
            return  # a VM is running; require_quiet reports it
    pidfile.unlink()


def environment(rm, matrix, pinning, governors):
    """What must stay the same between the first and the last run of a matrix."""
    host = {k: v for k, v in rm.environment().items() if k != "repo_dirty"}
    common = Path(rm.COMMON)
    files = [Path(rm.QEMU), Path(rm.A1), RUNNER, matrix, *Path(rm.BPFTIME_DIR).glob("libbpftime-*.so")]
    files += [Path(rm.BPFTIME), common / "fio/randread_4k.fio"]
    files += [common / n for n in ("run_vm.sh", "stop_vm.sh", "run_fio.sh", "vm_ssh.sh")]
    guest = (Path(rm.VM_DIR) / "guest.qcow2").stat()
    return dict(
        host=host,
        pinning=pinning,
        governors=governors,
        guest_stat=[guest.st_ino, guest.st_size, guest.st_mtime_ns],
        sha256={str(p): digest(p) for p in files if p.is_file()},
    )


def guard(rm, out, describe):
    """Refuse to continue a matrix on a changed system. The runner itself does not look."""
    precheck = rm.precheck

    def checked(confs):
        precheck(confs)  # also builds a1_trace, so its hash is taken afterwards
        record, now = out / "environment.json", describe()
        if record.is_file():
            old = get(record)
            diff = [k for k in now if now[k] != old.get(k)]
            if diff:
                raise SystemExit("environment changed, use new --out: " + ", ".join(diff))
        elif any(out.glob("r*/*/meta.json")):
            raise SystemExit(f"{out} was not made by this program, use new --out")
        else:
            put(record, now)

    rm.precheck = checked


def adapt(rm, roles, info, pause=60, give_up=20):
    """Wrap the runner's process hooks. Every check failure marks that run as failed."""
    rm.random = SimpleNamespace(Random=BlockedRandom)
    rm.subprocess = BoundedSubprocess()
    # The runner deletes every bpftime segment and lock on the host, also those of other
    # users. Each run gets a segment name of its own instead, and only that one is removed.
    rm.clean_bpftime_shm = lambda: None
    for k in [k for k in os.environ if k.startswith(("BPFTIME_", "SPDLOG_"))]:
        del os.environ[k]
    live = {}
    state = SimpleNamespace(retry=False, streak=0)
    run_one, start_tracer, sh, fio = rm.run_one, rm.start_tracer, rm.sh, rm.fio

    def one(*args):
        path = Path(args[1]) / "meta.json"
        old = read_meta(path)
        if old.get("status") == "failed" and not state.retry:
            return old  # runs that never had a chance go first
        if state.streak >= 3:
            time.sleep(pause)
        set_aside(path.parent, path.parents[2])
        live.clear()
        token = "oe_a1_" + secrets.token_hex(10)
        os.environ["BPFTIME_GLOBAL_SHM_NAME"] = token  # inherited by the tracer and QEMU
        try:
            with hostio.deadline(1800):
                meta = run_one(*args)
            if meta["status"] == "ok":
                seal(path.parent)
        except Exception as exc:
            reap(rm, live)
            path.parent.mkdir(exist_ok=True)
            known = dict(config=args[0], round=int(path.parents[1].name[1:]))
            meta = {**known, **read_meta(path), "status": "failed", "error": repr(exc)}
            put(path, meta)
        finally:
            hostio.remove_shm(token)
        state.streak = 0 if meta["status"] == "ok" else state.streak + 1
        if state.streak >= give_up:
            raise SystemExit(f"{give_up} runs in a row failed; the last: {meta.get('error')}")
        return meta

    def tracer(cmd, log):
        p, f = start_tracer(["taskset", "-c", str(roles["loader"])] + cmd, log)
        live["loader"] = p
        return p, f

    def command(cmd, **kw):
        result = sh(cmd, **kw)
        if roles and str(cmd[0]).endswith("run_vm.sh"):
            live["pid"] = int((Path(rm.VM_DIR) / "qemu.pid").read_text())
            if not hostio.pin_vm(live["pid"], roles):
                raise RuntimeError("cannot identify vCPU and IOThread threads to pin them")
        return result

    def check():
        hostio.check_policy(info)
        if roles:
            hostio.check_pins(live["pid"], live.get("loader"), roles)

    def workload(*args):
        hostio.hold_policy(info)
        check()
        fio(*args)
        check()

    rm.run_one, rm.sh, rm.fio = one, command, workload
    if roles:
        rm.start_tracer = tracer
    return state


def failures(out):
    """Every planned run without a valid result, also one that left no directory."""
    bad = []
    for r, ids in enumerate(get(out / "plan.json")["plan"], 1):
        for cid in ids:
            d = out / f"r{r}" / cid
            meta = read_meta(d / "meta.json")
            files = ["fio.json"] + ["hist.csv"] * (cid[:2] in ("G2", "G3", "G4", "G5"))
            lost = [f for f in files if not (d / f).is_file()]
            sums = read_json(d / "checksums.json")
            lost += [f for f, h in sums.items() if not (d / f).is_file() or digest(d / f) != h]
            if meta.get("status") != "ok" or lost or not sums:
                error = meta.get("error") or f"missing or changed: {lost or 'result'}"
                bad.append(dict(run=f"r{r}/{cid}", error=error))
    return sorted(bad, key=lambda b: b["run"])


def run_passes(rm, state, matrix, out, passes=3):
    """First the runs without a result, then the failed ones. The runner skips finished runs."""
    if (out / "plan.json").is_file():
        for b in failures(out):
            d = out / b["run"]
            if read_meta(d / "meta.json").get("status") != "failed":
                set_aside(d, out)  # cut short by a power loss, or files are missing
    record = out / "failed-attempts.json"
    history = get(record) if record.is_file() else []
    for n in range(1, passes + 1):
        state.retry = n > 1
        sys.argv = [str(RUNNER), str(matrix), "--out", str(out)]
        rm.main()
        bad = failures(out)
        if not bad:
            return []
        history.append(bad)
        put(record, history)
        print(f"pass {n}/{passes}: {len(bad)} runs failed", flush=True)
    return bad


def main():
    import fcntl

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("matrix", type=Path, help="vmm-ext/observe/configs/matrix.yaml or _quick.yaml")
    ap.add_argument("--out", type=Path, required=True, help="new directory, or one to continue")
    ap.add_argument("--pin", metavar="IO,VCPU0,VCPU1,LOADER,MAIN")
    ap.add_argument("--no-pin", action="store_true")
    ap.add_argument("--keep-cpu-policy", action="store_true")
    args = ap.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("run with sudo")
    hostio.unwind_on_signals()
    matrix, out = args.matrix.resolve(strict=True), args.out.resolve()
    rm = load_runner()
    drop_stale_pidfile(rm)
    hostio.require_quiet(dict(qemu=rm.QEMU, port=2222))
    pinning = None if args.no_pin else hostio.host_pinning(args.pin)
    with open("/run/observer-lab.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        out.mkdir(parents=True, exist_ok=True)
        with hostio.cpu_policy(out / "cpu-policy.json", args.keep_cpu_policy) as policy:
            governors = hostio.cpustate()
            put(out / "placement.json", dict(pinning=pinning, cpu_policy=policy, order="blocked"))
            print("CPU policy:", policy["mode"], " pinning:", pinning, flush=True)
            if pinning:
                os.sched_setaffinity(0, pinning["rest"])
            info = dict(governors=governors, cpu_policy=policy)
            guard(rm, out, lambda: environment(rm, matrix, pinning, governors))
            state = adapt(rm, pinning and pinning["roles"], info)
            bad = run_passes(rm, state, matrix, out)
    if bad:
        raise SystemExit(f"{len(bad)} runs still fail: " + ", ".join(b["run"] for b in bad))


if __name__ == "__main__":
    main()
