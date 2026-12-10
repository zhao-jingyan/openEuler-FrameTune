"""合成 tracefs 夹具；不挂载 tracefs，也不访问目标 VM。"""

import csv
import json
import os
import select
import shutil
import stat
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from collector.main import interrupt_wakeup, now_ns, work
from collector.markers import MARKER_NAME, sweep
from collector.normalize import export
from collector.tracefs import COUNTERS, CSV_NAME, EVENTS, NS_NAME, RAW_NAME, TraceInstance
from tools.validate_run import SCHEMA_PATH, _check_schema

ROOT = SCHEMA_PATH.parent.parent
SCHEMA = json.loads(SCHEMA_PATH.read_text())
COLUMNS = SCHEMA["x-csv-files"][CSV_NAME]["columns"]
BASE = {"schema_version": "1.0.0", "run_id": "synthetic-c0"}
IDS = {event: 101 + i for i, event in enumerate(EVENTS)}


def stats(entries=0, **counts):
    return dict.fromkeys(COUNTERS, 0) | {"entries": entries} | counts


EVENT_ROWS = (
    (10, 0, 1_000_000_001, "sched_wakeup", "comm=gui thread pid=41 prio=120 target_cpu=001"),
    (11, 1, 1_000_000_002, "sched_switch", "prev_comm=idle prev_pid=0 prev_prio=120 prev_state=R "
     "==> next_comm=gui thread next_pid=41 next_prio=120"),
    (41, 1, 1_000_000_002, "sched_switch", "prev_comm=gui thread prev_pid=41 prev_prio=120 prev_state=R+ "
     "==> next_comm=peer=1 next_pid=55 next_prio=120"),
    (41, 1, 1_000_000_004, "sched_migrate_task", "comm=gui thread pid=41 prio=120 orig_cpu=1 dest_cpu=0"),
    (42, 0, 1_000_000_005, "sched_wakeup_new", "comm=render pid=42 prio=120 target_cpu=000"),
    (41, 0, 1_000_000_999, "sched_switch", "prev_comm=gui thread prev_pid=41 prev_prio=120 prev_state=D "
     "==> next_comm=idle next_pid=0 next_prio=120"),
    (42, 0, 1_000_001_010, "sched_process_exit", "comm=render pid=42 prio=120"),
    (42, 0, 1_000_001_011, "sched_switch", "prev_comm=render prev_pid=42 prev_prio=120 prev_state=Z "
     "==> next_comm=idle next_pid=0 next_prio=120"),
    (42, 0, 1_000_001_012, "sched_switch", "prev_comm=render prev_pid=42 prev_prio=120 prev_state=? "
     "==> next_comm=idle next_pid=0 next_prio=120"),
)


