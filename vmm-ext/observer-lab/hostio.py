"""Linux VM and tracer lifecycle. Every process belongs to this trial."""

from __future__ import annotations
import contextlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import signal
import socket
import subprocess as sp
import time

from study import HERE, QEMU_COMMIT, BASE, SIZE, BatchStop, digest, get, put, trace_data

REPO = HERE.parents[1]
BUILD = HERE / ".build"
COMMON = REPO / "vmm-ext/common"
SYMBOLS = (
    "virtio_queue_host_notifier_read",
    "virtqueue_pop",
    "blk_aio_preadv",
    "blk_aio_pwritev",
    "virtio_blk_rw_complete",
    "virtqueue_push",
    "virtio_notify_irqfd_deferred_fn",
)


def output(*argv, strict=False):
    p = sp.run(argv, stdout=sp.PIPE, stderr=sp.PIPE, text=True, timeout=45)
    if strict and p.returncode:
        raise RuntimeError(p.stderr or str(argv))
    return p.stdout.strip()


def check_raw(image, size=SIZE):
    if not image:
        raise ValueError("Experiment 5 needs --raw-image /path/to/8GiB.raw")
    p = Path(image).absolute()
    if p.is_symlink() or not p.is_file() or p.stat().st_size != size:
        raise ValueError("raw image must be a non-symlink, regular, exactly 8 GiB file")
    if p.stat().st_blocks * 512 < size:
        raise ValueError("image appears sparse/compressed; use prepare_ssd.py on an SSD filesystem")
    return p.resolve()


def qemu_command(spec, config, d):
    """Match common/run_vm.sh, adding an image serial and explicit queue count."""
    qemu = config["qemu"]
    bt = config["bt"]
    args = [
        qemu,
        "-enable-kvm",
        "-cpu",
        "host",
        "-smp",
        "2",
        "-m",
        "2G",
        "-object",
        "iothread,id=io0,poll-max-ns=0",
        "-device",
        "ahci,id=ahci",
        "-drive",
        "file=" + config["guest"].replace(",", ",,") + ",format=qcow2,if=none,id=sys,snapshot=on",
        "-device",
        "ide-hd,drive=sys,bus=ahci.0",
    ]
    if spec["backend"] == "raw":
        node = {
            "driver": "file",
            "filename": config["raw"],
            "node-name": "rawfile",
            "aio": "native",
            "read-only": True,
            "cache": {"direct": True, "no-flush": False},
        }
        args += [
            "-blockdev",
            json.dumps(node, separators=(",", ":")),
            "-blockdev",
            "driver=raw,node-name=testblk,file=rawfile,read-only=on",
        ]
    else:
        args += [
            "-blockdev",
            f"driver=null-co,node-name=testblk,size={SIZE},read-zeroes=on,"
            f"latency-ns={spec['lat_ns']}",
        ]
    args += [
        "-device",
        "virtio-blk-pci,drive=testblk,iothread=io0,serial=observer-lab,"
        f"num-queues={spec['queues']},request-merging=off,rerror=report,werror=report",
        "-netdev",
        f"user,id=n0,hostfwd=tcp:127.0.0.1:{config['port']}-:22",
        "-device",
        "e1000,netdev=n0,mac=52:54:00:12:34:56",
        "-display",
        "none",
        "-serial",
        "file:serial.log",
        "-pidfile",
        "qemu.pid",
    ]
    return [bt + "/bpftime", "-i", bt, "start"] + args if spec["runtime"] == "user" else args


def tracer_command(spec, config):
    if spec["runtime"] == "none":
        return None
    bt = config["bt"]
    executable = [
        str(BUILD / "loader"),
        str(BUILD / (spec["object"] + ".bpf.o")),
        config["qemu"],
        "agent" if spec["group"] == "agent" else spec["object"],
        str(2 * spec["reads"] + 2048),
    ]
    if spec["runtime"] == "user":
        return [bt + "/bpftime", "-i", bt, "load"] + executable
    return executable


def proc_exes(qemu):
    for p in Path("/proc").glob("[0-9]*/exe"):
        try:
            if p.samefile(qemu):
                yield int(p.parent.name)
        except OSError:
            pass


def require_quiet(config):
    pids = list(proc_exes(config["qemu"]))
    if pids:
        raise RuntimeError(
            f"QEMU binary already in use by {pids}. A1 kernel probes are inode-wide."
        )
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", config["port"]))


CPU_ROOT = Path("/sys/devices/system/cpu")


