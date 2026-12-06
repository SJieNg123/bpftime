#!/usr/bin/env python3
"""
run_matrix.py - run the A1 experiment matrix (G0..G5), interleaved and shuffled.

usage:
  sudo ./scripts/run_matrix.py configs/matrix_quick.yaml            # new run
  sudo ./scripts/run_matrix.py configs/matrix_quick.yaml --dry-run  # only show the plan
  sudo ./scripts/run_matrix.py configs/matrix.yaml --out results/raw/<dir>   # resume

groups:
  G0  no tracing
  G1  QEMU built-in trace (simple backend), events that match the A1 hooks
  G2  a1_trace, kernel uprobe, ringbuf mode
  G3  a1_trace under bpftime, ringbuf mode
  G4  a1_trace under bpftime, hist mode
  G5  a1_trace under bpftime, hist mode, --sample N (all 6 probes)

Every run is stored in <out>/r<round>/<config-id>/:
  fio.json warmup.json hist.csv(G2-G5) tracer.log pidstat.txt qemu.log meta.json
meta.json also holds guest interrupts and L1 VM exits during the measured fio.
All QEMU instances run as root (this script needs sudo), for every group.
"""
import argparse
import datetime
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import time

try:
    import yaml
except ImportError:
    sys.exit("python3-yaml is missing: sudo apt install -y python3-yaml")

HERE = os.path.dirname(os.path.abspath(__file__))
OBS = os.path.dirname(HERE)                         # vmm-ext/observe
REPO = os.path.dirname(os.path.dirname(OBS))        # repo root
COMMON = os.path.join(REPO, "vmm-ext", "common")
USER = os.environ.get("SUDO_USER") or os.environ.get("USER", "root")
USER_HOME = os.path.expanduser("~" + USER)
QEMU = os.environ.get("QEMU", os.path.join(USER_HOME, "src/qemu/build/qemu-system-x86_64"))
QEMU_SRC = os.path.dirname(os.path.dirname(QEMU))
VM_DIR = os.path.join(USER_HOME, "vmm-images")
BPFTIME_DIR = os.path.join(USER_HOME, ".bpftime")
BPFTIME = os.path.join(BPFTIME_DIR, "bpftime")
A1 = os.path.join(OBS, "a1_trace")
KVM_EXITS = "/sys/kernel/debug/kvm/exits"

# probe count -> a1_trace --probes (hooks added in the order of the manual)
PROBE_SETS = {
    1: ["push"],
    2: ["pop", "push"],
    4: ["pop", "submit", "done", "push"],
    6: ["kick", "pop", "submit", "done", "push", "notify"],
}
# A1 hook -> QEMU trace events at the same place (checked against v11.1.4)
G1_EVENTS = {
    "kick": ["virtio_queue_notify"],              # virtio_queue_notify_vq
    "pop": ["virtqueue_pop"],
    "submit": ["blk_co_preadv", "blk_co_pwritev"],
    "done": ["virtio_blk_rw_complete"],
    "push": ["virtqueue_fill"],                   # virtqueue_push = fill + flush
    "notify": ["virtio_notify_irqfd_deferred_fn"],
}
GUEST_IRQ_CMD = ("awk '/virtio.*req/ {for(i=2;i<=NF;i++) if($i ~ /^[0-9]+$/) s+=$i} "
                 "END {print s+0}' /proc/interrupts")


def log(msg):
    print(msg, flush=True)


def sh(cmd, **kw):
    return subprocess.run(cmd, check=True, text=True, **kw)


def out_of(cmd):
    try:
        return subprocess.run(cmd, text=True, capture_output=True, timeout=30).stdout.strip()
    except Exception:
        return ""


# ---------------------------------------------------------------- matrix

