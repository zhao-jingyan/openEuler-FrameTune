import tempfile
import unittest
from pathlib import Path

from collector.tracefs import NS_NAME, RAW_NAME
from tools.analyze_u2_swap_probe import attribute_swap, dependency_analysis, summarize_dependencies, swap_calls, wake_contexts


class SwapAttributionTests(unittest.TestCase):
    def setUp(self):
        self.intervals = [(100, 110, "running"), (110, 150, "blocked"),
                          (150, 160, "runnable"), (160, 180, "running")]
        self.call = (105, 170, 9, "glXSwapBuffers")
        self.source = dict(kind="task", comm="llvmpipe-2", tid=17, cpu=2, flags="d....")
        self.clock = dict(offset_ns=20, uncertainty_ns=2)

    def test_match_uses_same_tid_and_native_ns(self):
        matched = attribute_swap(100, 180, 9, self.intervals, [self.call],
                                 {(9, 130): [self.source], (9, 150): [{"kind": "wrong"}]}, self.clock)
        self.assertEqual(matched["match"], "matched")
        self.assertEqual(matched["timing"], dict(running=15, runnable=10, blocked=40, unknown=0))
        self.assertEqual(matched["blocking"], [dict(overlap_ns=40, end_trace_ns=130, source=self.source)])

    def test_unknown_sources_include_ambiguous_and_at_boundary(self):
        wakes = {(9, 130): [self.source]}
        for calls, sources in [([self.call], {}), ([self.call], {(9, 130): [self.source] * 2}),
                               ([(105, 151, 9, "glXSwapBuffers")], wakes)]:
            with self.subTest(calls=calls, sources=sources):
                frame = attribute_swap(100, 180, 9, self.intervals, calls, sources, self.clock)
                self.assertEqual(frame["blocking"][0]["source"], {"kind": "unknown"})

    def test_rejects_cross_tid_multiple_partial_and_unknown_schedule(self):
        for calls, state in [([], "missing"), ([(105, 170, 8, "glXSwapBuffers")], "cross_tid"),
                             ([self.call, (110, 160, 9, "eglSwapBuffers")], "ambiguous"),
                             ([(99, 170, 9, "glXSwapBuffers")], "outside_frame")]:
            with self.subTest(state=state):
                self.assertEqual(attribute_swap(100, 180, 9, self.intervals, calls, {}, self.clock),
                                 {"match": state})
        self.assertEqual(attribute_swap(100, 180, 9, self.intervals[:-1], [self.call], {}, self.clock)["match"],
                         "incomplete_schedule")

    def test_csv_rejects_loss_duplicate_and_incomplete_row(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "swap-api.csv"
            header, row = "begin_ns,end_ns,tid,api\n", "105,170,9,glXSwapBuffers\n"
            path.write_text(header + row)
            self.assertEqual(swap_calls(path), [self.call])
            for body in (row + "0,0,0,LOSS\n", row * 2, "105,170,9\n"):
                path.write_text(header + body)
                with self.assertRaises(ValueError):
                    swap_calls(path)

    def test_raw_views_separate_recording_context_from_wakeup_target(self):
        scheduler = [dict(event="wakeup", timestamp_ns=1_000_040_123, cpu=2, tid=9, target_cpu=1)]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            text = "llvmpipe-2-17 [002] d.h.. 1.000040: sched_wakeup: comm=Render pid=9 prio=100 target_cpu=001\n"
            (root / RAW_NAME).write_text(text)
            (root / NS_NAME).write_text("17 2 1000040123 type: 222\n")
            contexts = wake_contexts(root, scheduler, {9})
            self.assertEqual(contexts[9, 1_000_040_123], [dict(self.source, kind="irq", flags="d.h..")])
            (root / NS_NAME).write_text("9 2 1000040123 type: 222\n")
            with self.assertRaises(ValueError):
                wake_contexts(root, scheduler, {9})

    def test_dependency_measures_waker_queue_not_render_or_activation_delay(self):
        source = self.source
        scheduler = [dict(timestamp_ns=80, event="switch", tid=22, other_tid=17, cpu=2, prev_state="blocked"),
                     dict(timestamp_ns=100, event="switch", tid=17, other_tid=22, cpu=2, prev_state="runnable"),
                     dict(timestamp_ns=120, event="switch", tid=22, other_tid=17, cpu=2, prev_state="blocked")]
        clock = dict(self.clock, valid_from_trace_ns=70, valid_to_trace_ns=200)
        wakes = {(9, 130): [source]}
        inspect = dependency_analysis(scheduler, {9: [(125, source)]}, clock, wakes)
        result = inspect(9, 110, 150, 105, 170)
        self.assertEqual(result["state"], "verified")
        self.assertEqual(result["activation_delay_ns"], 5)
        self.assertEqual(result["timing"], dict(running=15, runnable=20, blocked=0, unknown=0))
        inspect = dependency_analysis(scheduler, {9: [(124, source), (125, source)]}, clock, wakes)
        self.assertEqual(inspect(9, 110, 150, 105, 170), dict(state="unpaired"))

    def test_counterfactual_includes_unsubmitted_and_skipped_in_gate(self):
        dep = dict(state="verified", source=self.source, timing=dict(runnable=20))
        run = dict(run="test", counts=dict(late_submitted=2, skipped=1, unsubmitted=1), frames=[
            dict(match="matched", submit_ns=100, deadline_ns=80,
                 blocking=[dict(dependency=dep, overlap_ns=40)]),
            dict(match="matched", submit_ns=100, deadline_ns=79,
                 blocking=[dict(dependency=dep, overlap_ns=40), dict(dependency={"state": "unpaired"}, overlap_ns=99)]),
        ])
        summary = summarize_dependencies([run])
        self.assertEqual(summary["rounds"][0]["missed_slots"], 4)
        self.assertEqual(summary["rounds"][0]["llvmpipe_could_cover"], 1)
        self.assertEqual(summary["llvmpipe_rounds_over_gate"], 1)