def cpustate(root=CPU_ROOT):
    return {
        p.relative_to(root).as_posix(): p.read_text().strip()
        for pattern in (
            "cpufreq/policy*/scaling_governor",
            "intel_pstate/no_turbo",
            "cpufreq/boost",
        )
        for p in root.glob(pattern)
    }


def fixed_policy(state):
    """Performance governor and turbo off, for the controls this host has."""
    return {
        k: "performance" if k.endswith("scaling_governor") else "1" if "no_turbo" in k else "0"
        for k in state
    }


def set_policy(values, root):
    """Set every value. One that fails does not keep the others from being set."""
    # Skip values already in place: no_turbo is read-only when the BIOS disables turbo.
    now = cpustate(root)
    errors = []
    for k, v in values.items():
        if now.get(k) != v:
            try:
                (root / k).write_text(v)
            except OSError as exc:
                errors.append(f"{k}: {exc}")
    if errors:
        raise OSError("cannot set " + "; ".join(errors))


def restore_policy(record, original, wanted, root):
    """Put the host's own values back. Returns the commands for those that did not change."""
    with contextlib.suppress(OSError):  # judged by reading the values back
        set_policy(original, root)
    now = cpustate(root)
    left = [f"echo {v} | sudo tee {root / k}" for k, v in original.items() if now.get(k) != v]
    put(record, dict(original=original, applied=wanted, restored=not left))
    if left:
        print("WARNING: CPU settings NOT restored. Run:", *left, sep="\n  ", flush=True)
    return left


@contextlib.contextmanager
def cpu_policy(record, keep=False, root=CPU_ROOT):
    """Fix the CPU frequency policy for the batch and restore the host's own at exit.

    The original values are on disk before anything changes. After a crash or power loss,
    --resume restores those and does not mistake the batch's settings for the host's.
    """
    original = cpustate(root)
    if keep or not original:
        yield dict(mode="unchanged", original=original)
        return
    if record.is_file():
        old = get(record)
        if not old["restored"]:
            original = old["original"]
    wanted = fixed_policy(original)
    put(record, dict(original=original, applied=wanted, restored=False))
    try:
        set_policy(wanted, root)
        if cpustate(root) != wanted:
            raise BatchStop("cannot fix governor/turbo; set them yourself with --keep-cpu-policy")
        yield dict(mode="fixed", original=original)
    except BaseException:
        restore_policy(record, original, wanted, root)  # keep the first error as the reason
        raise
    if restore_policy(record, original, wanted, root):
        raise RuntimeError("the batch is done, but the host's CPU settings are not restored")


def hold_policy(info):
    """Before a run: undo a change that another program made to the fixed policy."""
    if cpustate() == info["governors"]:
        return
    if info["cpu_policy"]["mode"] == "fixed":
        print("  CPU governor/turbo was changed by another program; setting it again", flush=True)
        set_policy(info["governors"], CPU_ROOT)
    check_policy(info)


def check_policy(info):
    if cpustate() != info["governors"]:
        raise RuntimeError("CPU governor/turbo changed")


@contextlib.contextmanager
def deadline(seconds):
    """Last resort against a hang: every wait has its own limit, this covers the rest."""
    if not hasattr(signal, "SIGALRM"):
        yield
        return

    def expire(n, frame):
        raise TimeoutError(f"run exceeded {seconds} s")

    old = signal.signal(signal.SIGALRM, expire)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def remove_shm(prefix, shm=Path("/dev/shm"), locks=Path("/tmp")):
    """bpftime removes its 50 MB segment on a clean exit only. Names are unique to a run."""
    for p in [*shm.glob(prefix + "*"), *locks.glob(f"bpftime-shm-{prefix}*.lock")]:
        with contextlib.suppress(OSError):
            p.unlink()


ROLES = ("iothread", "vcpu0", "vcpu1", "loader", "main")


def cpu_list(text):
    """Expand the kernel's CPU list format, e.g. 0-3,8."""
    cpus = set()
    for part in filter(None, text.strip().split(",")):
        first, _, last = part.partition("-")
        cpus.update(range(int(first), int(last or first) + 1))
    return cpus


