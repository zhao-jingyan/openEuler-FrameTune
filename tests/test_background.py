"""验证后台任务的完成归属、校验值和 Linux 生命周期。"""

import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from runner.background.workload import (
    INTERVAL_NS, MASK, Samples, busy_intervals, competition_mode, iterate, worker,
)
from tools.validate_run import SCHEMA_PATH, _check_schema, _read_csv, _read_json

ROOT = Path(__file__).resolve().parents[1]


class SampleAccounting(unittest.TestCase):
    def test_half_open_intervals_and_wrapping_checksum(self):
        rows = []
        start = 50
        middle = start + INTERVAL_NS
        end = middle + INTERVAL_NS + 5
        samples = Samples(start, end, rows.append)
        samples.complete(start - 1, 8)
        samples.complete(start, MASK)
        samples.complete(middle - 1, 2)
        samples.complete(middle, 3)
        samples.complete(end, 8)
        samples.close(end)
        self.assertEqual(rows, [(start, middle, 2, "0000000000000001"),
                                (middle, middle + INTERVAL_NS, 1, "0000000000000003"),
                                (middle + INTERVAL_NS, end, 0, "0000000000000000")])
        self.assertEqual((samples.total_count, samples.total_checksum), (3, 4))

    def test_close_early_does_not_fill_unobserved_window(self):
        rows = []
        samples = Samples(10, 10 + INTERVAL_NS, rows.append)
        samples.complete(15, 1)
        samples.close(15)
        self.assertEqual(rows, [(10, 16, 1, "0000000000000001")])
        samples = Samples(20, 20 + INTERVAL_NS, rows.append)
        samples.close(19)
        self.assertEqual(len(rows), 1)

    def test_algorithm_known_answers(self):
        self.assertEqual(iterate(1, 1), 0x6C576FAC43FD007C)
        self.assertEqual(iterate(1, 3), 0xA5FAE1992097AA0E)


class BurstSchedule(unittest.TestCase):
    def test_periodic_intervals_and_worker_phase(self):
        self.assertEqual(list(busy_intervals(0, 100, 0, 10, 20, 0)),
                         [(0, 10), (30, 40), (60, 70), (90, 100)])
        self.assertEqual(list(busy_intervals(0, 100, 0, 10, 20, 20)),
                         [(20, 30), (50, 60), (80, 90)])
        self.assertEqual(list(busy_intervals(35, 65, 0, 10, 20, 0)),
                         [(35, 40), (60, 65)])

    def test_competition_mode_defaults_and_validation(self):
        self.assertEqual(competition_mode(None), ("continuous", 20_000_000, 80_000_000, 0))
        self.assertEqual(competition_mode({
            "mode": "periodic", "burst_work_ns": 10,
            "burst_idle_ns": 20, "phase_stride_ns": 5,
        }), ("periodic", 10, 20, 5))
        with self.assertRaises(ValueError):
            competition_mode({"mode": "unknown"})


class WorkerSchedulingFacts(unittest.TestCase):
    def test_ready_and_done_report_observed_groups_and_handle_unavailable_autogroup(self):
        cases = (("/autogroup-18 nice 5\n", "/autogroup-18 nice 5"),
                 (FileNotFoundError(), None), (PermissionError(), None), ("\n", None))
        for autogroup_read, expected in cases:
            with self.subTest(autogroup_read=autogroup_read):
                contents = {
                    Path("/proc/self/cgroup"): iter(("2:cpu,cpuacct:/before\n0::/before\n", "0::/after\n")),
                    Path("/proc/self/autogroup"): iter(("/autogroup-17 nice 0\n", autogroup_read)),
                }

                def read_proc(path, *, encoding):
                    self.assertEqual(encoding, "utf-8")
                    value = next(contents[path])
                    if isinstance(value, OSError):
                        raise value
                    return value

                channel = Mock()
                channel.recv.return_value = ("stop", None)
                with patch.object(Path, "read_text", read_proc), patch.object(signal, "signal"), \
                        patch.object(os, "sched_setaffinity", create=True), \
                        patch.object(os, "sched_getaffinity", return_value={0}, create=True):
                    worker(channel, worker_id=0, cpus=[0], iterations=1)
                (ready, done) = [call.args[0] for call in channel.send.call_args_list]
                self.assertEqual((ready[0], done[0]), ("ready", "done"))
                self.assertEqual((ready[1]["cgroup"], ready[1]["autogroup"]),
                                 ("2:cpu,cpuacct:/before\n0::/before", "/autogroup-17 nice 0"))
                self.assertEqual((done[1]["cgroup"], done[1]["autogroup"]), ("0::/after", expected))


