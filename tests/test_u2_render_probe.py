"""验证排队上界与不可归因帧的计数口径。"""

import unittest

from tools.run_u2_render_probe import render_paths


class U2RenderProbeTests(unittest.TestCase):
    def test_only_runnable_time_counts_toward_covering_lateness(self):
        events = [
            dict(event="UPDATE_REQUEST", revision=1, planned_ns=10, timestamp_ns=11),
            dict(event="STAGE_END", revision=1, timestamp_ns=12),
            dict(event="SYNC_CONSUME", revision=1, frame_id=4, timestamp_ns=15, thread_key="render"),
            dict(event="RENDER_END", frame_id=4, timestamp_ns=18, thread_key="render"),
            dict(event="FRAME_SUBMIT", revision=1, frame_id=4, timestamp_ns=23, thread_key="render"),
            dict(event="UPDATE_REQUEST", revision=2, planned_ns=20, timestamp_ns=21),
            dict(event="UPDATE_SKIPPED", planned_ns=30),
        ]
        states = [(12, 18, "running"), (18, 23, "blocked")]
        counts, paths = render_paths(events, {"render": states}, 10, 40, 10)
        self.assertEqual((counts["missed"], counts["unsubmitted"], counts["skipped"]), (2, 1, 1))
        self.assertEqual(counts["deadline_crossed_after_render"], 1)
        self.assertEqual(counts["queue_could_cover_lateness"], 0)
        self.assertEqual(paths[0]["render_end_to_submit"]["blocked"], 5)

        counts, _ = render_paths(events, {"render": [(12, 18, "running"), (18, 23, "runnable")]}, 10, 40, 10)
        self.assertEqual(counts["queue_could_cover_lateness"], 1)
        counts, _ = render_paths(events, {"render": [(12, 18, "running")]}, 10, 40, 10)
        self.assertEqual((counts["incomplete"], counts["attributable"], counts["missed"]), (1, 0, 2))