def assign_cpus(allowed, siblings, pcores=None, manual=None):
    """One physical core per role. Everything else on the host shares the other CPUs.

    siblings maps a CPU to every hardware thread of its core. pcores is None unless the
    host mixes core types.
    """
    if manual:
        chosen = [int(x) for x in manual.split(",")]
        if len(chosen) != len(ROLES):
            raise ValueError("--pin needs five CPUs: " + ",".join(ROLES))
        if set(chosen) - set(allowed):
            raise ValueError("--pin names a CPU that is offline or not allowed")
    else:
        usable = set(allowed) & set(pcores if pcores is not None else allowed)
        firsts = sorted({min(siblings[c] & usable) for c in usable})
        # The core of CPU 0 takes most housekeeping interrupts, so use it last.
        firsts.sort(key=lambda c: (0 in siblings[c], c))
        chosen = firsts[: len(ROLES)]
        if len(chosen) < len(ROLES):
            raise RuntimeError("pinning needs five physical cores of one type; see --pin, --no-pin")
    if len({min(siblings[c]) for c in chosen}) != len(ROLES):
        raise ValueError("pinned CPUs share a physical core")
    if pcores is not None and len({c in pcores for c in chosen}) != 1:
        raise ValueError("pinned CPUs mix P-cores and E-cores")
    rest = set(allowed) - set().union(*(siblings[c] for c in chosen))
    if not rest:
        raise RuntimeError("no CPU left for the runner and SSH; use --no-pin")
    return dict(roles=dict(zip(ROLES, chosen)), rest=sorted(rest), hybrid=pcores is not None)


def host_pinning(manual=None):
    allowed = os.sched_getaffinity(0)
    siblings = {
        c: cpu_list((CPU_ROOT / f"cpu{c}/topology/thread_siblings_list").read_text())
        for c in allowed
    }
    # Present only on hybrid Intel hosts such as the i7-14700K.
    hybrid = CPU_ROOT.parents[1] / "cpu_core/cpus"
    pcores = cpu_list(hybrid.read_text()) if hybrid.is_file() else None
    return assign_cpus(allowed, siblings, pcores, manual)


def thread_role(name):
    """QEMU 11.1 names its threads unconditionally. Other threads belong to the main loop."""
    m = re.fullmatch(r"CPU (\d+)/KVM", name)
    return "vcpu" + m[1] if m else "iothread" if name == "IO io0" else "main"


def vm_threads(pid):
    out = {}
    for t in (Path("/proc") / str(pid) / "task").iterdir():
        try:
            out[int(t.name)] = thread_role((t / "comm").read_text().strip())
        except FileNotFoundError:
            pass
    return out


def pin_vm(pid, roles):
    """Pin every QEMU thread by role. False while some vCPU or IOThread is not up yet."""
    threads = vm_threads(pid)
    for tid, role in threads.items():
        with contextlib.suppress(ProcessLookupError):
            os.sched_setaffinity(tid, {roles[role]})
    return sorted(r for r in threads.values() if r != "main") == ["iothread", "vcpu0", "vcpu1"]


def check_pins(pid, loader, roles):
    """Affinity of every QEMU thread and the loader, at both edges of the timed window."""
    seen, stray = {}, {}
    for tid, role in vm_threads(pid).items():
        try:
            cpus = sorted(os.sched_getaffinity(tid))
        except ProcessLookupError:
            continue  # a pool worker that just ended; a lost main thread or vCPU fails below
        if role != "main" or tid == pid:
            seen[role] = cpus
        elif not set(cpus) <= set(roles.values()):
            stray[tid] = cpus  # workers inherit the CPU of the thread that started them
    if loader:
        seen["loader"] = sorted(os.sched_getaffinity(loader.pid))
    expected = {k: [roles[k]] for k in ROLES if loader or k != "loader"}
    if seen != expected or stray:
        raise RuntimeError(f"CPU pinning lost: {seen}, expected {expected}, other threads {stray}")
    return seen