def expand(cfg):
    confs = []
    for lat in cfg["lat_ns"]:
        for qd in cfg["iodepth"]:
            base = {"lat_ns": lat, "iodepth": qd}
            for g in cfg["groups"]:
                if g == "G0":
                    confs.append(dict(base, group=g, probes=0, sample_n=1))
                elif g in ("G1", "G2", "G3", "G4"):
                    for p in cfg["probes"]:
                        confs.append(dict(base, group=g, probes=p, sample_n=1))
                elif g == "G5":
                    for n in cfg["sample_n"]:
                        confs.append(dict(base, group=g, probes=6, sample_n=n))
                else:
                    sys.exit(f"unknown group {g}")
    for c in confs:
        tag = {"G0": "", "G5": f"_s{c['sample_n']}"}.get(c["group"], f"_p{c['probes']}")
        c["id"] = f"{c['group']}{tag}_lat{c['lat_ns']}_qd{c['iodepth']}"
    return confs


# ---------------------------------------------------------------- environment

def environment():
    git = ["git", "-c", "safe.directory=*", "-C"]
    cpu = ""
    try:
        for line in open("/proc/cpuinfo"):
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    return {
        "hostname": out_of(["hostname"]),
        "kernel": out_of(["uname", "-r"]),
        "cpu": cpu,
        "nproc": os.cpu_count(),
        "virt": out_of(["systemd-detect-virt"]),
        "repo_commit": out_of(git + [REPO, "rev-parse", "HEAD"]),
        "repo_dirty": bool(out_of(git + [REPO, "status", "--porcelain", "--untracked-files=no"])),
        "qemu_commit": out_of(git + [QEMU_SRC, "rev-parse", "HEAD"]),
        "qemu": QEMU,
        "bpftime": BPFTIME,
    }


def precheck(confs):
    if os.geteuid() != 0:
        sys.exit("run with sudo")
    for path in (QEMU, os.path.join(VM_DIR, "guest.qcow2")):
        if not os.path.exists(path):
            sys.exit(f"missing {path}")
    groups = {c["group"] for c in confs}
    if groups & {"G2", "G3", "G4", "G5"}:
        log("building a1_trace (make) ...")
        sh(["sudo", "-u", USER, "make", "-C", OBS], stdout=subprocess.DEVNULL)
    if groups & {"G3", "G4", "G5"} and not os.path.exists(BPFTIME):
        sys.exit(f"missing {BPFTIME}")
    if "G1" in groups:
        avail = out_of([QEMU, "-trace", "help"]).split()
        need = sorted({e for evs in G1_EVENTS.values() for e in evs})
        miss = [e for e in need if e not in avail]
        if miss:
            sys.exit(f"QEMU has no trace event(s): {miss}")
    if not shutil.which("pidstat"):
        log("WARNING: pidstat not found (sudo apt install -y sysstat); CPU usage not recorded")
    if not os.access(KVM_EXITS, os.R_OK):
        subprocess.run(["mount", "-t", "debugfs", "none", "/sys/kernel/debug"],
                       stderr=subprocess.DEVNULL)
    if not os.access(KVM_EXITS, os.R_OK):
        log(f"WARNING: cannot read {KVM_EXITS}; exits/req not recorded")


# ---------------------------------------------------------------- one run

def clean_bpftime_shm():
    import glob
    for p in glob.glob("/tmp/bpftime-shm-*.lock") + glob.glob("/dev/shm/bpftime*"):
        try:
            os.remove(p)
        except OSError:
            pass


def tracer_cmd(c, csv):
    if c["group"] not in ("G2", "G3", "G4", "G5"):
        return None                              # G0, G1: no eBPF tracer
    probes = ",".join(PROBE_SETS[c["probes"]])
    a1 = [A1, "--qemu", QEMU, "--probes", probes, "--out", csv]
    g = c["group"]
    if g == "G2":
        return a1 + ["--mode", "rb"]
    wrap = [BPFTIME, "-i", BPFTIME_DIR, "load"]
    if g == "G3":
        return wrap + a1 + ["--mode", "rb"]
    if g == "G4":
        return wrap + a1 + ["--mode", "hist"]
    if g == "G5":
        return wrap + a1 + ["--mode", "hist", "--sample", str(c["sample_n"])]
    return None


def start_tracer(cmd, logpath):
    f = open(logpath, "w")
    p = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.time() + 60
    while time.time() < deadline:
        time.sleep(0.5)
        if p.poll() is not None:
            raise RuntimeError(f"tracer exited early, see {logpath}")
        with open(logpath) as lf:
            if "waiting for I/O" in lf.read():
                return p, f
    raise RuntimeError(f"tracer did not attach within 60 s, see {logpath}")


