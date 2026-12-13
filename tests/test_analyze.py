"""从共享合成样例验证分母、可用性与跨 CPU 等待。"""

from pathlib import Path
import csv
import json
import shutil
import tempfile
import unittest

from analyze.main import analyze, app_metrics
from analyze.phases import phases
from analyze.revisions import audit
from tools.validate_run import validate_run

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/s0/valid-run"


class AnalyzeRun(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run = Path(temp.name) / "run"
        shutil.copytree(FIXTURE, self.run)

    def patch_json(self, name, mutate):
        path = self.run / f"{name}.json"
        value = json.loads(path.read_text())
        mutate(value)
        path.write_text(json.dumps(value))

    def analyze(self, timeline=None):
        summary = analyze(self.run, timeline)
        self.assertEqual(validate_run(self.run), [])
        return summary

    def test_sample_metrics_and_migrated_preemption(self):
        timeline = self.run / "timeline.csv"
        summary = self.analyze(timeline)
        self.assertFalse(summary["eligibility"]["performance_comparison"])
        m = summary["metrics"]
        self.assertEqual((m["stage_p95_ns"], m["stage_over_budget_ratio"]), (9_000_000, 0.25))
        self.assertEqual((m["update_late_count"], m["update_coalesced_count"], m["update_unsubmitted_count"]), (4, 1, 1))
        self.assertEqual(m["request_to_submit_p99_ns"], 10_600_000)
        self.assertEqual(m["background_tasks"], 22)
        by_thread = {row["thread_key"]: row for row in summary["thread_metrics"]}
        self.assertEqual(by_thread["gui-1"]["runnable_wait_ns"], 4_400_000)
        self.assertFalse(by_thread["render-1"]["precise"])
        self.assertIsNone(by_thread["render-1"]["running_ns"])
        with timeline.open(newline="") as stream:
            waits = [(int(row["start_ns"]), int(row["end_ns"]), row["cpu"]) for row in csv.DictReader(stream)
                     if row["thread_key"] == "gui-1" and row["state"] == "runnable"]
        self.assertIn((1_035_000_000, 1_037_000_000, "0"), waits)
        self.assertIn((1_037_000_000, 1_039_000_000, "1"), waits)

    def test_stage_breakdown_splits_preemption_and_keeps_unobserved_tail(self):
        stages = phases(self.run)
        self.assertEqual(stages[2][5:], (9_000_000, 5_000_000, 4_000_000, 0, 0))
        self.patch_json("config", lambda d: d["measurement"].update(duration_ns=53_000_000))
        self.assertEqual(phases(self.run)[3][-1], 0, "阶段收尾仍有时钟证据时可以归因")
        self.patch_json("metadata", lambda d: d["clock"]["alignment"].update(valid_to_trace_ns=1_053_000_000))
        self.assertEqual(phases(self.run)[3][-1], 500_000, "证据覆盖以外的收尾保持未知")

    def test_warmup_excluded_and_stage_can_end_after_window(self):
        self.patch_json("config", lambda d: d["measurement"].update(warmup_ns=16_666_667, duration_ns=43_333_333))
        file = self.run / "app_events.csv"
        file.write_text(file.read_text().replace("24,1053500000,", "24,1060500000,"))
        m = self.analyze()["metrics"]
        self.assertEqual(m["update_planned_count"], 3)
        self.assertEqual(m["stage_count"], 3)
        self.assertEqual(m["stage_p99_ns"], 10_000_000)
        self.assertIsNone(m["submit_interval_p95_ns"])
        self.assertIsNone(m["background_tasks"], "跨窗口任务数不能按比例猜测")

    def test_clock_verification_keeps_outside_records_but_requires_window_margin(self):
        self.patch_json("metadata", lambda d: d["clock"]["alignment"].update(
            valid_from_trace_ns=999_000_000, valid_to_trace_ns=1_061_000_000, uncertainty_ns=1_000))
        self.assertTrue(self.analyze()["eligibility"]["scheduler_attribution"])
        self.patch_json("metadata", lambda d: d["clock"]["alignment"].update(uncertainty_ns=1_000_001))
        with self.assertRaisesRegex(ValueError, "验证区间考虑不确定度后未完全覆盖采样窗口"):
            analyze(self.run)

    def test_unverified_clocks_and_loss_suppress_derived_metrics(self):
        self.patch_json("metadata", lambda d: d["clock"]["alignment"].update(state="unverified"))
        self.patch_json("status", lambda d: d["lost_events"].update(app=1))
        summary = self.analyze()
        self.assertFalse(summary["eligibility"]["request_latency"])
        self.assertFalse(summary["eligibility"]["scheduler_attribution"])
        self.assertIsNone(summary["metrics"]["request_to_submit_p99_ns"])
        self.assertIsNone(summary["metrics"]["submit_interval_p99_ns"])
        self.assertIsNone(summary["metrics"]["update_unsubmitted_count"])
        self.assertEqual(summary["metrics"]["stage_count"], 4)

    def test_revision_audit_rejects_wrong_submit_and_preserves_metadata(self):
        self.patch_json("metadata", lambda d: d.update(revision_submission={"state": "unverified", "evidence": None}))
        path = self.run / "app_events.csv"
        original = path.read_text()
        path.write_text(original.replace("FRAME_SUBMIT,,3,2,", "FRAME_SUBMIT,,2,2,"))
        meta_path = self.run / "metadata.json"
        before = meta_path.read_bytes()
        with self.assertRaisesRegex(ValueError, "提交修订 2 与绘制修订 3 不一致"):
            audit(self.run, record=True)
        self.assertEqual(meta_path.read_bytes(), before)
        path.write_text(original)
        result = audit(self.run, record=True)
        self.assertEqual((result["revisions_coalesced"], result["revisions_unsubmitted"]), (1, 1))
        self.assertTrue(self.analyze()["eligibility"]["request_latency"])

    def test_malformed_raw_input_does_not_replace_summary(self):
        summary = (self.run / "summary.json").read_bytes()
        with (self.run / "app_events.csv").open("a") as stream:
            stream.write("broken,row\n")
        with self.assertRaisesRegex(ValueError, "不符合契约"):
            analyze(self.run)
        self.assertEqual((self.run / "summary.json").read_bytes(), summary)

    def test_burst_idle_slots_do_not_change_frame_miss_denominator(self):
        config = {
            "measurement": {"start_at_ns": 0},
            "workload": {"scene_id": "waveform-burst-v1", "update_period_ns": 10,
                         "stage_budget_ns": 5},
        }
        events = [
            {"event": "UPDATE_SKIPPED", "timestamp_ns": 99, "planned_ns": 90},
            {"event": "UPDATE_REQUEST", "timestamp_ns": 600, "planned_ns": 600, "revision": 1},
            {"event": "FRAME_SUBMIT", "timestamp_ns": 611, "revision": 1},
        ]
        metrics, _ = app_metrics(events, config, 90, 610, clean=True, verified=True)
        self.assertEqual(metrics["update_planned_count"], 2)
        self.assertEqual(metrics["update_skipped_count"], 1)
        self.assertEqual(metrics["frame_requested_count"], 1)
        self.assertEqual(metrics["frame_deadline_miss_rate"], 1.0)

    def test_frame_deadline_buckets_and_lateness(self):
        events = []
        for revision, planned in enumerate((0, 10, 20, 30), start=1):
            events.append({
                "event": "UPDATE_REQUEST", "timestamp_ns": planned,
                "planned_ns": planned, "revision": revision, "stage_id": None,
                "thread_key": "gui-1",
            })
        for revision, submitted in ((1, 8), (2, 32), (3, 45)):
            events.append({
                "event": "FRAME_SUBMIT", "timestamp_ns": submitted,
                "planned_ns": None, "revision": revision, "stage_id": None,
                "thread_key": "render-1",
            })
        config = {
            "measurement": {"start_at_ns": 0},
            "workload": {"update_period_ns": 10, "stage_budget_ns": 5},
        }
        metrics, reasons = app_metrics(events, config, 0, 40, clean=True, verified=True)
        self.assertEqual(reasons, [])
        self.assertEqual(metrics["frame_requested_count"], 4)
        self.assertEqual(metrics["frame_submitted_count"], 3)
        self.assertEqual(metrics["frame_on_time_count"], 1)
        self.assertEqual(metrics["frame_deadline_miss_count"], 3)
        self.assertEqual(metrics["frame_late_1_period_count"], 0)
        self.assertEqual(metrics["frame_late_2_period_count"], 2)
        self.assertEqual(metrics["frame_late_3plus_period_count"], 0)
        self.assertEqual(metrics["frame_unsubmitted_count"], 1)
        self.assertEqual(metrics["frame_on_time_ratio"], 0.25)
        self.assertEqual(metrics["frame_deadline_miss_rate"], 0.75)
        self.assertEqual(metrics["frame_unsubmitted_rate"], 0.25)
        self.assertEqual(metrics["frame_late_2plus_rate"], 0.5)
        self.assertEqual(metrics["frame_lateness_p95_ns"], 15)
        self.assertEqual(metrics["frame_lateness_p99_ns"], 15)
        self.assertEqual(metrics["frame_max_consecutive_miss"], 3)


if __name__ == "__main__":
    unittest.main()