def preflight(args, plan):
    if platform.system() != "Linux" or platform.machine() != "x86_64" or os.geteuid() != 0:
        raise RuntimeError("use bash run.sh on Linux x86-64 with sudo")
    import pwd

    home = Path(pwd.getpwnam(os.getenv("SUDO_USER") or pwd.getpwuid(os.getuid()).pw_name).pw_dir)

    def path(option, default):
        return str(Path(option or default).expanduser().resolve(strict=True))

    cfg = dict(
        qemu=path(args.qemu, home / "src/qemu/build/qemu-system-x86_64"),
        bt=path(args.bpftime_dir, home / ".bpftime"),
        guest=path(args.guest, home / "vmm-images/guest.qcow2"),
        key=path(args.ssh_key, home / ".ssh/id_ed25519"),
        port=args.port,
        allow_no_exits=args.allow_no_exits,
        raw=None,
    )
    for name in ("ssh", "nm", "bash", "git", "systemd-detect-virt", "lscpu", "getent", "taskset"):
        if not shutil.which(name):
            raise RuntimeError("missing " + name)
    if not (1024 <= cfg["port"] < 65536):
        raise ValueError("SSH port must be 1024..65535")
    virt = output("systemd-detect-virt")
    if virt != "none" and not (args.command == "quick" and args.nested_smoke):
        raise RuntimeError(
            f"bare metal required, detected {virt!r}. Only quick --nested-smoke is allowed for a VM."
        )
    with open("/dev/kvm", "rb+", buffering=0):
        pass
    for p in (cfg["qemu"], cfg["bt"] + "/bpftime", BUILD / "loader", BUILD / "fixture"):
        if not os.access(p, os.X_OK):
            raise RuntimeError(f"not executable: {p}")
    for lib in ("libbpftime-agent.so", "libbpftime-syscall-server.so"):
        if not (Path(cfg["bt"]) / lib).is_file():
            raise RuntimeError("missing bpftime library: " + lib)
    for k in ("guest", "key"):
        if not Path(cfg[k]).is_file():
            raise RuntimeError("not regular file: " + cfg[k])
    for p in (COMMON / "vm_ssh.sh", COMMON / "fio/randread_4k.fio", HERE / "guest.py"):
        if not p.is_file():
            raise RuntimeError(f"missing {p}")
    require_quiet(cfg)
    qt = output(cfg["qemu"], "--version", strict=True).splitlines()[0]
    syms = set(
        s.split()[-1]
        for s in output("nm", "--defined-only", cfg["qemu"], strict=True).splitlines()
        if s.split()
    )
    if set(SYMBOLS) - syms:
        raise RuntimeError("missing QEMU symbols: " + str(set(SYMBOLS) - syms))

    def rev(p):
        return output("git", "-c", f"safe.directory={p}", "-C", p, "rev-parse", "HEAD")

    qroot = Path(cfg["qemu"]).parents[1]
    info = dict(
        config=cfg,
        hostname=platform.node(),
        kernel=platform.release(),
        virt=virt,
        cpu=output("lscpu"),
        affinity=sorted(os.sched_getaffinity(0)),
        pinning=None
        if args.no_pin or (args.nested_smoke and not args.pin)
        else host_pinning(args.pin),
        repo=rev(REPO),
        qemu_commit=rev(qroot),
        qemu_version=qt,
        bpftime_version=output(cfg["bt"] + "/bpftime", "--version"),
        expected_source=BASE,
        expected_qemu=QEMU_COMMIT,
        compiler=(BUILD / "compiler.txt").read_text().strip(),
        python=platform.python_version(),
    )
    # The suite lives in the repo, so HEAD moves. Only the parts it builds on must match.
    shared = ("vmm-ext/observe", "vmm-ext/common")
    git = ("git", "-c", f"safe.directory={REPO}", "-C", REPO)
    same = sp.run([*git, "diff", "--quiet", BASE, "--", *shared], capture_output=True).returncode == 0
    info["shared_source_matches"] = same
    if "11.1.4" not in qt or info["qemu_commit"] != QEMU_COMMIT or not same:
        print(
            "WARNING: version differs from pinned baseline or git metadata missing. See environment.json."
        )
    if 5 in plan["experiments"]:
        raw = check_raw(args.raw_image)
        if raw.samefile(cfg["guest"]):
            raise ValueError("system image cannot be test image")
        cfg["raw"] = str(raw)
        fs = output("findmnt", "-J", "-T", str(raw), "-o", "SOURCE,FSTYPE,TARGET", strict=True)
        info["storage"] = dict(
            mount=json.loads(fs),
            devices=output("lsblk", "-J", "-o", "NAME,TYPE,PKNAME,MODEL,ROTA,TRAN,SIZE,FSTYPE"),
            inode=raw.stat().st_ino,
            mtime_ns=raw.stat().st_mtime_ns,
            dev=raw.stat().st_dev,
            size=raw.stat().st_size,
            sha256=digest(raw),
            opts="file+raw cache.direct=on aio=native read-only=on",
        )
    files = [
        Path(cfg["qemu"]),
        Path(cfg["bt"]) / "bpftime",
        BUILD / "loader",
        BUILD / "fixture",
        HERE.parent / "observe/a1_trace.h",
        COMMON / "fio/randread_4k.fio",
        COMMON / "vm_ssh.sh",
    ]
    for pattern in ("*.py", "*.c", "*.h", "*.tsv", "*.sh"):
        files += list(HERE.glob(pattern))
    files += list(BUILD.glob("*.bpf.o")) + list(Path(cfg["bt"]).glob("libbpftime-*.so"))
    for extra in [
        REPO / "build/CMakeCache.txt",
        REPO / "vmm-ext/VERSIONS.md",
        BUILD / "compiler.txt",
        REPO / "third_party/vmlinux/x86/vmlinux.h",
        REPO / "vmm-ext/observe/.output/libbpf.a",
    ]:
        if extra.is_file():
            files.append(extra)
    cache = REPO / "build/CMakeCache.txt"
    if cache.is_file():
        info["cmake"] = [
            l
            for l in cache.read_text(errors="replace").splitlines()
            if l.startswith(
                (
                    "CMAKE_BUILD_TYPE:",
                    "BPFTIME_LLVM_JIT:",
                    "BPFTIME_UBPF_JIT:",
                    "BPFTIME_ENABLE_MPK:",
                    "LLVM_DIR:",
                )
            )
        ]
    info["sha256"] = {str(f): digest(f) for f in files}
    gs = Path(cfg["guest"]).stat()
    info["guest_stat"] = [gs.st_ino, gs.st_size, gs.st_mtime_ns]
    return info