def stop_tracer(p, f):
    """SIGINT the whole process group (bpftime CLI + a1_trace) and wait until
    every process in it has exited, so hist.csv is completely written."""
    if p is None:
        return
    try:
        os.killpg(p.pid, signal.SIGINT)
    except ProcessLookupError:
        pass
    deadline = time.time() + 60
    while time.time() < deadline:
        p.poll()
        try:
            os.killpg(p.pid, 0)                  # anyone left in the group?
        except ProcessLookupError:
            break
        time.sleep(0.2)
    else:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    p.wait()
    f.close()


def guest_irqs():
    r = subprocess.run([os.path.join(COMMON, "vm_ssh.sh"), GUEST_IRQ_CMD],
                       text=True, capture_output=True, timeout=30)
    try:
        return int(r.stdout.strip())
    except ValueError:
        return None


def kvm_exits():
    try:
        return int(open(KVM_EXITS).read())
    except (OSError, ValueError):
        return None


def fio(out, secs, qd):
    sh([os.path.join(COMMON, "run_fio.sh"), out, str(secs), str(qd)],
       stdout=subprocess.DEVNULL, timeout=secs + 120)


def iops_of(path):
    try:
        return json.load(open(path))["jobs"][0]["read"]["iops"]
    except Exception:
        return None


