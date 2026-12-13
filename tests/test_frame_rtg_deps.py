"""验证三组实验的计划到时延和配对汇总口径。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.lib.ui_run import planned_submit_metrics
from tools.analyze_frame_rtg_deps_recheck import METRICS, expected_order, pairs_summary


class FrameRtgDepsTests(unittest.TestCase):
    def test_repetition_order_rotates_all_three_arms(self):
        self.assertEqual(expected_order(1), ("vanilla", "frame-rtg", "frame-rtg-deps"))
        self.assertEqual(expected_order(2), ("vanilla", "frame-rtg-deps", "frame-rtg"))
        self.assertEqual(expected_order(7), expected_order(1))

    def test_planned_latency_counts_first_submit_for_sampled_request_only(self):
        config = {"measurement": {"start_at_ns": 100, "warmup_ns": 20, "duration_ns": 30}}
        with TemporaryDirectory() as work:
            run = Path(work)
            (run / "app_events.csv").write_text(
                "event,revision,planned_ns,timestamp_ns\n"
                "UPDATE_REQUEST,1,110,111\nFRAME_SUBMIT,1,,121\n"
                "UPDATE_REQUEST,2,120,122\nFRAME_SUBMIT,2,,125\nFRAME_SUBMIT,2,,126\n"
                "UPDATE_REQUEST,3,145,148\nFRAME_SUBMIT,3,,170\n",
                encoding="utf-8",
            )
            self.assertEqual(planned_submit_metrics(run, config),
                             {"plan_to_submit_p50_ns": 5, "plan_to_submit_p95_ns": 25})

    def test_pair_summary_reports_both_frame_rtg_arms_and_delta(self):
        frame_rtg = {key: 10.0 for key in METRICS}
        frame_rtg_deps = {key: 5.0 for key in METRICS}
        runs = [dict(pair=1, arm="frame-rtg", metrics=frame_rtg),
                dict(pair=1, arm="frame-rtg-deps", metrics=frame_rtg_deps)]

        summary = pairs_summary(runs, 1)

        miss = summary["metrics"]["frame_deadline_miss_rate"]
        self.assertEqual((miss["frame_rtg"], miss["frame_rtg_deps"], miss["paired_delta"]), (10, 5, -5))
        self.assertEqual((miss["lower"], miss["higher"], miss["ties"]), (1, 0, 0))


if __name__ == "__main__":
    unittest.main()