def ssh_command():
    # vm_ssh.sh uses SSH_KEY and SSH_PORT passed explicitly by trial().
    return [
        "bash",
        str(COMMON / "vm_ssh.sh"),
        "-o",
        "ConnectTimeout=3",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "ServerAliveInterval=10",
        "-o",
        "ServerAliveCountMax=3",
    ]


def ticks(p):
    vals = (p / "stat").read_text().rsplit(")", 1)[1].split()
    return int(vals[11]) + int(vals[12])


def host_sample(pid, exit_file):
    p = Path("/proc") / str(pid)
    tids = {}
    for t in (p / "task").iterdir():
        try:
            name = (t / "comm").read_text().strip()
            if name.startswith("IO ") or "iothread" in name.lower() or name == "io0":
                tids[t.name] = dict(
                    name=name,
                    ticks=ticks(t),
                    runtime_ns=int((t / "schedstat").read_text().split()[0]),
                )
        except FileNotFoundError:
            pass
    if len(tids) != 1:
        raise RuntimeError(f"expected one IOThread, found {tids}. Inspect /proc/{pid}/task/*/comm")
    return dict(
        at=time.monotonic_ns(),
        cpu=ticks(p),
        io=tids,
        exits=int(exit_file.read_text()) if exit_file else None,
    )


def kvm_counter(pid):
    root = Path("/sys/kernel/debug/kvm")
    files = sorted(root.glob(f"{pid}-*/exits"))
    if len(files) == 1:
        return files[0], "vm"
    p = root / "exits"
    if p.is_file():
        return p, "host"
    return None, "missing"


def unwind_on_signals():
    """End the VM and restore CPU settings on a stop or a lost terminal too."""

    def leave(n, frame):
        raise SystemExit(128 + n)

    for name in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), leave)


def shutdown_group(p):
    if not p:
        return
    # The launcher is a session leader. Its child may still be alive.
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(p.pid, sig)
        except ProcessLookupError:
            break
        try:
            p.wait(timeout=4)
        except sp.TimeoutExpired:
            pass
        time.sleep(0.1)
    p.wait(timeout=4)


def wait_file(path, proc, seconds=45):
    until = time.monotonic() + seconds
    while not path.is_file():
        if proc.poll() is not None:
            raise RuntimeError(f"loader exited before {path.name}: see tracer.log")
        if time.monotonic() >= until:
            raise TimeoutError(str(path))
        time.sleep(0.04)


class GuestPipe:
    """Line framing with an absolute deadline even for a truncated SSH reply."""

    def __init__(self, p):
        self.p = p
        self.buffer = b""

    def send(self, s):
        self.p.stdin.write((s + "\n").encode())
        self.p.stdin.flush()

    def receive(self, timeout=30):
        import select

        until = time.monotonic() + timeout
        while b"\n" not in self.buffer:
            left = until - time.monotonic()
            if left <= 0 or not select.select([self.p.stdout], [], [], left)[0]:
                raise TimeoutError("guest reply timed out")
            data = os.read(self.p.stdout.fileno(), 65536)
            if not data:
                raise RuntimeError("guest worker stopped, see guest.log")
            self.buffer += data
            if len(self.buffer) > 16000000:
                raise ValueError("excessive guest reply")
        first, self.buffer = self.buffer.split(b"\n", 1)
        return json.loads(first)