def run_one(c, rdir, cfg, rnd):
    os.makedirs(rdir, exist_ok=True)
    meta = {"config": c, "round": rnd, "status": "running",
            "start": datetime.datetime.now().isoformat(timespec="seconds"),
            "warmup": cfg["warmup"], "runtime": cfg["runtime"],
            "num_queues": cfg["num_queues"]}
    json.dump(meta, open(os.path.join(rdir, "meta.json"), "w"), indent=1)

    tracer = tf = pidstat = None
    trace_bin = os.path.join(rdir, "trace.bin")
    try:
        clean_bpftime_shm()
        cmd = tracer_cmd(c, os.path.join(rdir, "hist.csv"))
        meta["tracer_cmd"] = cmd
        if cmd:
            tracer, tf = start_tracer(cmd, os.path.join(rdir, "tracer.log"))

        env = dict(os.environ, LAT_NS=str(c["lat_ns"]))
        extra = f"-global virtio-blk-pci.num-queues={cfg['num_queues']}"
        if c["group"] == "G1":
            evfile = os.path.join(rdir, "events.txt")
            with open(evfile, "w") as ef:
                for hook in PROBE_SETS[c["probes"]]:
                    for ev in G1_EVENTS[hook]:
                        ef.write(ev + "\n")
            extra += f" -trace events={evfile},file={trace_bin}"
        env["QEMU_EXTRA"] = extra
        if c["group"] in ("G3", "G4", "G5"):
            env["QEMU_WRAPPER"] = f"{BPFTIME} -i {BPFTIME_DIR} start"
        else:
            env.pop("QEMU_WRAPPER", None)
        meta["qemu_extra"] = extra
        meta["qemu_wrapper"] = env.get("QEMU_WRAPPER", "")
        sh([os.path.join(COMMON, "run_vm.sh")], env=env,
           stdout=subprocess.DEVNULL, timeout=300)

        qpid = open(os.path.join(VM_DIR, "qemu.pid")).read().strip()
        if shutil.which("pidstat"):
            pidstat = subprocess.Popen(["pidstat", "-t", "-p", qpid, "1"],
                                       stdout=open(os.path.join(rdir, "pidstat.txt"), "w"),
                                       stderr=subprocess.DEVNULL)

        fio(os.path.join(rdir, "warmup.json"), cfg["warmup"], c["iodepth"])
        irq0, exit0 = guest_irqs(), kvm_exits()
        t0 = time.time()
        fio(os.path.join(rdir, "fio.json"), cfg["runtime"], c["iodepth"])
        meta["fio_wall_s"] = round(time.time() - t0, 2)
        irq1, exit1 = guest_irqs(), kvm_exits()
        meta["guest_irqs"] = None if None in (irq0, irq1) else irq1 - irq0
        meta["kvm_exits"] = None if None in (exit0, exit1) else exit1 - exit0
        if tracer is not None and tracer.poll() is not None:
            raise RuntimeError("tracer died during the run, see tracer.log")
        meta["status"] = "ok"
    except Exception as e:                       # keep going with the next run
        meta["status"] = "failed"
        meta["error"] = repr(e)
    finally:
        if pidstat:
            pidstat.terminate()
            pidstat.wait()
        try:
            shutil.copy(os.path.join(VM_DIR, "qemu.log"), os.path.join(rdir, "qemu.log"))
        except OSError:
            pass
        subprocess.run([os.path.join(COMMON, "stop_vm.sh")],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        stop_tracer(tracer, tf)
        if (tracer is not None and meta["status"] == "ok"
                and not os.path.exists(os.path.join(rdir, "hist.csv"))):
            meta["status"] = "failed"
            meta["error"] = "tracer wrote no hist.csv, see tracer.log"
        if os.path.exists(trace_bin):            # G1 trace can be huge: keep its size only
            meta["trace_bin_bytes"] = os.path.getsize(trace_bin)
            os.remove(trace_bin)
        meta["end"] = datetime.datetime.now().isoformat(timespec="seconds")
        json.dump(meta, open(os.path.join(rdir, "meta.json"), "w"), indent=1)
    return meta


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("matrix", help="configs/matrix.yaml or configs/matrix_quick.yaml")
    ap.add_argument("--out", help="output dir (default results/raw/<timestamp>); "
                                  "an existing dir is resumed: finished runs are skipped")
    ap.add_argument("--only", help="comma list of groups to run, e.g. G0,G3")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and exit")
    args = ap.parse_args()

    cfg = yaml.safe_load(open(args.matrix))
    confs = expand(cfg)
    if args.only:
        keep = set(args.only.split(","))
        confs = [c for c in confs if c["group"] in keep]
    rounds = int(cfg["rounds"])
    per_run = 15 + cfg["warmup"] + cfg["runtime"] + 15     # boot + fio + shutdown/tracer
    total = len(confs) * rounds
    log(f"{len(confs)} configs x {rounds} rounds = {total} runs, "
        f"about {total * per_run / 60:.0f} min")

    plan = []
    for r in range(1, rounds + 1):
        order = list(confs)
        random.Random(cfg["seed"] + r).shuffle(order)
        plan.append([c["id"] for c in order])
    if args.dry_run:
        for r, ids in enumerate(plan, 1):
            log(f"round {r}: " + " ".join(ids))
        return

    precheck(confs)
    out = args.out or os.path.join(OBS, "results", "raw",
                                   datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    byid = {c["id"]: c for c in confs}
    json.dump({"matrix_file": args.matrix, "matrix": cfg, "plan": plan,
               "environment": environment(), "argv": sys.argv},
              open(os.path.join(out, "plan.json"), "w"), indent=1)
    log(f"output: {out}")

    done = failed = skipped = 0
    t_start = time.time()
    for r, ids in enumerate(plan, 1):
        for cid in ids:
            n = done + failed + skipped + 1
            rdir = os.path.join(out, f"r{r}", cid)
            mpath = os.path.join(rdir, "meta.json")
            if os.path.exists(mpath) and json.load(open(mpath)).get("status") == "ok":
                skipped += 1
                log(f"[{n}/{total}] r{r} {cid}: already done, skip")
                continue
            t0 = time.time()
            m = run_one(byid[cid], rdir, cfg, r)
            dt = time.time() - t0
            if m["status"] == "ok":
                done += 1
                iops = iops_of(os.path.join(rdir, "fio.json")) or 0
                log(f"[{n}/{total}] r{r} {cid}: ok  IOPS={iops:.0f}  ({dt:.0f} s)")
            else:
                failed += 1
                log(f"[{n}/{total}] r{r} {cid}: FAILED ({m.get('error')})")
    log(f"finished: {done} ok, {failed} failed, {skipped} skipped, "
        f"{(time.time() - t_start) / 60:.1f} min  ->  {out}")
    # results dir belongs to the user, not root
    subprocess.run(["chown", "-R", f"{USER}:{USER}", out])


if __name__ == "__main__":
    main()
