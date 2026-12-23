"""Read-only guest worker. Sent over one SSH connection to the snapshot guest."""
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DISK=Path("/sys/block/vda")

def send(obj):
    print(json.dumps(obj,separators=(",",":")),flush=True)

def sample():
    disk=[int(x) for x in (DISK/"stat").read_text().split()]
    lines=Path("/proc/interrupts").read_text().splitlines()
    ncpu=len(lines[0].split())
    virt=(DISK/"device").resolve().name
    rows={}
    for line in lines:
        if not re.search(r"\b"+re.escape(virt)+r"-req(?:[.\-]\d+)?\b",line): continue
        key,tail=line.split(":",1)
        numbers=tail.split()[:ncpu]
        rows[key.strip()]=[int(x) for x in numbers]
    if not rows: raise RuntimeError(f"cannot identify {virt}-req interrupts in /proc/interrupts")
    return dict(disk=disk,irq_lines=rows,virtio=virt,irq=sum(map(sum,rows.values())),
                monotonic_ns=time.monotonic_ns())

def job_text(template,spec,warm):
    expected=["[global]","filename=/dev/vda","rw=randread","bs=4k","direct=1","ioengine=libaio",
              "iodepth=$"+"{IODEPTH}","time_based=1","runtime=$"+"{RUNTIME}","group_reporting=1","[randread]"]
    fields=[line.strip() for line in template.splitlines() if line.strip() and not line.lstrip().startswith((";","#"))]
    if fields!=expected: raise ValueError("the job must match the pinned A1 4 KiB randread template")
    template="\n".join(fields)+"\n"
    if spec["reads"] and not warm:
        template=re.sub(r"(?m)^time_based=1[ \t]*$","",template)
        template=template.replace("runtime=$"+"{RUNTIME}","io_size="+str(spec["reads"]*4096))
        if "runtime=" in template or "io_size=" not in template:
            raise ValueError("job is not fixed-size")
    template=template.replace("[randread]",f"randseed={spec['randseed']}\n[randread]")
    if spec["queues"]==2:
        template=template.replace("[randread]","[randread]\nnumjobs=2\ncpus_allowed=0,1\ncpus_allowed_policy=split")
    return template

def main():
    setup=json.loads(sys.stdin.readline())
    spec=setup["spec"]
    serial=(DISK/"serial").read_text().strip()
    if serial!="observer-lab" or int((DISK/"size").read_text())!=16777216:
        raise RuntimeError("expected dedicated 8 GiB observer-lab test device /dev/vda")
    readonly=(DISK/"ro").read_text().strip()=="1"
    if spec["backend"]=="raw" and not readonly:
        raise RuntimeError("SSD image is not exposed read-only")
    queues=len(list((DISK/"mq").glob("[0-9]*")))
    if queues!=spec["queues"]: raise RuntimeError(f"guest queue count {queues}")
    send(dict(ready=True,serial=serial,readonly=readonly,queues=queues,kernel=platform.release(),
              fio=subprocess.check_output(["fio","--version"],text=True).strip(),
              initial=sample()))
    for warm in [True,False]:
        seconds=spec["warmup"] if warm else spec["seconds"]
        env=dict(os.environ,RUNTIME=str(seconds),IODEPTH=str(spec["qd"]//spec["queues"]),
                 LC_ALL="C")
        job=job_text(setup["template"],spec,warm)
        with tempfile.NamedTemporaryFile("w",dir="/run",suffix=".fio") as f:
            f.write(job)
            f.flush()
            send(dict(armed=True))
            if sys.stdin.readline().strip()!="go": raise RuntimeError("expected go")
            before=sample()
            p=subprocess.run(["fio","--readonly","--output-format=json","--eta=never",f.name],
                             capture_output=True,text=True,env=env,timeout=max(120,seconds+90))
            after=sample()
            send(dict(done=True,rc=p.returncode))
            if p.returncode:
                raise RuntimeError(f"fio returned {p.returncode}: {p.stderr[-1200:]} {p.stdout[-500:]}")
            send(dict(fio=json.loads(p.stdout),stderr=p.stderr[-2000:],job=job,
                      before=before,after=after))
    sys.stdin.readline()  # wait for host to close the measurement window

if __name__=="__main__": main()