def metrics(spec, d, measured, host):
    info = measured["fio"]["jobs"]
    if len(info) != 1:
        raise ValueError("expected a single fio aggregate")
    job = info[0]
    rd = job["read"]
    n = int(rd["total_ios"])
    if (
        job["error"]
        or rd.get("short_ios", 0)
        or rd.get("drop_ios", 0)
        or n <= 0
        or job["write"]["total_ios"]
        or int(rd["io_bytes"]) != 4096 * n
        or rd["iops"] <= 0
    ):
        raise ValueError("fio error, no progress, write, or non-4K read")
    if spec["reads"] and n != spec["reads"]:
        raise ValueError("fixed I/O count mismatch")
    if spec["seconds"] and rd["runtime"] < spec["seconds"] * 950:
        raise ValueError("short fio run")
    a, b = measured["before"], measured["after"]
    reads = b["disk"][0] - a["disk"][0]
    merges = b["disk"][1] - a["disk"][1]
    irq = b["irq"] - a["irq"]
    if (
        a["irq_lines"].keys() != b["irq_lines"].keys()
        or irq < 0
        or merges < 0
        or any(
            len(b["irq_lines"][k]) != len(old) or any(i < j for i, j in zip(b["irq_lines"][k], old))
            for k, old in a["irq_lines"].items()
        )
    ):
        raise ValueError("IRQ counter changed identity or decreased")
    if (
        reads <= 0
        or n - merges != reads
        or b["disk"][2] - a["disk"][2] != 8 * n
        or b["disk"][4] != a["disk"][4]
        or a["disk"][8]
        or b["disk"][8]
    ):
        raise ValueError(f"non-quiescent window: fio={n}, merged={merges}, block reads={reads}")
    x, y = host["before"], host["after"]
    delta = (y["at"] - x["at"]) * 1e-9
    if x["io"].keys() != y["io"].keys() or delta <= 0:
        raise ValueError("IOThread changed")
    tid = next(iter(x["io"]))
    iot = y["io"][tid]["runtime_ns"] - x["io"][tid]["runtime_ns"]
    ticks = y["cpu"] - x["cpu"]
    exits = y["exits"] - x["exits"] if y["exits"] is not None else None
    if ticks < 0 or iot <= 0 or (exits is not None and exits < 0):
        raise ValueError("invalid CPU/exit counts")
    per = rd["clat_ns"]["percentile"]
    vals = dict(
        ios=n,
        reads=reads,
        merges=merges,
        iops=rd["iops"],
        p99_us=per["99.000000"] / 1000,
        p50_us=per["50.000000"] / 1000,
        depth_pct=job.get("iodepth_level", {}),
        fio_ms=rd["runtime"],
        host_s=delta,
        guest_s=(b["monotonic_ns"] - a["monotonic_ns"]) / 1e9,
        irq=irq,
        irq_per_io=irq / n,
        exits=exits,
        exit_scope=host["scope"],
        exits_per_io=exits / n if exits is not None else None,
        qemu_cpu_s=ticks / host["hz"],
        qemu_cpu_pct=100 * ticks / host["hz"] / delta,
        io_cpu_pct=100 * iot / 1e9 / delta,
        io_cpu_ns_per_io=iot / n,
    )
    vals["depth_target_per_job"] = spec["qd"] // spec.get("queues", 1)
    vals["depth_bin_pct"] = vals["depth_pct"].get(str(vals["depth_target_per_job"]))
    if vals["p99_us"] <= 0 or vals["guest_s"] <= 0:
        raise ValueError("invalid guest times")
    return vals, trace_data(d, spec, reads)


def runtime_env():
    # Keep a user's pre-existing runtime knobs (e.g. hybrid execution) out of the experiment.
    base = {k: v for k, v in os.environ.items() if not k.startswith(("BPFTIME_", "SPDLOG_"))}
    return dict(base, BPFTIME_LOG_OUTPUT="console", SPDLOG_LEVEL="info", LC_ALL="C")


def check_agent_log(path):
    messages = path.read_text(errors="replace")
    if "Attach successfully" not in messages or "handler(s) not instantiated" in messages:
        raise RuntimeError(f"agent attachment unconfirmed or incomplete: {path}")