def trace_text(rows=EVENT_ROWS, marker=""):
    pretty, native = ["# tracer: nop\n", marker], ["# tracer: nop\n", marker]
    for pid, cpu, ns, name, text in rows:
        sec, usec = divmod((ns + 500) // 1000, 1_000_000)
        raw = f"type: {IDS[name]}" if name in IDS else f"# fefc {text}"
        pretty.append(f"#test-name-{pid:<7} [{cpu:03}] d..2. {sec}.{usec:06}: {name}: {text}\n")
        native.append(f"{pid} {cpu} {ns} {raw}\n")
    return "".join(pretty), "".join(native)


def load_rows(path):
    with path.open(encoding="utf-8") as stream:
        rows = csv.DictReader(stream)
        assert rows.fieldnames == COLUMNS
        numeric = {"seq", "timestamp_ns", "cpu", "tid", "other_tid", "target_cpu", "dropped_count"}
        return [{k: (int(v) if k in numeric else v) if v else None for k, v in row.items()} for row in rows]


class Normalization(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)

    def normalize(self, sources, counters, issues=None, clock_markers=()):
        for name, text in zip((RAW_NAME, NS_NAME), sources):
            (self.path / name).write_text(text, encoding="utf-8")
        issues = [] if issues is None else issues
        loss, failure = export(self.path, COLUMNS, BASE, IDS, counters, issues, clock_markers)
        rows = load_rows(self.path / CSV_NAME)
        for i, row in enumerate(rows, 1):
            errors = []
            _check_schema(row, "sched_event", SCHEMA, "sched", errors)
            self.assertEqual(errors, [])
            self.assertEqual(row["seq"], i)
        return loss, failure, rows, issues

    def test_exact_ns_order_events_and_preemption(self):
        marker = (77, 0, 1_000_000_000, "tracing_mark_write", "K2 seq=7")
        evidence = [{"token": marker[-1], "observations": []}]
        loss, failure, rows, issues = self.normalize(trace_text((marker, *EVENT_ROWS)), {0: stats(7), 1: stats(3)},
                                                     clock_markers=evidence)
        self.assertEqual(evidence[0]["observations"], [{"trace_ns": marker[2], "cpu": 0, "pid": 77}])
        self.assertEqual((loss, failure, issues), (0, None, []))
        self.assertEqual([r["timestamp_ns"] for r in rows], [r[2] for r in EVENT_ROWS])
        self.assertEqual([r["event"] for r in rows],
                         ["wakeup", "switch", "switch", "migrate", "wakeup_new", "switch", "exit", "switch", "switch"])
        self.assertEqual((rows[0]["cpu"], rows[0]["tid"], rows[0]["target_cpu"]), (0, 41, 1))
        self.assertEqual((rows[1]["tid"], rows[1]["other_tid"]), (0, 41))
        self.assertEqual((rows[2]["tid"], rows[2]["other_tid"], rows[2]["prev_state"]), (41, 55, "runnable"))
        self.assertEqual(rows[3]["target_cpu"], 0)
        self.assertEqual([rows[i]["prev_state"] for i in (5, 7, 8)], ["blocked", "exited", "unknown"])

    def test_loss_markers_are_not_counted_twice(self):
        loss, failure, rows, issues = self.normalize(
            trace_text(EVENT_ROWS[:1], "CPU:0 [LOST 3 EVENTS]\n"), {0: stats(1, overrun=3), 1: stats(overrun=4)})
        self.assertEqual((loss, failure, issues), (7, None, []))
        self.assertEqual([(r["event"], r["timestamp_ns"], r["dropped_count"]) for r in rows],
                         [("loss", 1_000_000_001, 3), ("wakeup", 1_000_000_001, None)])

    def test_incomplete_loss_evidence_is_unknown(self):
        for marker, counters in (("CPU:0 [LOST EVENTS]\n", {0: stats(1, overrun=2)}),
                                 ("CPU:0 [LOST 3 EVENTS]\n", {0: stats(1, overrun=2)}),
                                 ("", {0: stats(1, **{"commit overrun": 1})}),
                                 ("", {0: stats(1, **{"read events": 1})}),
                                 ("", {0: stats(2)}), ("", {})):
            with self.subTest(marker=marker, counters=counters):
                loss, failure, rows, issues = self.normalize(trace_text(EVENT_ROWS[:1], marker), counters)
                self.assertIsNone(loss)
                self.assertIsNone(failure)
                self.assertTrue(issues)
                self.assertEqual(rows[-1]["event"], "wakeup")

    def test_mismatch_truncation_and_invalid_payload_preserve_verified_prefix(self):
        pretty, native = trace_text(EVENT_ROWS[:2])
        malformed = ((pretty, native.replace("11 1", "11 0")),
                     (pretty, native.removesuffix("\n")),
                     (pretty.replace("next_prio=120", "next_prio=oops"), native),
                     (pretty, native.replace(f"type: {IDS['sched_switch']}", "type: 1")))
        for sources in malformed:
            with self.subTest(sources=sources):
                loss, failure, rows, issues = self.normalize(sources, {0: stats(1), 1: stats(1)})
                self.assertIsNone(loss)
                self.assertIn(failure, issues)
                self.assertEqual([r["event"] for r in rows], ["wakeup"])
                self.assertEqual((self.path / NS_NAME).read_text(), sources[1])


class FakeTrace(TraceInstance):
    def __init__(self, run_dir, mode):
        super().__init__(run_dir / "tracefs", run_dir / "online")
        self.mode = mode
        self.was_armed = False
        self.marker_rows = []

    def create(self):
        super().create()
        self.fixture("tracing_on", "1")
        self.fixture("current_tracer", "nop")
        self.fixture("events/enable", "0")
        self.fixture("trace_clock", "local [mono] global")
        self.fixture("buffer_size_kb", "64")
        self.fixture("tracing_cpumask", "3")
        self.fixture("trace", "")
        self.fixture("trace_marker", "")
        if self.mode == "configure-failure":
            return
        for event, event_id in IDS.items():
            self.fixture(f"events/sched/{event}/id", str(event_id))
            self.fixture(f"events/sched/{event}/enable", "0")
        for cpu in (0, 1):
            self.set_stats(cpu, 0)

    def fixture(self, name, value):
        file = self.path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(value, encoding="ascii")

    def set_stats(self, cpu, entries):
        self.fixture(f"per_cpu/cpu{cpu}/stats", "\n".join(f"{name}: {n}" for name, n in stats(entries).items()))

    def write(self, name, value):
        if name == "trace_clock":
            value = "local [mono] global"
        if name == "tracing_on" and value == 1:
            self.was_armed = True
        self.fixture(name, f"{value}\n")

    def snapshot(self, path, *, native):
        rows = sorted((*EVENT_ROWS, *self.marker_rows), key=lambda row: row[2]) if self.was_armed else []
        for cpu in (0, 1):
            self.set_stats(cpu, sum(row[1] == cpu for row in rows))
        text = trace_text(rows)[native]
        if native and self.mode == "malformed":
            text = text.removesuffix("\n")
        self.fixture("trace", text)
        super().snapshot(path, native=native)

    def remove(self):
        if self.mode == "cleanup-failure":
            raise OSError("测试：实例忙")
        shutil.rmtree(self.path)


def fake_worker(path, mode):
    trace = FakeTrace(path, mode)
    config = json.loads((path / "config.json").read_text())

    def fake_sweep(instance, cpus, phase, capture, now):
        affinity = [{0, 1}]
        index = len(capture.get("clock_markers", []))
        with patch.object(os, "sched_getaffinity", lambda _: affinity[0], create=True), \
                patch.object(os, "sched_setaffinity", lambda _, mask: affinity.__setitem__(0, mask), create=True):
            sweep(instance, cpus, phase, capture, now)
        assert affinity[0] == {0, 1}
        markers = capture["clock_markers"][index:]
        assert (trace.path / "trace_marker").read_text().splitlines() == [m["token"] for m in markers]
        trace.marker_rows.extend((os.getpid(), m["requested_cpu"], m["mono_before_ns"] + 1,
                                  "tracing_mark_write", m["token"]) for m in markers)

    with patch("collector.main.sweep", fake_sweep), interrupt_wakeup() as (interrupted, wake_fd):
        return work(path, config, SCHEMA, sys.stdin.fileno(), interrupted, wake_fd, lambda: trace)


class WorkerProtocol(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.root = self.path / "tracefs"
        (self.root / "instances").mkdir(parents=True)
        (self.root / "tracing_on").write_text("1\n")
        (self.root / "buffer_size_kb").write_text("4096\n")
        (self.path / "online").write_text("0-1\n")
        self.config = json.loads((ROOT / "configs/e1-light.json").read_text())
        self.config.update(BASE, capture={"scheduler": True}, execution={"cpus": [0, 1]},
                           measurement={"start_at_ns": None, "warmup_ns": 0, "duration_ns": 1})
        self.set_config()

    def set_config(self):
        tmp = self.path / "next.json"
        tmp.write_text(json.dumps(self.config))
        tmp.replace(self.path / "config.json")

    def launch(self, mode="normal", *, expect_ready=True):
        self.process = subprocess.Popen([sys.executable, "-m", "test_collector", str(self.path), mode],
                                        cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True,
                                        env={**os.environ, "PYTHONPATH": str(ROOT / "tests")})
        self.addCleanup(self.reap)
        if expect_ready:
            self.assertTrue(select.select([self.process.stdout], [], [], 5)[0], "等待 ready 超时")
            ready = self.check_event(json.loads(self.process.stdout.readline()), "ready")
            self.assertEqual(ready["clock"]["trace_clock"], "mono")
            self.assertEqual(ready["clock"]["alignment"]["state"], "unverified")
            self.instance = self.root / "instances" / ready["capture"]["instance"]
            self.assertEqual((self.instance / "tracing_on").read_text().strip(), "0")

    def reap(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.communicate(timeout=5)

    def check_event(self, event, kind):
        errors = []
        _check_schema(event, "lifecycle", SCHEMA, "lifecycle", errors)
        self.assertEqual(errors, [])
        self.assertEqual(event["event"], kind)
        self.assertEqual(event["run_id"], BASE["run_id"])
        return event["details"]

    def send(self, command, start_at=None):
        line = json.dumps(dict(BASE, command=command, start_at_ns=start_at))
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()

    def start(self, start_at):
        self.config["measurement"]["start_at_ns"] = start_at
        self.set_config()
        self.send("start", start_at)

    def finish(self, code=0, *, removed=True):
        stdout, stderr = self.process.communicate(timeout=5)
        self.assertEqual(self.process.returncode, code, stderr)
        details = self.check_event(json.loads(stdout), "error" if code else "done")
        if removed:
            self.assertEqual(list((self.root / "instances").iterdir()), [])
        self.assertEqual((self.root / "tracing_on").read_text(), "1\n")
        return details

    def test_start_stop_exports_private_files_and_bracketed_cpu_markers(self):
        self.launch()
        start_at = now_ns() + 250_000_000
        self.start(start_at)
        time.sleep(max(0, (start_at + 1 - now_ns()) / 1_000_000_000))
        self.send("stop")
        done = self.finish()
        self.assertEqual(done["lost_events"], 0)
        self.assertEqual(done["clock"]["alignment"]["state"], "unverified")
        self.assertEqual(done["scheduler_trace"]["path"], RAW_NAME)
        self.assertEqual(done["native_trace_path"], NS_NAME)
        self.assertEqual(done["clock_marker_path"], MARKER_NAME)
        self.assertEqual(done["clock"]["alignment"]["evidence"], MARKER_NAME)
        self.assertLess(done["capture"]["arm_after_ns"], start_at)
        evidence = json.loads((self.path / MARKER_NAME).read_text())
        self.assertEqual([(m["phase"], m["requested_cpu"]) for m in evidence["markers"]],
                         [("start", 0), ("start", 1), ("stop", 0), ("stop", 1)])
        for marker in evidence["markers"]:
            observed, = marker["observations"]
            self.assertEqual(observed["cpu"], marker["requested_cpu"])
            self.assertEqual(observed["pid"], evidence["collector_pid"])
            self.assertLessEqual(marker["mono_before_ns"], observed["trace_ns"])
            self.assertLessEqual(observed["trace_ns"], marker["mono_after_ns"])
        self.assertEqual(len(load_rows(self.path / CSV_NAME)), len(EVENT_ROWS))
        for artifact in (CSV_NAME, RAW_NAME, NS_NAME, MARKER_NAME):
            path = self.path / artifact
            self.assertEqual(path.stat().st_uid, self.path.stat().st_uid)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertFalse(list(self.path.glob(f".{artifact}.*")))

    def test_expired_start_is_rejected_without_arming(self):
        self.launch()
        self.start(now_ns() - 1)
        details = self.finish(2)
        self.assertIn("错过", details["reason"])
        self.assertIsNone(details["lost_events"])
        self.assertIsNone(details["capture"]["arm_after_ns"])
        self.assertEqual(load_rows(self.path / CSV_NAME), [])

    def test_frozen_start_and_other_configuration_must_match(self):
        self.launch()
        self.config["workload"]["seed"] += 1
        self.start(now_ns() + 1_000_000_000)
        self.assertIn("冻结配置不一致", self.finish(2)["reason"])

    def test_eof_after_start_preserves_capture(self):
        self.launch()
        self.start(now_ns() + 1_000_000_000)
        details = self.finish(5)
        self.assertIn("stdin", details["reason"])
        self.assertEqual(len(load_rows(self.path / CSV_NAME)), len(EVENT_ROWS))

    def test_sigterm_after_start_exports_and_cleans_up(self):
        self.launch()
        self.start(now_ns() + 1_000_000_000)
        deadline = time.monotonic() + 2
        while (self.instance / "tracing_on").read_text().strip() != "1" and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual((self.instance / "tracing_on").read_text().strip(), "1")
        self.process.terminate()
        self.finish(143)
        self.assertEqual(len(load_rows(self.path / CSV_NAME)), len(EVENT_ROWS))

    def test_configure_failure_removes_private_instance(self):
        self.launch("configure-failure", expect_ready=False)
        self.assertIn("私有 tracefs 实例", self.finish(3)["reason"])

    def test_lazy_global_buffer_fails_without_touching_top_level(self):
        top_size = self.root / "buffer_size_kb"
        top_size.write_text("7 (expanded: 1408)\n")
        self.launch(expect_ready=False)
        self.assertIn("未创建采集实例", self.finish(3)["reason"])
        self.assertEqual(top_size.read_text(), "7 (expanded: 1408)\n")

    def test_export_failure_keeps_raw_views_and_valid_csv_prefix(self):
        self.launch("malformed")
        self.start(now_ns() + 1_000_000_000)
        self.send("stop")
        details = self.finish(5)
        self.assertIsNone(details["lost_events"])
        self.assertTrue((self.path / RAW_NAME).is_file())
        self.assertFalse((self.path / NS_NAME).read_bytes().endswith(b"\n"))
        self.assertEqual(len(load_rows(self.path / CSV_NAME)), len(EVENT_ROWS))

    def test_cleanup_failure_never_emits_done(self):
        self.launch("cleanup-failure")
        self.send("stop")
        details = self.finish(6, removed=False)
        self.assertIn(self.instance.name, details["reason"])
        self.assertEqual((self.instance / "tracing_on").read_text().strip(), "0")


def live_smoke():
    """通过实际 CLI 验证采集与 sudo 产物交接，保留验收目录。"""
    assert sys.platform == "linux", "真实采集需要 Linux"
    root = Path("/sys/kernel/tracing")

    def sudo_read(command, names):
        return subprocess.check_output(["sudo", "-n", "--", command, *[str(root / name) for name in names]],
                                       text=True, timeout=5)

    def top_state():
        return (sudo_read("cat", ("tracing_on", "trace_clock", "current_tracer", "tracing_cpumask",
                                  "buffer_size_kb", "events/enable")), sudo_read("ls", ("instances",)))

    before = top_state()
    path = Path(tempfile.mkdtemp(prefix="frametune-c0-live-"))
    print(f"验收目录 {path}", flush=True)
    config = json.loads((ROOT / "configs/e1-light.json").read_text())
    cpus = sorted(os.sched_getaffinity(0))[:2]
    assert len(cpus) == 2, "跨 CPU 验收需要至少两个 CPU"
    config.update(BASE, capture={"scheduler": True}, execution={"cpus": cpus},
                  measurement={"start_at_ns": None, "warmup_ns": 0, "duration_ns": 300_000_000})
    cfg = path / "config.json"
    cfg.write_text(json.dumps(config))
    argv = ["sudo", "-n", "--", sys.executable, str(ROOT / "bin/frametune-collector"), "--run-dir", str(path)]
    with (path / "collector.stderr.log").open("w") as log, \
            (path / "collector.stdout.jsonl").open("w") as lifecycle, \
            subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, text=True) as worker:
        def receive_ready():
            assert select.select([worker.stdout], [], [], 8)[0], "等待采集器 ready 超时"
            line = worker.stdout.readline()
            lifecycle.write(line)
            lifecycle.flush()
            return json.loads(line)["event"] == "ready"

        def command(name, at=None):
            worker.stdin.write(json.dumps(dict(BASE, command=name, start_at_ns=at)) + "\n")
            worker.stdin.flush()

        try:
            if receive_ready():
                start = now_ns() + 1_000_000_000
                config["measurement"]["start_at_ns"] = start
                pending = path / "next.json"
                pending.write_text(json.dumps(config))
                pending.replace(cfg)
                command("start", start)
                time.sleep(max(0, (start - now_ns()) / 1_000_000_000))
                workload = """import os, sys, time
cpus = list(map(int, sys.argv[1:]))
for i in range(30):
    os.sched_setaffinity(0, {cpus[i % len(cpus)]})
    time.sleep(0.002)
"""
                subprocess.run([sys.executable, "-c", workload, *map(str, cpus)], check=True, timeout=3)
                time.sleep(max(0, (start + config["measurement"]["duration_ns"] - now_ns()) / 1_000_000_000))
                command("stop")
        finally:
            # 前面的检查即使失败，也通过 EOF 通知采集器导出并清理实例。
            stdout, _ = worker.communicate(timeout=12)
            lifecycle.write(stdout)
    after = top_state()
    (path / "tracefs-top.before.txt").write_text("".join(before))
    (path / "tracefs-top.after.txt").write_text("".join(after))
    assert before == after, "顶层配置或实例列表与采集前不同"
    messages = [json.loads(line) for line in (path / "collector.stdout.jsonl").read_text().splitlines()]
    assert worker.returncode == 0, messages
    assert [m["event"] for m in messages] == ["ready", "done"], messages
    done = messages[-1]["details"]
    assert done["lost_events"] == 0 and not done["issues"], done
    assert done["clock"]["alignment"]["state"] == "unverified"
    for name in (CSV_NAME, RAW_NAME, NS_NAME, MARKER_NAME):
        metadata = (path / name).stat()
        assert metadata.st_uid == os.getuid() and stat.S_IMODE(metadata.st_mode) == 0o600, name
    rows = load_rows(path / CSV_NAME)
    assert any(row["timestamp_ns"] % 1_000 for row in rows), "没有观察到微秒以下的时间戳"
    kinds = {row["event"] for row in rows}
    assert kinds == set(EVENTS.values()), kinds
    for row in rows:
        errors = []
        _check_schema(row, "sched_event", SCHEMA, "sched", errors)
        assert not errors, errors
    evidence = json.loads((path / MARKER_NAME).read_text())
    assert not evidence["issues"], evidence
    assert {(m["phase"], m["requested_cpu"]) for m in evidence["markers"]} == {
        (phase, cpu) for phase in ("start", "stop") for cpu in cpus
    }, evidence
    for marker in evidence["markers"]:
        observed, = marker["observations"]
        assert observed["cpu"] == marker["requested_cpu"] and observed["pid"] == evidence["collector_pid"], marker
    print(f"C0 采集验收通过，{len(rows)} 条调度事件，{len(evidence['markers'])} 个标记，丢失量 0。K2 未验证。")


if __name__ == "__main__":
    if sys.argv[1:] == ["--live"]:
        sys.exit(live_smoke())
    if len(sys.argv) == 3:
        raise SystemExit(fake_worker(Path(sys.argv[1]), sys.argv[2]))
    unittest.main()