@unittest.skipUnless(sys.platform == "linux", "需要 Linux CPU 亲和性和进程行为")
class BackgroundProcess(unittest.TestCase):
    def setUp(self):
        self.schema = _read_json(SCHEMA_PATH)
        self.cpus = [min(os.sched_getaffinity(0))]

    def atomic_config(self):
        temporary = self.run_dir / "config.tmp"
        temporary.write_text(json.dumps(self.config), encoding="utf-8")
        temporary.replace(self.run_dir / "config.json")

    def launch(self, workers=2, iterations=4096, warmup=140_000_000,
               duration=275_000_000, competition=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run_dir = Path(temp.name)
        self.config = _read_json(ROOT / "fixtures/s0/valid-run/config.json")
        competition_config = dict(
            workers=workers,
            task_iterations=iterations,
            mode="continuous",
            burst_work_ns=20_000_000,
            burst_idle_ns=80_000_000,
            phase_stride_ns=0,
        )
        competition_config.update(competition or {})
        self.config.update(execution={"cpus": self.cpus},
                           measurement=dict(start_at_ns=None, warmup_ns=warmup,
                                            duration_ns=duration),
                           competition=competition_config)
        self.atomic_config()
        self.process = subprocess.Popen([ROOT / "bin/frametune-background", "--run-dir", self.run_dir],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        text=True, encoding="utf-8", start_new_session=True)
        self.addCleanup(self.cleanup_process, self.process)

    def cleanup_process(self, process):
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.communicate(timeout=4)

    def check_lifecycle(self, message, event):
        errors = []
        _check_schema(message, "lifecycle", self.schema, "background", errors)
        self.assertEqual(errors, [])
        self.assertEqual((message["module"], message["event"], message["run_id"], message["threads"]),
                         ("background", event, self.config["run_id"], []))
        self.assertEqual(message["pid"], self.process.pid)
        return message["details"]

    def ready(self):
        self.assertTrue(select.select([self.process.stdout], [], [], 12)[0], "没有收到 ready")
        ready = self.check_lifecycle(json.loads(self.process.stdout.readline()), "ready")
        self.assertEqual(ready["algorithm"], "lcg64-v1")
        self.assertEqual(ready["cpus"], self.cpus)
        self.assertEqual(ready["worker_count"], self.config["competition"]["workers"])
        self.assertEqual(ready["task_iterations"], self.config["competition"]["task_iterations"])
        self.assertEqual(ready["interval_ns"], INTERVAL_NS)
        for worker in ready["workers"]:
            self.assertEqual(worker["cpus"], self.cpus)
            self.assertEqual(os.sched_getaffinity(worker["pid"]), set(self.cpus))
            proc = Path(f"/proc/{worker['pid']}")
            self.assertEqual(worker["cgroup"], (proc / "cgroup").read_text(encoding="utf-8").strip())
            try:
                autogroup = (proc / "autogroup").read_text(encoding="utf-8").strip() or None
            except OSError:
                autogroup = None
            self.assertEqual(worker["autogroup"], autogroup)
        return ready

    def send(self, command, start=None):
        self.process.stdin.write(json.dumps(dict(schema_version="1.0.0", run_id=self.config["run_id"],
                                                 command=command, start_at_ns=start)) + "\n")
        self.process.stdin.flush()

    def start(self, lead=250_000_000):
        start = time.monotonic_ns() + lead
        self.config["measurement"]["start_at_ns"] = start
        self.atomic_config()
        self.send("start", start)
        return start

    def finish(self, event="done", status=0):
        # 等进程自行结束后再调用 communicate，避免提前关闭 stdin 干扰自然结束测试。
        returncode = self.process.wait(timeout=12)
        stdout, stderr = self.process.communicate(timeout=4)
        self.assertEqual(returncode, status, (stdout, stderr))
        if status == 0:
            self.assertEqual(stderr, "")
        (line,) = stdout.splitlines()
        result = self.check_lifecycle(json.loads(line), event)
        if status == 0:
            self.assertEqual(result["lost_events"], 0)
            for worker in result["workers"]:
                with self.assertRaises(ProcessLookupError):
                    os.kill(worker["pid"], 0)
        return result

    def rows(self):
        errors = []
        rows = _read_csv(self.run_dir / "background.csv", self.schema["x-csv-files"]["background.csv"],
                         self.schema, errors)
        self.assertEqual(errors, [])
        self.assertEqual([row["seq"] for row in rows], list(range(1, len(rows) + 1)))
        return rows

    def test_common_window_tiles_with_exact_per_worker_counts(self):
        self.launch()
        ready = self.ready()
        self.assertFalse(select.select([self.process.stdout], [], [], 0.05)[0])
        start = self.start()
        sample = start + self.config["measurement"]["warmup_ns"]
        end = sample + self.config["measurement"]["duration_ns"]
        done = self.finish()
        self.assertEqual((done["reason"], done["start_at_ns"], done["sample_start_ns"], done["sample_end_ns"]),
                         ("window_ended", start, sample, end))
        rows = self.rows()
        self.assertEqual(len(rows), 6)
        for worker in done["workers"]:
            wid = worker["worker_id"]
            pid = worker["pid"]
            ready_worker = next(entry for entry in ready["workers"] if entry["worker_id"] == wid)
            self.assertEqual({key: worker[key] for key in ready_worker}, ready_worker)
            self.assertGreaterEqual(worker["actual_start_ns"], start)
            self.assertGreaterEqual(worker["actual_sample_start_ns"], sample)
            self.assertGreaterEqual(worker["actual_sample_end_ns"], end)
            selected = [r for r in rows if r["worker_id"] == wid]
            bounds = [sample, sample + INTERVAL_NS, sample + INTERVAL_NS * 2, end]
            self.assertEqual([(r["interval_start_ns"], r["timestamp_ns"]) for r in selected],
                             list(zip(bounds, bounds[1:])))
            count = 0
            checksum = 0
            value = wid + 1
            for row in selected:
                self.assertEqual((row["pid"], row["task_iterations"]), (pid, 4096))
                interval_sum = 0
                for _ in range(row["completed_tasks"]):
                    value = iterate(value, 4096)
                    interval_sum = (interval_sum + value) & MASK
                self.assertEqual(row["checksum"], f"{interval_sum:016x}")
                count += row["completed_tasks"]
                checksum = (checksum + interval_sum) & MASK
            self.assertGreater(count, 0)
            self.assertEqual((worker["completed_tasks"], worker["checksum"]), (count, f"{checksum:016x}"))

    def test_unfinished_task_keeps_zero_count_but_full_coverage(self):
        self.launch(workers=1, iterations=(1 << 63) - 1, warmup=0, duration=135_000_000)
        self.ready()
        start = self.start()
        result = self.finish()
        self.assertEqual(result["reason"], "window_ended")
        self.assertEqual([(r["interval_start_ns"], r["timestamp_ns"], r["completed_tasks"], r["checksum"])
                          for r in self.rows()], [(start, start + INTERVAL_NS, 0, "0" * 16),
                                                 (start + INTERVAL_NS, start + 135_000_000, 0, "0" * 16)])

    def test_zero_workers_keeps_header_and_finishes_at_window_end(self):
        self.launch(workers=0, warmup=0, duration=20_000_000)
        self.assertEqual(self.ready()["workers"], [])
        start = self.start()
        result = self.finish()
        self.assertEqual((result["reason"], result["sample_end_ns"], result["workers"]),
                         ("window_ended", start + 20_000_000, []))
        self.assertGreaterEqual(time.monotonic_ns(), result["sample_end_ns"])
        self.assertEqual(self.rows(), [])

    def test_periodic_burst_covers_window_and_reports_tasks(self):
        self.launch(workers=1, warmup=0, duration=350_000_000, competition={
            "mode": "periodic",
            "burst_work_ns": 20_000_000,
            "burst_idle_ns": 80_000_000,
            "phase_stride_ns": 0,
        })
        ready = self.ready()
        self.assertEqual((ready["mode"], ready["burst_work_ns"], ready["burst_idle_ns"]),
                         ("periodic", 20_000_000, 80_000_000))
        start = self.start()
        result = self.finish()
        rows = self.rows()
        self.assertEqual((rows[0]["interval_start_ns"], rows[-1]["timestamp_ns"]),
                         (start, start + 350_000_000))
        self.assertGreater(sum(row["completed_tasks"] for row in rows), 0)
        self.assertGreaterEqual(result["workers"][0]["actual_sample_end_ns"],
                                start + 350_000_000)

    def test_stop_cancels_scheduled_start(self):
        self.launch(workers=1)
        self.ready()
        self.start(5_000_000_000)
        self.send("stop")
        result = self.finish()
        self.assertEqual(result["reason"], "stop")
        self.assertIsNone(result["workers"][0]["actual_start_ns"])
        self.assertEqual(self.rows(), [])

    def test_eof_before_start(self):
        self.launch(workers=1)
        self.ready()
        self.process.stdin.close()
        self.process.stdin = None
        self.assertEqual(self.finish()["reason"], "stdin_eof")
        self.assertEqual(self.rows(), [])

    def test_sigterm_flushes_only_observed_intervals(self):
        self.launch(workers=1, iterations=(1 << 63) - 1, warmup=0, duration=30_000_000_000)
        self.ready()
        start = self.start()
        time.sleep(max(0, (start + INTERVAL_NS + 50_000_000 - time.monotonic_ns()) / 1e9))
        os.killpg(self.process.pid, signal.SIGTERM)
        result = self.finish()
        self.assertEqual(result["reason"], "SIGTERM")
        rows = self.rows()
        self.assertGreaterEqual(len(rows), 2)
        self.assertEqual(rows[0]["interval_start_ns"], start)
        self.assertEqual(rows[-1]["timestamp_ns"], result["workers"][0]["actual_sample_end_ns"])
        self.assertLess(rows[-1]["timestamp_ns"], result["sample_end_ns"])
        self.assertTrue(all(row["completed_tasks"] == 0 for row in rows))

    def test_unexpected_worker_exit_fails_and_reaps_other_workers(self):
        self.launch(warmup=0, duration=30_000_000_000)
        ready = self.ready()
        start = self.start()
        time.sleep(max(0, (start + INTERVAL_NS + 50_000_000 - time.monotonic_ns()) / 1e9))
        os.kill(ready["workers"][0]["pid"], signal.SIGKILL)
        self.assertIn("未报告结果", self.finish(event="error", status=1)["message"])
        for worker in ready["workers"]:
            with self.assertRaises(ProcessLookupError):
                os.kill(worker["pid"], 0)
        rows = self.rows()
        self.assertEqual({r["worker_id"] for r in rows}, {0, 1})
        self.assertTrue(all(r["timestamp_ns"] < start + 30_000_000_000 for r in rows))

    def test_bad_start_returns_error_without_exporting_work(self):
        for case in ("past", "mismatch", "mutated", "duplicate_key", "overflow"):
            with self.subTest(case=case):
                self.launch(workers=0, duration=(1 << 63) - 1 if case == "overflow" else 1)
                self.ready()
                start = time.monotonic_ns() + 2_000_000_000
                if case == "duplicate_key":
                    self.process.stdin.write('{"command":"start","command":"stop"}\n')
                    self.process.stdin.flush()
                else:
                    self.config["measurement"]["start_at_ns"] = start
                    if case == "mutated":
                        self.config["competition"]["task_iterations"] += 1
                    self.atomic_config()
                    self.send("start", 0 if case == "past" else start + (case == "mismatch"))
                error = self.finish(event="error", status=1)["message"]
                fragment = {"past": "错过", "mismatch": "不一致", "mutated": "不一致",
                            "duplicate_key": "重复", "overflow": "64 位"}[case]
                self.assertIn(fragment, error)
                self.assertEqual(self.rows(), [])

    def test_rejects_outside_affinity(self):
        self.cpus = [max(os.sched_getaffinity(0)) + 1]
        self.launch(workers=1)
        self.assertIn("亲和性", self.finish(event="error", status=1)["message"])


if __name__ == "__main__":
    unittest.main()