def trial(d, spec, info):
    cfg = info["config"]
    require_quiet(cfg)
    if cfg["raw"] and spec["backend"] == "raw":
        st = check_raw(cfg["raw"]).stat()
        if (st.st_ino, st.st_mtime_ns, st.st_dev) != (
            info["storage"]["inode"],
            info["storage"]["mtime_ns"],
            info["storage"]["dev"],
        ):
            raise BatchStop("SSD image changed since preflight")
    token = "oe_" + secrets.token_hex(10)
    env = dict(
        runtime_env(), SSH_KEY=cfg["key"], SSH_PORT=str(cfg["port"]), BPFTIME_GLOBAL_SHM_NAME=token
    )
    run = qemu_command(spec, cfg, d)
    load = tracer_command(spec, cfg)
    pins = (info.get("pinning") or {}).get("roles")
    if pins:
        # taskset replaces itself with the command, so process IDs are unaffected.
        run = ["taskset", "-c", str(pins["main"])] + run
        load = load and ["taskset", "-c", str(pins["loader"])] + load
    put(d / "commands.json", dict(qemu=run, loader=load, shm_name=token))
    ssh = ssh_command()
    with contextlib.ExitStack() as stack:
        stack.callback(remove_shm, token)  # runs last, after every process has ended

        def start(cmd, log, pipe=False):
            fd = stack.enter_context((d / log).open("wb"))
            p = sp.Popen(
                cmd,
                cwd=d,
                env=env,
                stdin=sp.PIPE if pipe else sp.DEVNULL,
                stdout=sp.PIPE if pipe else fd,
                stderr=fd,
                start_new_session=True,
            )
            stack.callback(shutdown_group, p)
            return p

        loader = None
        if load:
            loader = start(load, "tracer.log")
            wait_file(d / "ready", loader)
        vm = start(run, "qemu.log")
        boot = time.monotonic()
        pinned = False
        while True:
            if vm.poll() is not None:
                raise RuntimeError("VM exited while booting, see qemu.log")
            if loader and loader.poll() is not None:
                raise RuntimeError("loader exited while booting")
            if (d / "qemu.pid").is_file():
                pidtext = (d / "qemu.pid").read_text().strip()
                if pins and not pinned and pidtext:
                    pinned = pin_vm(int(pidtext), pins)
                try:
                    check = sp.run(
                        ssh + ["true"],
                        cwd=d,
                        env=env,
                        timeout=6,
                        stdout=sp.DEVNULL,
                        stderr=sp.DEVNULL,
                    )
                    if check.returncode == 0:
                        break
                except sp.TimeoutExpired:
                    pass
            if time.monotonic() - boot > 240:
                raise TimeoutError("guest SSH, see serial.log")
            time.sleep(2)
        pid = int((d / "qemu.pid").read_text())
        if not Path(f"/proc/{pid}/exe").samefile(cfg["qemu"]) or list(proc_exes(cfg["qemu"])) != [
            pid
        ]:
            raise RuntimeError("unexpected QEMU process or concurrent use of this binary")
        # Again, for threads created during boot.
        if pins and not pin_vm(pid, pins):
            raise RuntimeError(f"cannot identify vCPU and IOThread threads of {pid} to pin them")
        maps = Path(f"/proc/{pid}/maps").read_text()
        agent = any("libbpftime-agent" in l for l in maps.splitlines())
        if agent != (spec["runtime"] == "user"):
            raise RuntimeError("unexpected agent state in QEMU maps")
        if agent and token not in maps:
            raise RuntimeError(
                "agent is not using the per-trial shared memory name; check bpftime version"
            )
        ex, scope = kvm_counter(pid)
        if (
            not ex
            and "3" in spec["block"]
            and 3 in info["experiments"]
            and not cfg["allow_no_exits"]
        ):
            raise RuntimeError(
                "no KVM exits counter; enable debugfs or explicitly pass --allow-no-exits"
            )
        host = dict(
            qemu_pid=pid,
            agent=agent,
            exit_file=str(ex) if ex else None,
            scope=scope,
            hz=os.sysconf("SC_CLK_TCK"),
            boot_s=time.monotonic() - boot,
        )
        worker = start(
            ssh + ["sudo -n python3 -u -c 'import sys;exec(bytes.fromhex(sys.stdin.readline()))'"],
            "guest.log",
            True,
        )
        guest = GuestPipe(worker)
        guest.send((HERE / "guest.py").read_bytes().hex())
        guest.send(
            json.dumps(
                dict(
                    spec=spec, template=(COMMON / "fio/randread_4k.fio").read_text(encoding="utf-8")
                )
            )
        )
        ready = guest.receive()
        if not ready.get("ready"):
            raise RuntimeError("guest not ready")
        put(d / "guest.json", ready)

        def cut(action):
            if loader:
                (d / (action + ".req")).touch(exist_ok=False)
                wait_file(d / (action + ".ok"), loader)

        if not guest.receive().get("armed"):
            raise RuntimeError("warm-up not armed")
        guest.send("go")
        if guest.receive(spec["warmup"] + 120)["rc"]:
            raise RuntimeError("warm-up failed, see guest.log")
        warm = guest.receive()
        put(d / "warmup.json", warm)
        if any(j["error"] or not j["read"]["total_ios"] for j in warm["fio"]["jobs"]):
            raise RuntimeError("warm-up I/O failure")
        if not guest.receive().get("armed"):
            raise RuntimeError("measurement not armed")
        time.sleep(0.15)
        if pins:
            host["pinned"] = check_pins(pid, loader, pins)
        cut("begin")
        host["before"] = host_sample(pid, ex)
        guest.send("go")
        done = guest.receive(max(spec["seconds"] + 120, 180))
        host["after"] = host_sample(pid, ex)
        if pins:
            check_pins(pid, loader, pins)
        put(d / "host.json", host)
        if done["rc"]:
            raise RuntimeError("measurement failed, see guest.log")
        measured = guest.receive()
        cut("end")
        put(d / "measurement.json", measured)
        put(d / "fio.json", measured["fio"])
        guest.send("exit")
        if worker.wait(timeout=15) != 0:
            raise RuntimeError("guest worker failed")
        # Keep tracing through shutdown for the legacy whole-lifetime comparison.
        if list(proc_exes(cfg["qemu"])) != [pid]:
            raise RuntimeError("unexpected QEMU instance")
        sp.run(
            ssh + ["sudo -n poweroff"],
            cwd=d,
            env=env,
            timeout=20,
            stdout=sp.DEVNULL,
            stderr=sp.DEVNULL,
        )
        if vm.wait(timeout=60) != 0 or Path(f"/proc/{pid}").exists():
            raise RuntimeError("unclean VM shutdown")
        if agent:
            check_agent_log(d / "qemu.log")
        cut("finish")
        if loader and loader.wait(timeout=40) != 0:
            raise RuntimeError("loader failed")
        vals, t = metrics(spec, d, measured, host)
        if loader:
            if not (
                t["begin_edge_ns"] <= host["before"]["at"] < host["after"]["at"] <= t["end_edge_ns"]
            ):
                raise RuntimeError("host and tracer windows not nested")
        result = dict(spec=spec, metrics=vals, trace=t)
        put(d / "result.json", result)
        return result


