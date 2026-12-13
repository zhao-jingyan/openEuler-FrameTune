"""覆盖分级矩阵与结果验收，不依赖 Linux 来宾。"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tools.analyze_ui_rtg_matrix import METRICS, load_matrix, summarize
from tools.run_ui_rtg_matrix import order, planned_submit_metrics


class UiRtgMatrixTests(unittest.TestCase):
    def test_repetitions_keep_all_cells_and_reverse_order(self):
        cells = order("full", 0)
        self.assertEqual(len(cells), 27)
        self.assertEqual(len(set(cells)), 27)
        self.assertEqual(order("full", 1), cells[::-1])
        self.assertEqual(sum(profile == "u5" and scene.endswith("required") for scene, profile in cells), 3)
        self.assertFalse(any(profile == "u5" and scene.endswith("detached") for scene, profile in cells))
        self.assertEqual(len(order("vanilla", 0)), 6)

    def test_incomplete_matrix_or_mismatched_build_is_rejected(self):
        m = dict.fromkeys(METRICS, 0)
        m.update(update_requested_count=180, update_planned_count=180, update_skipped_count=0)
        rows = [dict(scene=scene, profile=profile, repetition=index + 1, path="run", metrics=m)
                for index in range(9) for scene, profile in order("vanilla", index)]
        document = dict(suite="vanilla", setup="S0-matched", status="completed", repetitions=9, runs=rows,
                        source_revision="revision", source_bundle_sha256="source", demo_sha256="demo")
        with TemporaryDirectory() as work:
            file = Path(work) / "matrix.json"
            file.write_text(json.dumps(document), encoding="utf-8")
            self.assertEqual(len(load_matrix(file, "vanilla", "S0-matched")["runs"]), 54)
            file.write_text(json.dumps(dict(document, runs=rows[:-1])), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "轮次"):
                load_matrix(file, "vanilla", "S0-matched")
        with self.assertRaisesRegex(ValueError, "demo_sha256"):
            summarize([document, dict(document, demo_sha256="different")])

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
