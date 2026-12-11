import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from contextlib import redirect_stderr

from experiments.analysis.submit_chain import compare, compare_fixed, main, measure_window, submit_metrics


class SubmitChainTests(unittest.TestCase):
    def test_cropped_tail_uses_consumed_update_ids_and_earlier_equal_interval(self):
        events = []

        def add(event, ts, revision, **fields):
            events.append(dict(event=event, timestamp_ns=ts, revision=revision, seq=len(events), **fields))

        # 第一对和第二对等长。第一个保留；第二个跨槽位；窗口终点不计入。
        for frame, submit, slot, finish, begin, render_end in (
            (1, 10, 1, 4, 6, 9), (2, 40, 2, 8, 22, 35),
            (3, 70, 5, 55, 52, 67), (4, 80, 6, 71, 74, 78),
        ):
            add("UPDATE_REQUEST", finish - 1, frame, update_id=slot)
            add("STAGE_END", finish, frame)
            for event, ts in (("FRAME_BEGIN", begin), ("SYNC_CONSUME", max(begin, finish)),
                              ("RENDER_END", render_end), ("FRAME_SUBMIT", submit)):
                add(event, ts, frame, frame_id=frame, thread_key="render-1")
        timeline = [("render-1", a, b, state, 0) for a, b, state in (
            (10, 20, "runnable"), (20, 37, "blocked"), (37, 80, "running"),
        )]
        metrics = submit_metrics(events, timeline, "render-1", 10, 80)
        self.assertEqual((metrics["submit_interval_count"], metrics["adjacent_interval_count"]), (2, 1))
        self.assertEqual(metrics["submit_interval_p99_ns"], 30)
        self.assertEqual(metrics["tail"][0]["frame_id"], 2)
        self.assertEqual(metrics["tail_runnable_mean_ns"], 10)
        self.assertEqual(metrics["tail"][0]["windows"]["render_end_to_submit"],
                         {"running": 3, "runnable": 0, "blocked": 2})

    def test_gap_or_unknown_is_invalid_but_empty_window_is_zero(self):
        for spans in ([(10, 20, "unknown")], [(12, 20, "runnable")], [(10, 18, "running")]):
            with self.subTest(spans=spans), self.assertRaises(ValueError):
                measure_window(spans, [b for _, b, _ in spans], 10, 20)
        self.assertEqual(sum(measure_window([], [], 20, 10).values()), 0)

    def test_gate_checks_each_pair_and_sizes_wait_against_tail(self):
        baseline = dict(submit_interval_p99_ns=25_000_000, tail_interval_mean_ns=28_000_000,
                        tail_runnable_mean_ns=100_000, adjacent_interval_p99_ns=25_000_000)
        higher = dict(submit_interval_p99_ns=29_000_000, tail_interval_mean_ns=34_000_000,
                      tail_runnable_mean_ns=3_200_000, adjacent_interval_p99_ns=27_000_000)
        matched = {(block, workers): dict(baseline if workers == 0 else higher)
                   for block in (1, 2, 3) for workers in (0, 4, 8)}
        matched[3, 4]["adjacent_interval_p99_ns"] = baseline["adjacent_interval_p99_ns"]
        four, eight = compare(matched)
        self.assertFalse(four["passed"])
        self.assertTrue(eight["passed"])
        self.assertEqual(eight["min_submit_p99_delta_ns"], 2_500_000)
        self.assertEqual(eight["min_tail_runnable_mean_delta_ns"], 3_000_000)
        matched[2, 8]["tail_runnable_mean_ns"] -= 500_000
        matched[3, 8]["tail_runnable_mean_ns"] -= 500_000
        self.assertFalse(compare(matched)[1]["passed"])

    def test_fixed_guardrails_include_exact_boundaries_in_every_block(self):
        plan = {"order": [dict(block=i, target_roles=["render"], target_nice=-5, condition="render-5")
                          for i in range(1, 6)]}
        baseline = dict(submit_interval_p99_ns=30_000_000, adjacent_interval_p99_ns=30_000_000,
                        tail_runnable_mean_ns=4_000_000, background_tasks=1000,
                        update_unindependent_count=3, update_planned_count=1000)
        fixed = dict(baseline, submit_interval_p99_ns=27_000_000, adjacent_interval_p99_ns=28_000_000,
                     tail_runnable_mean_ns=3_000_000, background_tasks=950, update_unindependent_count=8)
        measurements = {(i, name): dict(value) for i in range(1, 6)
                        for name, value in (("default", baseline), ("render-5", fixed))}
        self.assertTrue(compare_fixed(measurements, plan)[0]["passed"])
        measurements[5, "render-5"]["background_tasks"] = 949
        (result,) = compare_fixed(measurements, plan)
        self.assertFalse(result["passed"])
        self.assertFalse(result["criteria"]["throughput"])

    def test_formal_entry_rejects_historical_batch(self):
        with TemporaryDirectory() as directory, redirect_stderr(io.StringIO()) as error:
            Path(directory, "plan.json").write_text(json.dumps({"phase": "k4"}), encoding="utf-8")
            self.assertEqual(main(["--batch", directory]), 2)
            self.assertIn("只接受独立 K5", error.getvalue())