def pretest(root, config):
    """Run each fixture in its own process group. The installed runtime is exercised."""
    for runtime in ("kernel", "user"):
        path = root / runtime
        path.mkdir(parents=True)
        cmd = [
            "sh",
            str(HERE / "fixture.sh"),
            str(BUILD),
            runtime,
            config["bt"],
            str(HERE / "profiles.tsv"),
        ]
        with (path / "test.log").open("w") as f:
            token = secrets.token_hex(10)
            env = dict(runtime_env(), OE_TEST_TOKEN=token)
            p = sp.Popen(cmd, cwd=path, env=env, start_new_session=True, stdout=f, stderr=sp.STDOUT)
            try:
                if p.wait(timeout=420):
                    raise RuntimeError(f"{runtime} fixture failed: see {path}/test.log")
            finally:
                shutdown_group(p)
                remove_shm(f"oe_fix_{token}_")
        if f"FIXTURE PASS {runtime}" not in (path / "test.log").read_text():
            raise RuntimeError("fixture did not finish")
        for mode in (HERE / "profiles.tsv").read_text().splitlines():
            if not mode or mode.startswith("#"):
                continue
            require = path / mode.split()[0] / "whole.txt"
            if not require.is_file():
                raise RuntimeError(f"fixture skipped {require.parent}")
        # Read the live C fixture with the same decoder used by the paper.
        from study import window, difference
        from analyze import raw_stages

        cap = path / "capture"
        pre = window(cap / "before.txt")
        c, hist = difference(pre, window(cap / "after.txt"))
        stages = dict(raw_stages(cap, dict(counters=c, hist=hist, first=pre[0])))
        if len(stages) != 6 or any(len(x) != (128 if i == 4 else 512) for i, x in stages.items()):
            raise RuntimeError("fixture trace lengths")
        print(f"PASS {runtime} fixture + Python replay", flush=True)
