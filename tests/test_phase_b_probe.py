"""逐帧归因只使用有序应用边界和确定的调度区间。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from analyze_phase_b_probe import frames, split
from run_phase_b_probe import order


def event(kind, time, role="gui", revision=1, frame=2, planned=100):
    return dict(event=kind, timestamp_ns=time, thread_key=role, revision=revision,
                frame_id=frame, planned_ns=planned)


class ProbeAttribution(unittest.TestCase):
    def test_gap_is_not_blocked_and_crossing_is_clipped(self):
        self.assertEqual(split([(98, 104, "runnable"), (108, 117, "blocked")], 100, 110),
                         dict(running=0, runnable=4, blocked=2, unknown=4))
        with self.assertRaisesRegex(ValueError, "重叠"):
            split([(98, 111, "runnable"), (100, 110, "blocked")], 100, 110)

    def test_frame_join_and_wait_counterfactual(self):
        rows = [event("UPDATE_REQUEST", 103), event("STAGE_END", 105),
                event("SYNC_CONSUME", 110, "render"), event("RENDER_END", 111, "render"),
                event("FRAME_SUBMIT", 121, "render"),
                event("UPDATE_REQUEST", 130, revision=2, planned=128),
                event("UPDATE_SKIPPED", 140, revision=0, planned=139)]
        intervals = {"gui": [(100, 103, "runnable"), (103, 105, "running")],
                     "render": [(105, 110, "blocked"), (110, 111, "running"), (111, 121, "blocked")]}
        items, counts = frames(rows, 100, 150, 16, intervals)
        self.assertEqual(counts, dict(skipped=1, requested=2, unsubmitted=1, complete=1,
                                      complete_late=1, complete_precise=1, deadline_crossed_after_render_end=1))
        frame, = items
        self.assertEqual(frame["total"], 21)
        self.assertEqual((frame["runnable"], frame["running"], frame["blocked"]), (3, 3, 15))
        self.assertFalse(frame["queue_removal_crosses_deadline"])
        self.assertTrue(frame["post_render_block_removal_crosses_deadline"])
        self.assertEqual(frames(rows, 100, 120, 16)[1]["submit_after_window"], 1)

    def test_swap_must_be_unique_and_inside_render_to_submit(self):
        rows = [event("UPDATE_REQUEST", 103), event("STAGE_END", 105),
                event("SYNC_CONSUME", 110, "render"), event("RENDER_END", 111, "render"),
                event("FRAME_SUBMIT", 121, "render")]
        swaps = {"render": [(110, 113, "eglSwapBuffers"), (113, 120, "glXSwapBuffers")]}
        items, counts = frames(rows, 100, 150, 16, swaps=swaps)
        self.assertEqual(counts["swap_matched"], 1)
        self.assertEqual((items[0]["swap_call"], items[0]["swap_api"]), (7, "glXSwapBuffers"))
        swaps["render"].append((111, 112, "eglSwapBuffers"))
        items, counts = frames(rows, 100, 150, 16, swaps=swaps)
        self.assertEqual(counts["swap_ambiguous"], 1)
        self.assertNotIn("swap_call", items[0])

    def test_inconsistent_handoff_is_excluded(self):
        rows = [event("UPDATE_REQUEST", 103), event("STAGE_END", 111),
                event("SYNC_CONSUME", 110, "render"), event("RENDER_END", 112, "render"),
                event("FRAME_SUBMIT", 114, "render")]
        self.assertEqual(frames(rows, 100, 150, 16)[1]["invalid_path"], 1)

    def test_interleave_balances_position(self):
        steps = list(order(("a", "b"), 3))
        self.assertEqual(steps, [(1, "a"), (1, "b"), (2, "b"), (2, "a"), (3, "a"), (3, "b")])
        self.assertEqual(len({tuple(case for r, case in order(("a", "b", "c"), 6) if r == rep)
                              for rep in range(1, 7)}), 6)


if __name__ == "__main__":
    unittest.main()
