"""用本地合成目录验证 K2 拒绝条件与 S0 元数据写入。"""

import csv
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from analyze.alignment import MARKER_NAME, verify_alignment
from tools.validate_run import validate_run

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures/s0/valid-run"


class AlignmentTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.run = Path(temporary.name) / "run"
        shutil.copytree(FIXTURE, self.run)
        self.metadata = self.run / "metadata.json"
        meta = json.loads(self.metadata.read_text())
        meta["clock"]["alignment"] = dict(state="unverified", offset_ns=None, uncertainty_ns=None,
                                          valid_from_trace_ns=None, valid_to_trace_ns=None, evidence=None)
        self.write_json("metadata.json", meta)
        self.original = self.metadata.read_bytes()
        self.base = dict(schema_version=meta["schema_version"], run_id=meta["run_id"])
        self.pid = 8900
        self.evidence = dict(self.base, collector_pid=self.pid, app_clock="CLOCK_MONOTONIC",
                             trace_clock="mono", state="unverified", issues=[], markers=[])
        self.offsets = [(21, 850), (100, 800), (0, 741), (25, 900)]
        self.make_markers(self.offsets)
        self.write_evidence()
        self.assertEqual(validate_run(self.run), [])

    def write_json(self, filename, doc):
        (self.run / filename).write_text(json.dumps(doc), encoding="utf-8")

    def write_evidence(self):
        self.write_json(MARKER_NAME, self.evidence)

    def make_markers(self, intervals):
        markers = []
        for (phase, cpu, ts), (lower, upper) in zip(
                [("start", 0, 998_000_000), ("start", 1, 999_000_000),
                 ("stop", 0, 1_062_000_000), ("stop", 1, 1_061_000_000)], intervals):
            markers.append(dict(token=f"frametune-clock:fixture:{phase}:{cpu}", phase=phase,
                                requested_cpu=cpu, mono_before_ns=ts + lower, mono_after_ns=ts + upper,
                                observations=[dict(cpu=cpu, pid=self.pid, trace_ns=ts)]))
        self.evidence["markers"] = markers

    def collector_done(self, **overrides):
        details = dict(lost_events=0, issues=[], clock_marker_path=MARKER_NAME, clock={"trace_clock": "mono"})
        details.update(overrides)
        row = dict(self.base, module="collector", event="done", timestamp_ns=1_069_000_000,
                   pid=self.pid, threads=[], details=details)
        with (self.run / "lifecycle.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row) + "\n")

    def reject(self, message):
        with self.assertRaisesRegex(ValueError, message):
            verify_alignment(self.run, write=True)
        self.assertEqual(self.metadata.read_bytes(), self.original)

    def test_default_report_and_explicit_write(self):
        self.collector_done()
        evidence_before = (self.run / MARKER_NAME).read_bytes()
        report = verify_alignment(self.run)
        self.assertTrue(report["can_write"])
        self.assertFalse(report["written"])
        self.assertEqual(self.metadata.read_bytes(), self.original)
        self.assertEqual(report["offset_interval_ns"], [100, 741])
        self.assertEqual(report["alignment"], dict(state="verified", offset_ns=420, uncertainty_ns=321,
                                                  valid_from_trace_ns=999_000_000,
                                                  valid_to_trace_ns=1_061_000_000, evidence=MARKER_NAME))
        self.assertTrue(verify_alignment(self.run, write=True)["written"])
        meta = json.loads(self.metadata.read_bytes())
        self.assertEqual(meta["clock"]["alignment"], report["alignment"])
        self.assertEqual(validate_run(self.run), [])
        self.assertEqual((self.run / MARKER_NAME).read_bytes(), evidence_before)

    def test_inclusive_intersection_and_limit(self):
        for interval, expected in (((-3_000, -3_000), 0), ((-110_000, 90_000), 100_000)):
            with self.subTest(interval=interval):
                self.make_markers([interval] * 4)
                self.write_evidence()
                report = verify_alignment(self.run)
                self.assertTrue(report["can_write"])
                self.assertEqual(report["alignment"]["uncertainty_ns"], expected)
                self.assertEqual(report["offset_interval_ns"], list(interval))

    def test_empty_intersection(self):
        self.make_markers([(0, 10), (10, 20), (11, 30), (0, 40)])
        self.write_evidence()
        self.reject("共同偏移区间为空")

    def test_excess_uncertainty(self):
        self.make_markers([(0, 200_001)] * 4)
        self.write_evidence()
        self.reject("100001 ns 超过 100000 ns")

    def test_marker_uniqueness_and_identity(self):
        cases = (
            (lambda rows: rows.pop(), "CPU 1 缺少 stop"),
            (lambda rows: rows.append(rows[0]), "token.*重复"),
            (lambda rows: rows.append(dict(rows[0], token="another")), "重复的 start marker"),
            (lambda rows: rows[0]["observations"].clear(), "恰有一条"),
            (lambda rows: rows[0]["observations"].extend(rows[0]["observations"]), "恰有一条"),
            (lambda rows: rows[0]["observations"][0].update(cpu=1), "观测 CPU 或 PID"),
            (lambda rows: rows[0]["observations"][0].update(pid=self.pid + 1), "观测 CPU 或 PID"),
            (lambda rows: rows[0].update(requested_cpu=2), "CPU 或阶段"),
            (lambda rows: rows[0].update(requested_cpu=False), "有效的整数"),
            (lambda rows: rows[0].update(mono_after_ns=0), "写入时刻倒序"),
        )
        for mutate, error in cases:
            with self.subTest(error=error):
                self.make_markers(self.offsets)
                mutate(self.evidence["markers"])
                self.write_evidence()
                self.reject(error)

    def test_all_cpu_brackets_must_enclose_window(self):
        for idx, ts in ((1, 1_000_000_000), (3, 1_059_000_000)):
            with self.subTest(marker=idx):
                self.make_markers(self.offsets)
                marker = self.evidence["markers"][idx]
                marker["observations"][0]["trace_ns"] = ts
                lo, hi = self.offsets[idx]
                marker.update(mono_before_ns=ts + lo, mono_after_ns=ts + hi)
                self.write_evidence()
                self.reject("未包围采样窗口")

    def test_window_uses_sample_start_after_warmup(self):
        config = json.loads((self.run / "config.json").read_bytes())
        config["measurement"].update(warmup_ns=5_000_000, duration_ns=55_000_000)
        self.write_json("config.json", config)
        marker = self.evidence["markers"][1]
        ts = 1_002_000_000
        marker.update(mono_before_ns=ts + 100, mono_after_ns=ts + 800)
        marker["observations"][0]["trace_ns"] = ts
        self.write_evidence()
        report = verify_alignment(self.run)
        self.assertEqual(report["alignment"]["valid_from_trace_ns"], ts)
        self.assertTrue(report["can_write"])

    def test_window_must_fit_with_reported_symmetric_uncertainty(self):
        marker = self.evidence["markers"][3]
        ts = 1_059_999_900
        marker.update(mono_before_ns=ts + 100, mono_after_ns=ts + 900)
        marker["observations"][0]["trace_ns"] = ts
        self.write_evidence()
        # 共同偏移下界为 100 ns，但整数中点与对称不确定度给出 99 ns。
        self.reject("共同 trace 区间无法")

    def test_global_loss_and_unknown_are_rejected(self):
        status = json.loads((self.run / "status.json").read_bytes())
        for stream, value in (("scheduler", 1), ("scheduler", None), ("app", 1),
                              ("control", None), ("background", 3)):
            with self.subTest(stream=stream, value=value):
                self.write_json("status.json", dict(status, lost_events=dict(status["lost_events"], **{stream: value})))
                self.reject("全局已确认零丢失")

    def test_sidecar_issues_and_mismatched_run_or_clock_are_rejected(self):
        for changes, error in (({"issues": ["trace marker 写入失败"]}, "标记无问题"),
                               ({"run_id": "other"}, "run_id 与本轮不一致"),
                               ({"trace_clock": "local"}, "时钟或证据状态不一致")):
            with self.subTest(changes=changes):
                self.write_json(MARKER_NAME, dict(self.evidence, **changes))
                self.reject(error)

    def test_collector_done_must_agree_with_sidecar(self):
        self.collector_done(lost_events=None)
        self.reject("未确认零调度丢失")

    def test_collector_pid_must_match_lifecycle_when_present(self):
        self.collector_done()
        self.evidence["collector_pid"] += 1
        for marker in self.evidence["markers"]:
            marker["observations"][0]["pid"] += 1
        self.write_evidence()
        self.reject("lifecycle 的 PID")

    def test_reuses_run_validator(self):
        status = json.loads((self.run / "status.json").read_bytes())
        self.write_json("status.json", dict(status, run_id="wrong-run"))
        self.reject("不符合契约")

    def test_write_preserves_events_outside_common_interval(self):
        path = self.run / "sched_events.csv"
        with path.open(newline="", encoding="utf-8") as stream:
            rows = list(csv.reader(stream))
        rows[1][3] = "998500000"
        rows[-1][3] = "1061500000"
        with path.open("w", newline="", encoding="utf-8") as stream:
            csv.writer(stream).writerows(rows)
        preserved = {file: file.read_bytes() for file in (path, self.run / "sched_trace.txt", self.run / MARKER_NAME)}
        report = verify_alignment(self.run, write=True)
        self.assertTrue(report["written"])
        self.assertTrue(report["can_write"])
        self.assertEqual(report["issues"], [])
        alignment = json.loads(self.metadata.read_bytes())["clock"]["alignment"]
        self.assertEqual(alignment, report["alignment"])
        self.assertEqual((alignment["state"], alignment["valid_from_trace_ns"], alignment["valid_to_trace_ns"]),
                         ("verified", 999_000_000, 1_061_000_000))
        for file, content in preserved.items():
            self.assertEqual(file.read_bytes(), content)

    def test_cli_is_read_only_unless_requested(self):
        args = [sys.executable, "-m", "analyze.alignment", "--run-dir", str(self.run)]
        report = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=True, timeout=10)
        self.assertFalse(json.loads(report.stdout)["written"])
        self.assertEqual(self.metadata.read_bytes(), self.original)
        report = subprocess.run([*args, "--write"], cwd=ROOT, capture_output=True, text=True, check=True, timeout=10)
        self.assertTrue(json.loads(report.stdout)["written"])
        self.assertEqual(validate_run(self.run), [])


if __name__ == "__main__":
    unittest.main()
