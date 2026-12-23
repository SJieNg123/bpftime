#!/usr/bin/env python3
"""Offline tests with SYNTHETIC data. Never start QEMU or touch a guest."""

from pathlib import Path
import contextlib
import csv
import io
import os
import tempfile
import unittest
from unittest import mock
import numpy as np

import audit_a1
import check_done
import analyze as a
import guest
import hostio as h
import lab
import prepare_ssd
import run_a1
import study as s


def manifest(*args):
    return s.design(lab.options(["quick", "--experiments", "all", "--reads", "4096", *args]))


def fake_snapshot(path, c, hist, at):
    vals = dict(c, begin_ns=at, end_ns=at + 2)
    for st, row in enumerate(hist):
        for i, n in enumerate(row):
            if n:
                vals[f"h{st}_{i}"] = n
    path.write_text("".join(f"{k} {v}\n" for k, v in vals.items()))


def make_run(path, spec):
    path.mkdir(parents=True)
    tag = spec["group"]
    n = 4096
    b = {
        "disk": [2, 0, 0, 0, 0, 0, 0, 0, 0],
        "irq_lines": {"9": [2, 1]},
        "irq": 3,
        "monotonic_ns": 0,
    }
    z = {
        "disk": [n + 2, 0, n * 8, 0, 0, 0, 0, 0, 0],
        "irq_lines": {"9": [514, 1]},
        "irq": 515,
        "monotonic_ns": 4 * 10**9,
    }
    speed = 1 if tag == "G0" else 0.83
    rd = dict(
        total_ios=n,
        io_bytes=n * 4096,
        iops=1024 * speed,
        runtime=4000,
        clat_ns={"percentile": {"50.000000": 2200, "99.000000": 9100 / speed}},
    )
    job = dict(read=rd, write={"total_ios": 0}, error=0, iodepth_level={"1": 2, "32": 98})
    meas = {"fio": {"jobs": [job]}, "before": b, "after": z}
    host = dict(
        scope="vm",
        hz=100,
        before=dict(at=10, cpu=20, io={"5": {"runtime_ns": 1}}, exits=200),
        after=dict(at=4000000010, cpu=320, io={"5": {"runtime_ns": 2000000001}}, exits=1200),
    )
    s.put(path / "measurement.json", meas)
    s.put(path / "fio.json", meas["fio"])
    s.put(path / "host.json", host)
    for f in ("guest", "warmup", "commands"):
        s.put(path / (f + ".json"), {})
    if tag != "G0":
        c = {
            k: 0
            for k in "kick pop_calls pop sub_r sub_w done push notify eligible matched nsample partial bad drop insert_err delete_err stale q0pop q1pop q0push q1push wrong_q ev_req ev_notify ev_bad written".split()
        }
        hist = [[0] * s.NBUCKET for _ in range(6)]
        before = dict(c)
        if tag not in s.MICRO:
            before.update(pop=3, push=3, eligible=1)
            c.update(
                kick=n // 4, pop_calls=n + n // 4, pop=n, sub_r=n, done=n, push=n, notify=n // 4
            )
            if tag == "mq":
                c.update(matched=n, q0pop=n // 2, q1pop=n // 2, q0push=n // 2, q1push=n // 2)
            elif tag not in s.COUNT:
                req = np.arange(n, dtype=np.uint64)
                t = np.zeros((n, 7), dtype="<u8")
                t[:, 0] = a.EV_REQ
                t[:, 1] = req + 3
                t[:, 2] = 100000 + req // 4 * 10000
                t[:, 3] = t[:, 2] + (req % 4 + 1) * 10
                t[:, 4] = t[:, 3] + (req % 31 + 1) * 20
                t[:, 5] = t[:, 2] + 4000 - (req % 4) * 500
                t[:, 6] = t[:, 5] + 100 + (req % 29)
                notify = np.zeros((n // 4, 7), dtype="<u8")
                notify[:, 0] = a.EV_NOTIFY
                notify[:, 1] = np.arange(n // 4) + 1
                notify[:, 2] = t[::4, 6]
                notify[:, 3] = notify[:, 2] + (notify[:, 1] % 9 + 1) * 8
                q = t[t[:, 1] % spec["sample"] == 0, 2:]
                u = notify[notify[:, 1] % spec["sample"] == 0]
                c.update(matched=len(q), nsample=len(u), eligible=len(notify))
                for i in range(4):
                    hist[i] = a.buckets(q[:, i + 1] - q[:, i])
                hist[4] = a.buckets(u[:, 3] - u[:, 2])
                hist[5] = a.buckets(q[:, 4] - q[:, 0])
                if tag in ("G2", "G3", "capture"):
                    c.update(ev_req=len(q), ev_notify=len(u))
                if tag == "capture":
                    c["written"] = n + len(u)
                    np.vstack([t.reshape(-1, 4, 7)[:, ::-1].reshape(-1, 7), notify]).tofile(
                        path / "window.bin"
                    )
        warm = [[0] * s.NBUCKET for _ in range(6)]
        if sum(hist[0]):
            for row in warm:
                row[75] = 100
        fake_snapshot(path / "before.txt", before, warm, 1)
        total = {k: before[k] + c[k] for k in c}
        sums = [[v + w for v, w in zip(x, y)] for x, y in zip(warm, hist)]
        fake_snapshot(path / "after.txt", total, sums, 5000000000)
        fake_snapshot(path / "whole.txt", total, sums, 6000000000)
    vals, t = h.metrics(spec, path, meas, host)
    r = dict(spec=spec, metrics=vals, trace=t)
    s.put(path / "result.json", r)
    lab.mark_complete(path)
    return r


def synthetic(root, plots=False):
    plan = manifest("--depths", "1,32", "--mq-check")
    plan["synthetic"] = True
    s.put(root / "plan.json", plan)
    for spec in plan["runs"]:
        make_run(root / "runs" / spec["id"], spec)
    return a.analyze(root, root / "report", plots=plots)


class LabTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.d = Path(work.name)

    def spec(self, g):
        return next(r for r in manifest()["runs"] if r["group"] == g)

    def test_plan(self):
        p = s.design(lab.options(["full", "--experiments", "all", "--mq-check"]))
        self.assertEqual(len(p["runs"]), 695)
        self.assertEqual(len({r["id"] for r in p["runs"]}), 695)
        self.assertEqual(p, s.design(lab.options(["full", "--experiments", "all", "--mq-check"])))
        self.assertEqual(len([r for r in p["runs"] if r["backend"] == "raw"]), 55)
        self.assertEqual(len([r for r in p["runs"] if r["block"] == "14"]), 50)
        self.assertEqual([r["block"] for r in p["runs"]], ["23"] * 540 + ["14"] * 50 + ["5"] * 105)
        # Conditions are contiguous, and both depths of a delay are neighbours.
        for rnd in range(1, 6):
            order = [
                (r["lat_ns"], r["qd"]) for r in p["runs"] if r["block"] == "23" and r["round"] == rnd
            ]
            blocks = [x for i, x in enumerate(order) if i == 0 or x != order[i - 1]]
            self.assertEqual(len(blocks), 6)
            self.assertEqual([x[0] for x in blocks[::2]], [x[0] for x in blocks[1::2]])
        place = {(r["round"], r["lat_ns"], r["qd"], r["group"]): i for i, r in enumerate(p["runs"][:540])}
        for key, i in place.items():
            self.assertLess(abs(i - place[key[:3] + ("G0",)]), 18)
        first = [r["group"] for r in p["runs"][:540:18]]
        self.assertGreater(len(set(first)), 8)
        for args in [("--depths", "8"), ("--lat-ns", "-1"), ("--rounds", "0"), ("--reads", "1")]:
            with self.assertRaises(ValueError):
                manifest(*args)

    def test_commands(self):
        cfg = dict(qemu="/x q", bt="/b", guest="/x,g", port=2222, raw="/x,z.raw")
        p = manifest("--mq-check")
        for r in p["runs"]:
            cmd = h.qemu_command(r, cfg, self.d)
            loader = h.tracer_command(r, cfg)
            self.assertEqual(loader is None, r["group"] == "G0")
            self.assertEqual("start" in cmd, r["runtime"] == "user")
            self.assertTrue("snapshot=on" in " ".join(cmd))
            self.assertTrue("serial=observer-lab" in " ".join(cmd))
            if r["backend"] == "raw":
                self.assertIn('"read-only":true', " ".join(cmd))
                self.assertIn('"direct":true', " ".join(cmd))
                self.assertTrue('aio":"native' in " ".join(cmd))
            else:
                self.assertIn("null-co", " ".join(cmd))

    def test_fio(self):
        path = h.COMMON / "fio/randread_4k.fio"
        template = (
            path.read_text(encoding="utf-8")
            if path.exists()
            else "[global]\nfilename=/dev/vda\nrw=randread\nbs=4k\ndirect=1\nioengine=libaio\niodepth=$"
            + "{IODEPTH}\ntime_based=1\nruntime=$"
            + "{RUNTIME}\ngroup_reporting=1\n[randread]\n"
        )
        spec = self.spec("capture")
        self.assertIn("time_based=1", guest.job_text(template, spec, True))
        timed = guest.job_text(template, spec, False)
        self.assertNotIn("time_based=", timed)
        self.assertIn("io_size=16777216", timed)
        self.assertIn("randseed=", timed)
        with self.assertRaises(ValueError):
            guest.job_text(template.replace("randread", "randwrite"), spec, False)

    def test_boundary_math(self):
        for start in range(100):
            for n in (1, 4, 16, 64):
                self.assertEqual(
                    s.expected(start, 133, n), sum(i % n == 0 for i in range(start, start + 133))
                )
        v = np.arange(17, dtype=np.uint64)
        self.assertEqual(a.buckets(v, s.A1_SUB)[:13], [1] * 8 + [2] * 4 + [1])
        self.assertEqual(a.exact(v), 16)
        for n in (s.NBUCKET, s.A1_NBUCKET):
            self.assertIsNone(s.quantile([0] * n))
            self.assertIsNone(s.quantile([0] * (n - 1) + [1]))
        self.assertEqual(s.quantile([0] * 8 + [100] + [0], sub=s.A1_SUB), 9.98)

    def test_histogram(self):
        v = np.arange(65, dtype=np.uint64)
        fine = a.buckets(v)
        self.assertEqual(len(fine), s.NBUCKET)
        self.assertEqual(fine[:32], [1] * 32)
        self.assertEqual(fine[32:49], [2] * 16 + [1])
        for sub, n in ((s.SUB, s.NBUCKET), (s.A1_SUB, s.A1_NBUCKET)):
            lo = [s.b_lo(i, sub) for i in range(n + 1)]
            self.assertTrue(all(x < y for x, y in zip(lo, lo[1:])))
            self.assertEqual(lo[-1], 2**33)
            self.assertLessEqual(max((y - x) / x for x, y in zip(lo[sub:], lo[sub + 1 :])), 1 / sub)
        self.assertEqual(a.buckets(np.array([2**40], dtype=np.uint64))[-1], 1)
        # A narrow stage, the hard case for a coarse histogram.
        x = np.random.default_rng(7).normal(1080, 25, 200000).astype(np.uint64)
        err = {n: abs(a.pct(s.quantile(a.buckets(x, n), sub=n), a.exact(x))) for n in (4, 16)}
        self.assertLess(err[16], 3)
        self.assertGreater(err[4], err[16])
        header = (s.HERE / "common.h").read_text()
        self.assertIn(f"#define OE_SUB {s.SUB}\n", header)
        self.assertIn(f"#define OE_NBUCKET {s.NBUCKET}\n", header)

    def test_capture(self):
        p = self.d / "capture"
        spec = self.spec("capture")
        r = make_run(p, spec)
        vals = dict(a.raw_stages(p, r["trace"]))
        self.assertEqual(list(vals[0][:4]), [10, 20, 30, 40])
        self.assertEqual(len(vals[4]), 1024)
        self.assertEqual(len(vals[1]), 4096)
        self.assertTrue(lab.check_completed(p, spec))
        data = np.fromfile(p / "window.bin", dtype="<u8").reshape(-1, 7)
        data[1, 1] = data[0, 1]
        data.tofile(p / "window.bin")
        with self.assertRaises(ValueError):
            list(a.raw_stages(p, r["trace"]))
        with self.assertRaises(ValueError):
            lab.check_completed(p, spec)

    def test_failures(self):
        spec = self.spec("capture")
        path = self.d / "run"
        make_run(path, spec)
        original = (path / "after.txt").read_text()
        for k in ("partial", "drop", "bad", "wrong_q", "insert_err", "ev_bad"):
            (path / "after.txt").write_text(original.replace("\n" + k + " 0\n", "\n" + k + " 1\n"))
            with self.assertRaises(ValueError):
                s.trace_data(path, spec, 4096)
        (path / "after.txt").write_text(original)
        with self.assertRaises(ValueError):
            s.trace_data(path, spec, 4097)
        (path / "window.bin").write_bytes(b"truncated")
        with self.assertRaises(ValueError):
            s.trace_data(path, spec, 4096)

    def test_io_guard(self):
        spec = self.spec("G0")
        path = self.d / "g"
        make_run(path, spec)
        m = s.get(path / "measurement.json")
        host = s.get(path / "host.json")
        m["after"]["disk"][1] = 10
        with self.assertRaises(ValueError):
            h.metrics(spec, path, m, host)
        m["after"]["disk"][0] -= 10
        self.assertEqual(h.metrics(spec, path, m, host)[0]["reads"], 4086)
        m["fio"]["jobs"][0]["write"]["total_ios"] = 1
        with self.assertRaises(ValueError):
            h.metrics(spec, path, m, host)

    def test_ssd_guard(self):
        path = self.d / "new.raw"
        if os.name == "posix":
            small = prepare_ssd.create(path, size=4096)
            self.assertEqual(s.digest(path), small)
            self.assertEqual(h.check_raw(path, 4096), path.resolve())
        else:
            path.write_bytes(b"untouched")
        before = path.read_bytes()
        with self.assertRaises(FileExistsError):
            prepare_ssd.create(path, size=1)
        self.assertEqual(path.read_bytes(), before)
        with self.assertRaises(ValueError):
            h.check_raw(path)
        with self.assertRaises(ValueError):
            h.check_raw(self.d)

    def test_linux_capture_files(self):
        for runtime in ("kernel", "user"):
            path = s.HERE / "validation" / runtime
            start = s.window(path / "before.txt")
            # Recorded with the first release, which used the A1 histogram.
            c, coarse = s.difference(start, s.window(path / "after.txt"))
            t = np.fromfile(path / "window.bin", dtype="<u8").reshape(-1, 7)
            req, note = t[t[:, 0] == a.EV_REQ, 2:], t[t[:, 0] == a.EV_NOTIFY, 2:]
            stages = [req[:, i + 1] - req[:, i] for i in range(4)]
            stages += [note[:, 1] - note[:, 0], req[:, 4] - req[:, 0]]
            self.assertEqual([a.buckets(x, s.A1_SUB) for x in stages], [h[:128] for h in coarse])
            hist = [a.buckets(x) for x in stages]
            self.assertEqual(
                (c["pop"], c["push"], c["matched"], c["nsample"], c["written"]),
                (512, 512, 512, 128, 640),
            )
            self.assertEqual(c["drop"] + c["bad"] + c["partial"] + c["ev_bad"], 0)
            raw = np.fromfile(path / "window.bin", dtype="<u8").reshape(128, 5, 7)
            np.testing.assert_array_equal(raw[0, :, 0], [0, 0, 0, 0, 1])
            np.testing.assert_array_equal(raw[:, :4, 1], np.arange(512).reshape(-1, 4)[:, ::-1])
            np.testing.assert_array_equal(raw[:, 4, 1], np.arange(128))
            data = dict(a.raw_stages(path, dict(counters=c, hist=hist, first=start[0])))
            self.assertEqual(len(data), 6)
            np.testing.assert_array_equal(data[0] + data[1] + data[2] + data[3], data[5])

    def test_linux_guest_files(self):
        root = s.HERE / "validation"
        files = sorted((root / "guest").glob("*.json"))
        self.assertEqual(len(files), 5)
        cases = []
        # The host data below are stubs, deliberately missing KVM exits.
        dummy = dict(
            scope="missing",
            hz=100,
            before=dict(at=0, cpu=0, io={"1": {"runtime_ns": 0}}, exits=None),
            after=dict(at=10**9, cpu=0, io={"1": {"runtime_ns": 1}}, exits=None),
        )
        for path in files:
            recorded = s.get(path)
            info = recorded["info"]
            measured = recorded["measured"]
            spec = info["spec"]
            self.assertEqual(info["guest_exit"], 0)
            self.assertEqual(info["guest"]["readonly"], spec["backend"] == "raw")
            self.assertTrue(all(v > 0 for v in info["irq_deltas"].values()))
            self.assertEqual(len(info["irq_deltas"]), spec["queues"])
            vals, trace = h.metrics(spec, self.d, measured, dummy)
            self.assertIsNone(trace)
            self.assertIsNone(vals["exits_per_io"])
            self.assertEqual(info["counters"], {k: vals[k] for k in info["counters"]})
            self.assertEqual(info["guest"]["queues"], spec["queues"])
            cases.append((spec["qd"], spec["lat_ns"], spec["queues"]))
        self.assertEqual(set(cases), {(1, 100000, 1), (32, 0, 1), (32, 10000, 1), (32, 0, 2)})

    def test_matrix_sizes(self):
        for which, n in [("2", 420), ("3", 270), ("1", 50), ("4", 20), ("5", 100), ("all", 690)]:
            self.assertEqual(
                len(s.design(lab.options(["full", "--experiments", which]))["runs"]), n
            )
        self.assertEqual(len(manifest("--mq-check")["runs"]), 34)
        with self.assertRaises(ValueError):
            manifest("--depths", "1", "--mq-check")
        with self.assertRaises(ValueError):
            manifest("--experiments", "2,3", "--mq-check")

    def test_agent_log(self):
        log = self.d / "qemu.log"
        for t in ("Initializing agent..", "Attach finished with 1 handler(s) not instantiated"):
            log.write_text(t)
            with self.assertRaises(RuntimeError):
                h.check_agent_log(log)
        log.write_text("Attach successfully")
        h.check_agent_log(log)

    def test_manifest_files(self):
        spec = self.spec("G0")
        d = self.d / "G0"
        make_run(d, spec)
        mark = s.get(d / "complete.json")
        del mark["checksums"]["fio.json"]
        s.put(d / "complete.json", mark)
        with self.assertRaises(ValueError):
            lab.check_completed(d, spec)

    def test_resume(self):
        plan = manifest()
        s.put(self.d / "plan.json", plan)
        s.put(self.d / "environment.json", dict(sha256={"bin": "1"}))
        lab.validate_resume(self.d, plan, dict(sha256={"bin": "1"}))
        with self.assertRaises(ValueError):
            lab.validate_resume(self.d, plan, dict(sha256={"bin": "2"}))
        with self.assertRaises(ValueError):
            lab.validate_resume(self.d, manifest("--seed", "15"), {})

    def test_rounds(self):
        self.assertIsNone(a.describe([2] * 4)["low95"])
        self.assertEqual(a.describe([2] * 5)["high95"], 2)
        for df, t in ((4, 2.7764), (5, 2.5706), (9, 2.2622), (14, 2.1448), (99, 1.9842)):
            self.assertAlmostEqual(a.t975(df), t, places=4)
        d = a.describe([1, 2, 3, 4, 5])
        self.assertAlmostEqual(d["high95"], 3 + 2.7764 * 2.5**0.5 / 5**0.5, places=3)
        info = dict(block="23", qd=1, lat_ns=0, backend="null", exit_scope="vm", p99_us=1)
        p = a.paired(
            [
                dict(info, group=g, iops=v, round=i)
                for g, v, i in [("G0", 100, 1), ("G0", 250, 2), ("G4", 80, 1), ("G4", 200, 2)]
            ]
        )
        self.assertEqual([r["iops_loss_pct"] for r in p], [20, 20])

    def batch(self, trial, attempts=3, **kw):
        """Drive run_trials with a stand-in for the VM."""
        plan = kw.pop("plan", None) or manifest("--experiments", "3")
        info = dict(governors={"g": "performance"}, cpu_policy=dict(mode="fixed"))
        with (
            mock.patch.object(h, "trial", trial),
            mock.patch.object(h, "cpustate", lambda *a: dict(self.governors)),
            mock.patch.object(h, "set_policy", lambda v, root: self.governors.update(self.reset(v))),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            return plan, lab.run_trials(plan, self.d, info, attempts, pause=0, **kw)

    def reset(self, wanted):
        return wanted

    def make(self, path, spec):
        (path / "spec.json").unlink()
        path.rmdir()
        return make_run(path, spec)

    def test_retry(self):
        self.governors = {"g": "performance"}
        calls = []

        def trial(path, spec, info):
            calls.append(spec["group"])
            if spec["group"] == "count8" or len(calls) == 1:
                raise RuntimeError("guest SSH")
            return self.make(path, spec)

        plan, failed = self.batch(trial)
        self.assertEqual([x.split("-")[-1] for x in failed], ["count8"])
        self.assertEqual(calls.count("count8"), 3)
        done = [r for r in plan["runs"] if lab.check_completed(self.d / "runs" / r["id"], r)]
        self.assertEqual(len(done), len(plan["runs"]) - 1)
        counts = a.failed_attempts(self.d)
        self.assertEqual(counts["count8"], 3)
        self.assertEqual(sum(counts.values()), len(calls) - len(done))
        # Resuming repeats the missing trial only.
        calls[:] = ["earlier"]
        s.put(self.d / "plan.json", plan)
        report = a.analyze(self.d, self.d / "report", partial=True, plots=False)
        audit = s.get(report / "audit.json")
        self.assertEqual(audit["failed_attempts"], counts)
        self.assertEqual(audit["missing"], failed)
        self.batch(trial)
        self.assertEqual(calls, ["earlier"] + ["count8"] * 3)

    def test_goes_on(self):
        """One broken group, a damaged file and a changed CPU policy do not end a batch."""
        self.governors = {"g": "performance"}
        plan = s.design(lab.options("full --experiments 3 --rounds 2 --seconds 4".split()))
        ran, changed = [], []

        def trial(path, spec, info):
            ran.append(spec["id"])
            if spec["group"].startswith("hist"):
                raise TimeoutError("guest reply timed out")
            if not changed:
                changed.append(1)
                self.governors["g"] = "powersave"  # during a run: that run does not count
            return self.make(path, spec)

        _, failed = self.batch(trial, plan=plan)
        bad = [r["id"] for r in plan["runs"] if r["group"].startswith("hist")]
        self.assertEqual(sorted(failed), sorted(bad))
        self.assertEqual(set(ran), {r["id"] for r in plan["runs"]})
        self.assertEqual(self.governors["g"], "performance")
        self.assertEqual(len(ran), len(plan["runs"]) + 2 * len(bad) + 1)
        victim = next(r for r in plan["runs"] if r["group"] == "count")
        (self.d / "runs" / victim["id"] / "fio.json").write_text("")
        ran.clear()
        _, failed = self.batch(trial, plan=plan)
        self.assertEqual(ran[0], victim["id"])
        self.assertLessEqual(set(ran[1:]), set(bad))
        self.assertEqual(sorted(failed), sorted(bad))
        # What did finish is reported even though this resume gave up on the broken group.
        args = lab.options(["full", "--attempts", "1"])
        s.put(self.d / "plan.json", plan)
        with (
            mock.patch.object(lab, "run_trials", lambda *x: failed),
            mock.patch.object(h, "pretest", lambda *x: None),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(SystemExit, "PARTIAL"),
        ):
            lab.run_locked(args, plan, self.d, dict(config={}))
        audit = s.get(next(self.d.glob("reports/*/audit.json")))
        self.assertEqual(sorted(audit["missing"]), sorted(bad))
        self.assertEqual(audit["complete"], len(plan["runs"]) - len(bad))

    def test_batch_stop(self):
        self.governors = {"g": "performance"}
        ran = []

        def broken(path, spec, info):
            ran.append(spec["id"])
            raise RuntimeError("no KVM")

        plan = s.design(lab.options("full --experiments 3 --rounds 2".split()))
        _, failed = self.batch(broken, plan=plan)
        self.assertEqual(failed, [r["id"] for r in plan["runs"]])
        self.assertEqual(len(ran), 3 * 3 + 17)
        # The next pass starts with the trials that had no chance yet.
        first = set(ran)
        ran.clear()
        self.batch(broken, plan=plan)
        self.assertFalse(first & set(ran))

        for exc in (s.BatchStop("image"), OSError(28, "full"), KeyboardInterrupt()):
            calls = []

            def stops(path, spec, info, calls=calls, exc=exc):
                calls.append(1)
                raise exc

            with self.assertRaises(type(exc)):
                self.batch(stops)
            self.assertEqual(len(calls), 1)
        # The interrupted trial is retried, but Ctrl+C is not a failure of its group.
        before = sum(a.failed_attempts(self.d).values())
        with self.assertRaises(KeyboardInterrupt):
            self.batch(stops)
        self.assertEqual(sum(a.failed_attempts(self.d).values()), before)

    def test_fixture_retry(self):
        calls = []

        def flaky(root, config):
            calls.append(root)
            if len(calls) < 3:
                raise RuntimeError("kernel fixture failed")

        with (
            mock.patch.object(h, "pretest", flaky),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            lab.pretest(self.d, {})
            self.assertEqual(len(calls), 3)
            calls[:] = []
            with self.assertRaises(RuntimeError):
                lab.pretest(self.d, {}, attempts=2)

    def test_shm(self):
        for name in ("oe_aa", "oe_aa_extra", "oe_bb", "bpftime_maps_shm"):
            (self.d / name).touch()
            (self.d / f"bpftime-shm-{name}.lock").touch()
        h.remove_shm("oe_aa", self.d, self.d)
        self.assertEqual(
            sorted(p.name for p in self.d.iterdir()),
            ["bpftime-shm-bpftime_maps_shm.lock", "bpftime-shm-oe_bb.lock", "bpftime_maps_shm", "oe_bb"],
        )

    @unittest.skipUnless(hasattr(h.signal, "SIGALRM"), "needs Linux")
    def test_deadline(self):
        with self.assertRaises(TimeoutError), h.deadline(1):
            h.time.sleep(20)
        with h.deadline(1):
            pass
        h.time.sleep(1.2)

    def test_pinning(self):
        self.assertEqual(h.cpu_list("0-3,8,10-11\n"), {0, 1, 2, 3, 8, 10, 11})
        # i7-14700K: 8 P-cores with two threads each, then 12 E-cores.
        sib = {c: {c // 2 * 2, c // 2 * 2 + 1} if c < 16 else {c} for c in range(28)}
        pcores = set(range(16))
        got = h.assign_cpus(range(28), sib, pcores)
        self.assertEqual(got["roles"], dict(iothread=2, vcpu0=4, vcpu1=6, loader=8, main=10))
        self.assertEqual(got["rest"], [0, 1, *range(12, 28)])
        self.assertEqual(
            list(h.assign_cpus(range(28), sib, pcores, "14,12,10,8,6")["roles"].values()),
            [14, 12, 10, 8, 6],
        )
        for bad in ("2,3,4,6,8", "2,4,6,8,16", "2,4,6,8", "2,4,6,8,40"):
            with self.assertRaises(ValueError):
                h.assign_cpus(range(28), sib, pcores, bad)
        with self.assertRaises(RuntimeError):
            h.assign_cpus(range(4), {c: {c} for c in range(4)})
        self.assertEqual(
            [h.thread_role(x) for x in ("CPU 0/KVM", "CPU 1/KVM", "IO io0", "qemu-system-x86")],
            ["vcpu0", "vcpu1", "iothread", "main"],
        )

    def test_pin_threads(self):
        roles = dict(iothread=2, vcpu0=4, vcpu1=6, loader=8, main=10)
        threads = {100: "main", 101: "iothread", 102: "vcpu0"}
        cpus = {200: {8}}
        with (
            mock.patch.object(h, "vm_threads", lambda pid: dict(threads)),
            mock.patch.object(os, "sched_setaffinity", cpus.__setitem__, create=True),
            mock.patch.object(os, "sched_getaffinity", cpus.__getitem__, create=True),
        ):
            loader = mock.Mock(pid=200)
            self.assertFalse(h.pin_vm(100, roles))  # vCPU 1 has not started
            threads[103] = "vcpu1"
            self.assertTrue(h.pin_vm(100, roles))
            self.assertEqual(cpus, {200: {8}, 100: {10}, 101: {2}, 102: {4}, 103: {6}})
            self.assertEqual(h.check_pins(100, loader, roles)["loader"], [8])
            self.assertNotIn("loader", h.check_pins(100, None, roles))
            # The main thread, each vCPU, the IOThread, the loader and any pool worker.
            for tid, away in ((100, 99), (101, 3), (103, 99), (200, 99), (104, 99)):
                threads[104] = "main"
                keep = cpus.setdefault(104, {2}) if tid == 104 else cpus[tid]
                cpus[104] = {2}
                h.check_pins(100, loader, roles)
                cpus[tid] = {away}
                with self.assertRaisesRegex(RuntimeError, "pinning lost"):
                    h.check_pins(100, loader, roles)
                cpus[tid] = keep
            # A worker that ends between listing and reading is not a failure. A vCPU is.
            del threads[104]
            for tid, role in ((105, "main"), (103, "vcpu1")):
                threads[tid] = role
                with mock.patch.object(os, "sched_getaffinity", self.gone(tid, cpus), create=True):
                    if role == "main":
                        h.check_pins(100, loader, roles)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "pinning lost"):
                            h.check_pins(100, loader, roles)
                threads.pop(105, None)

    def gone(self, tid, cpus):
        def read(t):
            if t == tid:
                raise ProcessLookupError(t)
            return cpus[t]

        return read

    def test_cpu_policy(self):
        gov = self.d / "cpufreq/policy0/scaling_governor"
        turbo = self.d / "intel_pstate/no_turbo"
        record = self.d / "cpu-policy.json"
        for p, v in ((gov, "powersave"), (turbo, "0")):
            p.parent.mkdir(parents=True)
            p.write_text(v)
        with self.assertRaises(SystemExit):
            with h.cpu_policy(record, root=self.d) as got:
                self.assertEqual((gov.read_text(), turbo.read_text()), ("performance", "1"))
                self.assertFalse(s.get(record)["restored"])
                raise SystemExit(143)
        self.assertEqual(got["mode"], "fixed")
        self.assertEqual((gov.read_text(), turbo.read_text()), ("powersave", "0"))
        self.assertTrue(s.get(record)["restored"])
        # A killed batch leaves its settings behind. The next run restores the host's own.
        s.put(record, dict(s.get(record), restored=False))
        gov.write_text("performance")
        turbo.write_text("1")
        with h.cpu_policy(record, root=self.d):
            pass
        self.assertEqual((gov.read_text(), turbo.read_text()), ("powersave", "0"))
        # Turbo off in the BIOS: the file already reads 1 and rejects writes.
        turbo.write_text("1")
        written = []
        real = type(gov).write_text
        with mock.patch.object(
            type(gov), "write_text", lambda p, v: (written.append(p.name), real(p, v))[1]
        ):
            h.set_policy(h.fixed_policy(h.cpustate(self.d)), self.d)
        self.assertEqual(written, ["scaling_governor"])
        gov.write_text("powersave")
        with h.cpu_policy(record, keep=True, root=self.d) as got:
            self.assertEqual((got["mode"], gov.read_text()), ("unchanged", "powersave"))

    def test_policy_not_restored(self):
        """One value that cannot be restored: the others are, and the failure is an error."""
        names = ("cpufreq/policy0/scaling_governor", "cpufreq/policy1/scaling_governor")
        turbo = self.d / "intel_pstate/no_turbo"
        host = {**dict.fromkeys(names, "powersave"), "intel_pstate/no_turbo": "0"}
        record = self.d / "cpu-policy.json"
        real = type(turbo).write_text

        def stuck(path, text, *args, **kw):
            if "policy0" in path.as_posix() and text == "powersave":
                if refuses:
                    raise OSError(16, "busy")
                return None  # accepted by the kernel, but without effect
            return real(path, text, *args, **kw)

        for refuses in (True, False):
            for body, wanted in ((None, RuntimeError), (SystemExit("PARTIAL"), SystemExit)):
                for k, v in host.items():
                    (self.d / k).parent.mkdir(parents=True, exist_ok=True)
                    (self.d / k).write_text(v)
                record.unlink(missing_ok=True)
                out = io.StringIO()
                with (
                    mock.patch.object(type(turbo), "write_text", stuck),
                    contextlib.redirect_stdout(out),
                    self.assertRaises(wanted),
                    h.cpu_policy(record, root=self.d),
                ):
                    if body:
                        raise body
                self.assertEqual(turbo.read_text(), "0")
                self.assertEqual((self.d / names[1]).read_text(), "powersave")
                self.assertFalse(s.get(record)["restored"])
                self.assertIn("echo powersave | sudo tee", out.getvalue())
                self.assertEqual(out.getvalue().count("sudo tee"), 1)
        # Once it can be written again, the next run puts the host's own value back.
        with h.cpu_policy(record, root=self.d):
            pass
        self.assertEqual((self.d / names[0]).read_text(), "powersave")

    def test_check_done(self):
        plan = manifest("--experiments", "3")
        self.assertRaises(OSError, check_done.missing, self.d)
        s.put(self.d / "plan.json", plan)
        for spec in plan["runs"]:
            make_run(self.d / "runs" / spec["id"], spec)
        self.assertEqual(check_done.missing(self.d), ["complete.json"])
        s.put(self.d / "complete.json", {})
        self.assertEqual(check_done.missing(self.d), [])
        ids = [r["id"] for r in plan["runs"]]
        with (self.d / "runs" / ids[0] / "fio.json").open("a") as f:
            f.write(" ")
        (self.d / "runs" / ids[1]).rename(self.d / "elsewhere")
        self.assertEqual(check_done.missing(self.d), ids[:2])
        a1 = self.d / "a"
        for cid in ("G0_x", "G4_x"):
            (a1 / "r1" / cid).mkdir(parents=True)
            s.put(a1 / "r1" / cid / "meta.json", dict(status="ok"))
            (a1 / "r1" / cid / "fio.json").touch()
            run_a1.seal(a1 / "r1" / cid)
        s.put(a1 / "plan.json", dict(plan=[["G0_x", "G4_x", "G1_x"]]))
        self.assertEqual(check_done.missing(a1), ["r1/G1_x", "r1/G4_x"])
        (a1 / "r1/G0_x/fio.json").write_text("{}")
        self.assertIn("r1/G0_x", check_done.missing(a1))

    def fake_a1(self, fail=()):
        """The parts of observe/scripts/run_matrix.py that run_a1 relies on."""
        log = []
        left = list(fail)

        def main():
            configs = [
                dict(lat_ns=lat, iodepth=qd, id=f"{g}_{lat}_{qd}")
                for lat in (0, 10000)
                for qd in (1, 32)
                for g in ("G0", "G1", "G2")
            ]
            rm.random.Random(2).shuffle(configs)
            log.append([c["id"] for c in configs])
            s.put(self.d / "plan.json", dict(plan=[log[-1]]))
            for c in configs:
                d = self.d / "r1" / c["id"]
                if (d / "meta.json").exists() and s.get(d / "meta.json")["status"] == "ok":
                    continue
                d.mkdir(parents=True, exist_ok=True)
                rm.run_one(c, d)

        def run_one(c, d):
            meta = dict(status="ok")
            d.mkdir(parents=True, exist_ok=True)
            try:
                if c["id"].startswith("G2"):
                    rm.start_tracer(["a1_trace"], "tracer.log")
                rm.sh(["common/run_vm.sh"])
                rm.fio("fio.json", 30, c["iodepth"])
                if c["id"] in left:
                    left.remove(c["id"])
                    raise RuntimeError("guest SSH")
            except Exception as exc:
                meta = dict(status="failed", error=repr(exc))
            (d / "fio.json").touch()
            if c["id"].startswith("G2"):
                (d / "hist.csv").touch()
            s.put(d / "meta.json", meta)
            return meta

        def start_tracer(cmd, path):
            log.append(cmd)
            return mock.Mock(pid=200), None

        rm = mock.Mock(VM_DIR=str(self.d), main=main, run_one=run_one, start_tracer=start_tracer)
        (self.d / "qemu.pid").write_text("100\n")
        return rm, log

    @contextlib.contextmanager
    def a1_host(self, roles, checked):
        with (
            mock.patch.object(h, "pin_vm", lambda pid, r: pid == 100 and r is roles),
            mock.patch.object(h, "check_pins", lambda pid, p, r: checked.append(p and p.pid)),
            mock.patch.object(h, "cpustate", lambda *a: dict(self.governors)),
            mock.patch.object(h, "set_policy", lambda v, root: self.governors.update(v)),
            mock.patch.object(run_a1, "reap", lambda rm, live: checked.append("reap")),
            mock.patch.object(run_a1.sys, "argv", []),
            mock.patch.dict(os.environ, BPFTIME_VM_NAME="ubpf"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            yield dict(governors={"g": "performance"}, cpu_policy=dict(mode="fixed"))

    def test_a1_runner(self):
        roles = dict(iothread=2, vcpu0=4, vcpu1=6, loader=8, main=10)
        rm, log = self.fake_a1(["G1_0_32", "G1_0_32", "G2_10000_1"])
        checked = []
        self.governors = {"g": "performance"}
        with self.a1_host(roles, checked) as info:
            state = run_a1.adapt(rm, roles, info, pause=0)
            self.assertEqual(run_a1.run_passes(rm, state, "matrix.yaml", self.d), [])
            plans = [x for x in log if "taskset" not in x]
            self.assertEqual(len(plans), 3)
            self.assertEqual(plans[0], plans[2])
            cells = [x.split("_", 1)[1] for x in plans[0]]
            self.assertEqual(len([1 for x, y in zip(cells, cells[1:]) if x != y]), 3)
            self.assertIn(["taskset", "-c", "8", "a1_trace"], log)
            # Twice per run. The loader is checked in its own runs only.
            self.assertEqual(len(checked), 2 * (12 + 3))
            self.assertEqual(checked.count(200), 2 * (4 + 1))
            history = s.get(self.d / "failed-attempts.json")
            self.assertEqual([len(x) for x in history], [2, 1])
            # Each failed attempt is kept apart from the repeat.
            kept = sorted(p.name.rsplit("-", 1)[0] for p in (self.d / "attempts").iterdir())
            self.assertEqual(kept, ["r1-G1_0_32", "r1-G1_0_32", "r1-G2_10000_1"])
            # A power loss and a changed CPU policy cost one run each, not the batch.
            (self.d / "r1/G0_0_1/meta.json").write_text("")
            self.governors["g"] = "powersave"
            self.assertEqual(run_a1.run_passes(rm, state, "matrix.yaml", self.d), [])
            self.assertEqual(self.governors["g"], "performance")
            # A finished run that was edited or lost a file is set aside and repeated.
            (self.d / "r1/G0_0_1/fio.json").write_text("edited")
            (self.d / "r1/G2_0_1/hist.csv").unlink()
            self.assertEqual(len(run_a1.failures(self.d)), 2)
            before = len(list((self.d / "attempts").iterdir()))
            self.assertEqual(run_a1.run_passes(rm, state, "matrix.yaml", self.d), [])
            self.assertEqual(len(list((self.d / "attempts").iterdir())), before + 2)

    def test_a1_guard(self):
        now = dict(host=dict(kernel="6.11"), pinning=None, sha256={"qemu": "1"})
        rm = mock.Mock()
        order = []
        rm.precheck = lambda confs: order.append("precheck")
        run_a1.guard(rm, self.d, lambda: order.append("describe") or dict(now))
        rm.precheck([])
        rm.precheck([])
        self.assertEqual(order[:2], ["precheck", "describe"])
        now["sha256"] = {"qemu": "2"}
        with self.assertRaisesRegex(SystemExit, "environment changed.*sha256"):
            rm.precheck([])
        (self.d / "environment.json").unlink()
        (self.d / "r1/G0").mkdir(parents=True)
        s.put(self.d / "r1/G0/meta.json", dict(status="ok"))
        with self.assertRaisesRegex(SystemExit, "not made by this program"):
            rm.precheck([])

    def test_a1_stale_pidfile(self):
        rm = mock.Mock(VM_DIR=str(self.d), QEMU=str(self.d / "qemu"))
        run_a1.drop_stale_pidfile(rm)
        for text in ("4000000\n", "", "x"):
            (self.d / "qemu.pid").write_text(text)
            run_a1.drop_stale_pidfile(rm)
            self.assertFalse((self.d / "qemu.pid").exists())
        (self.d / "qemu.pid").write_text("7")
        with mock.patch.object(Path, "samefile", lambda p, q: True):
            run_a1.drop_stale_pidfile(rm)
        self.assertTrue((self.d / "qemu.pid").exists())

    def test_a1_goes_on(self):
        rm, log = self.fake_a1()
        checked, ran = [], []
        self.governors = {"g": "performance"}
        inner = rm.run_one

        def hangs(c, d):
            ran.append(c["id"])
            if c["id"].startswith("G2"):
                raise TimeoutError("stop_vm.sh")  # leaves the runner's own error handling
            return inner(c, d)

        rm.run_one = hangs
        with self.a1_host(None, checked) as info:
            state = run_a1.adapt(rm, None, info, pause=0)
            bad = run_a1.run_passes(rm, state, "matrix.yaml", self.d)
            self.assertEqual(len(bad), 4)
            self.assertEqual(len(set(ran)), 12)
            self.assertEqual(checked, ["reap"] * 12)
            # When every run fails, give up on this block so that the others can start.
            rm2, _ = self.fake_a1()
            rm2.run_one = mock.Mock(side_effect=RuntimeError("no KVM"))
            for p in self.d.glob("r1/*/meta.json"):
                p.unlink()
            state = run_a1.adapt(rm2, None, info, pause=0, give_up=5)
            with self.assertRaisesRegex(SystemExit, "5 runs in a row"):
                run_a1.run_passes(rm2, state, "matrix.yaml", self.d)

    def test_a1_bounded(self):
        with mock.patch.object(run_a1.subprocess, "run") as run:
            proxy = run_a1.BoundedSubprocess()
            proxy.run(["/x/common/stop_vm.sh"])
            proxy.run(["make"])
            self.assertEqual([c.kwargs for c in run.call_args_list], [dict(timeout=120), {}])
        self.assertIs(proxy.DEVNULL, run_a1.subprocess.DEVNULL)

    @unittest.skipUnless(run_a1.RUNNER.is_file(), "needs vmm-ext/observe")
    def test_a1_no_stale_histogram(self):
        """The real runner accepts the previous attempt's hist.csv. A fresh directory does not."""
        try:
            rm = run_a1.load_runner()
        except SystemExit as exc:
            self.skipTest(str(exc))
        starts = []
        run = self.d / "r1" / "G4_p6_lat0_qd32"

        def fio(path, *args):
            if len(starts) == 1 and path.endswith("fio.json"):
                raise RuntimeError("guest SSH")
            Path(path).write_text("{}")

        def stop(*args):
            if len(starts) != 2:
                (run / "hist.csv").write_text(f"attempt {len(starts)}")

        rm.VM_DIR = str(self.d)
        (self.d / "qemu.pid").write_text("100")
        rm.guest_irqs = rm.kvm_exits = lambda: None
        names, removed = [], []

        def start(cmd, log):
            starts.append(1)
            self.assertNotIn("BPFTIME_VM_NAME", os.environ)
            names.append(os.environ["BPFTIME_GLOBAL_SHM_NAME"])
            return mock.Mock(poll=lambda: None), None

        def boot(cmd, env=None, **kw):
            self.assertEqual(env["BPFTIME_GLOBAL_SHM_NAME"], names[-1])

        rm.start_tracer, rm.sh, rm.fio, rm.stop_tracer = start, boot, fio, stop
        rm.os = mock.Mock(wraps=os, path=os.path, environ=os.environ)
        rm.shutil = mock.Mock(which=lambda x: None)
        self.governors = {"g": "performance"}
        cfg = dict(warmup=1, runtime=1, num_queues=1)
        conf = dict(id=run.name, group="G4", probes=6, lat_ns=0, iodepth=32, sample_n=1)
        with (
            self.a1_host(None, []) as info,
            mock.patch.object(run_a1.subprocess, "run"),
            mock.patch.object(h, "remove_shm", removed.append),
        ):
            state = run_a1.adapt(rm, None, info, pause=0)
            state.retry = True
            got = [rm.run_one(conf, str(run), cfg, 1) for _ in range(3)]
        self.assertEqual([m["status"] for m in got], ["failed", "failed", "ok"])
        self.assertIn("no hist.csv", got[1]["error"])
        self.assertEqual((run / "hist.csv").read_text(), "attempt 3")
        self.assertEqual(len(set(names)), 3)
        self.assertEqual(removed, names)
        rm.os.remove.assert_not_called()  # nothing of other bpftime users is deleted
        self.assertEqual(len(list((self.d / "attempts").iterdir())), 2)

    @unittest.skipUnless(run_a1.RUNNER.is_file(), "needs vmm-ext/observe")
    def test_a1_interface(self):
        """The real runner still has every function that run_a1 wraps."""
        try:
            rm = run_a1.load_runner()
        except SystemExit as exc:
            self.skipTest(str(exc))
        run_a1.adapt(rm, None, {})
        cfg = dict(
            groups=["G0", "G1", "G2", "G3", "G4", "G5"],
            probes=[1, 2, 4, 6],
            sample_n=[4, 16, 64],
            lat_ns=[0, 10000, 100000],
            iodepth=[1, 32],
        )
        configs = rm.expand(cfg)
        names = {c["id"] for c in configs}
        rm.random.Random(3).shuffle(configs)
        self.assertEqual({c["id"] for c in configs}, names)
        cells = [(c["lat_ns"], c["iodepth"]) for c in configs]
        self.assertEqual(len(configs), 120)
        self.assertEqual(len([1 for x, y in zip(cells, cells[1:]) if x != y]), 5)
        self.assertIn("G1_p6_lat0_qd32", names)

    def test_legacy(self):
        source = self.d / "runs.csv"
        source.write_text(
            "round,id,group,probes,sample_n,lat_ns,iodepth,status,checks,iops,clat_p99_us,irq_per_req,exit_per_req\n"
            "1,G0_lat0_qd32,G0,0,1,0,32,ok,ok,100,10,.1,.2\n"
            "1,G3_p6_lat0_qd32,G3,6,1,0,32,ok,ok,80,12,.2,.3\n"
            "2,G0_lat0_qd32,G0,0,1,0,32,ok,ok,100,10,.1,.2\n"
            "2,G3_p6_lat0_qd32,G3,6,1,0,32,ok,bad=1,10,22,,\n"
        )
        report = self.d / "legacy"
        info = audit_a1.audit(source, report)
        self.assertEqual((info["expected"], info["missing"], info["retained"]), (600, 596, 3))
        with (report / "a1_cells.csv").open(encoding="utf-8") as f:
            row = next(
                r
                for r in csv.DictReader(f)
                if r["tag"] == "G3_p6" and r["qd"] == "32" and r["lat_ns"] == "0"
            )
        self.assertEqual(int(row["paired_n"]), 1)
        self.assertEqual(float(row["status_only_iops_penalty_pct"]), 55)
        self.assertEqual(float(row["filtered_iops_penalty_pct"]), 20)
        self.assertEqual(float(row["paired_p99_increase_pct_mean"]), 20)
        info = audit_a1.audit(source, self.d / "noraw", raw=self.d / "absent")
        self.assertEqual(info["retained"], 0)
        source.write_text(source.read_text() + source.read_text().splitlines()[1] + "\n")
        with self.assertRaises(ValueError):
            audit_a1.audit(source, self.d / "bad")

    def test_legacy_stale(self):
        row = "FINAL {} {:>10} 5 4 8\n"
        counts = dict(k2p=3, p2s=3, s2d=3, d2p=3, p2n=0)
        (self.d / "tracer.log").write_text(
            "FINAL stg count mean_ns p50_lo_ns p99_lo_ns\n"
            + "".join(row.format(k, v) for k, v in counts.items())
        )
        lines = [f"{k},8,8,1\n{k},9,10,2\n" for k, v in counts.items() if v]
        (self.d / "hist.csv").write_text("stage,bucket,lo_ns,count\n" + "".join(lines))
        self.assertFalse(audit_a1.stale_histogram(self.d))
        (self.d / "hist.csv").write_text("stage,bucket,lo_ns,count\n" + "".join(lines[1:]))
        self.assertTrue(audit_a1.stale_histogram(self.d))

    def test_legacy_histograms(self):
        source = self.d / "runs.csv"
        hist = self.d / "stages.csv"
        hist.write_text(
            "id,stage,p99_ns,count\nG4_p6_lat0_qd32,s2d,1000,6400\nG5_s64_lat0_qd32,s2d,850,100\n"
        )
        group = []
        for spec in audit_a1.expected_ids(1).values():
            if spec["tag"] in ("G4_p6", "G5_s64") and spec["qd"] == 32 and spec["lat_ns"] == 0:
                d = self.d / "r1" / spec["id"]
                d.mkdir(parents=True)
                i = 8 if spec["tag"] == "G4_p6" else 12
                (d / "hist.csv").write_text(f"stage,bucket,lo_ns,count\ns2d,{i},{s.b_lo(i, s.A1_SUB)},100\n")
                group.append(dict(spec, retained=True))
        pooled, pairs = audit_a1.old_stages(source, self.d, group)
        self.assertEqual(len(pooled), 1)
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pooled[0]["signed_pct"], -15)
        self.assertEqual(pooled[0]["absolute_pct"], 15)
        self.assertAlmostEqual(pairs[0]["signed_pct"], 100)
        self.assertEqual(pairs[0]["round"], 1)

    def test_window_rejection(self):
        spec = self.spec("G4")
        d = self.d / "hist"
        r = make_run(d, spec)
        r["trace"]["whole_counts"]["drop"] = 1
        for row in a.stage_rows(r):
            self.assertIsNone(row["whole_vs_timed_pct"])
            self.assertFalse(row["whole_valid"])
            self.assertGreater(row["timed_p99_ns"], 0)
        bad = s.get(d / "measurement.json")
        bad["after"]["disk"][2] += 8
        with self.assertRaises(ValueError):
            h.metrics(spec, d, bad, s.get(d / "host.json"))

    def test_partial(self):
        p = manifest("--experiments", "2")
        s.put(self.d / "plan.json", p)
        g0 = next(r for r in p["runs"] if r["group"] == "G0")
        make_run(self.d / "runs" / g0["id"], g0)
        with self.assertRaises(ValueError):
            a.analyze(self.d, self.d / "full", plots=False)
        out = a.analyze(self.d, self.d / "partial", True, False)
        self.assertEqual(s.get(out / "audit.json")["label"], "PARTIAL")
        self.assertEqual(len(s.get(out / "audit.json")["missing"]), 13)

    def test_integration(self):
        report = synthetic(self.d)
        paper = (report / "paper-results.md").read_text(encoding="utf-8")
        for needle in (
            "SYNTHETIC TEST",
            "For validation only",
            "empty vs agent",
            "hist32 vs G4",
            "Paired excess ns",
            "Exact p99 ns",
            "p99 cost difference",
            "Absolute measurements",
        ):
            self.assertIn(needle, paper)

        def rows(name):
            with (report / name).open(encoding="utf-8") as f:
                return list(csv.DictReader(f))

        self.assertEqual(len(rows("e1_phases.csv")), 2 * 6 * (4 + 16 + 64))
        self.assertEqual(len(rows("e1_decomposition.csv")), 36)
        self.assertEqual(len(rows("e1_phase_spread.csv")), 36)
        samples = rows("sampling_cost.csv")
        self.assertEqual(len(samples), 6)
        for r in samples:
            self.assertEqual(float(r["recovery_pp"]), 0)
            self.assertEqual(float(r["selected_fraction"]), 1 / 64)
        self.assertEqual(len(rows("e3_depth_interactions.csv")), 4)
        self.assertEqual(len(rows("e5_backend_interactions.csv")), 8)
        for r in rows("e1_decomposition.csv"):
            self.assertEqual(float(r["between_runs_ns"]), 0)
            self.assertAlmostEqual(float(r["selection_ns"]), float(r["online_minus_G4_ns"]))
        self.assertEqual(len(rows("e4_precision.csv")), 12)
        self.assertEqual(s.get(report / "audit.json")["label"], "SYNTHETIC TEST")


if __name__ == "__main__":
    unittest.main(verbosity=2)
