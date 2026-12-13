import tempfile
import unittest
from pathlib import Path

from collector.tracefs import NS_NAME, RAW_NAME
from tools.analyze_u2_swap_probe import attribute_swap, swap_calls, wake_contexts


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
