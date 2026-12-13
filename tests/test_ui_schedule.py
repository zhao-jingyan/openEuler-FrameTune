"""验证 T6 突发场景、绝对槽号和预热边界。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from experiments.ui_bench import SCENE, scene_config
from tools.ui_schedule import BURST_SCENE, active_slot, planned_count
from tools.validate_run import SCHEMA_PATH, _read_json, _validator, validate_frame_helper


class UiScheduleTests(unittest.TestCase):
    def test_t6_config_is_frozen_and_saturated(self):
        config = scene_config(SCENE)
        validator = _validator("config", _read_json(SCHEMA_PATH))
        validator.validate(config)
        self.assertEqual(config["workload"]["scene_id"], "waveform-burst-helper-detached-v1")
        self.assertEqual(config["competition"]["workers"], 4)
        self.assertEqual(config["frozen"], {"workload": True, "targets": True, "protocol": True})

    def test_three_sampled_bursts_after_warmup(self):
        period = 16_666_667
        workload = {"scene_id": BURST_SCENE, "update_period_ns": period}
        start = 10_000_000_000
        lower = start + 500_000_000
        upper = lower + 3_000_000_000
        self.assertEqual(planned_count(workload, start, start, lower), 10)
        self.assertEqual(planned_count(workload, start, lower, upper), 30)
        self.assertTrue(active_slot(workload, 9))
        self.assertFalse(active_slot(workload, 10))
        self.assertFalse(active_slot(workload, 59))
        self.assertTrue(active_slot(workload, 60))
        self.assertEqual(planned_count(workload, start, start + 10 * period, start + 60 * period), 0)

    def test_other_scenes_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "不支持的场景"):
            scene_config("other-scene")

    def test_helper_evidence_requires_the_same_revision_before_submission(self):
        app = [dict(event="UPDATE_REQUEST", update_id=61, revision=1, timestamp_ns=100),
               dict(event="STAGE_END", revision=1, timestamp_ns=118),
               dict(event="SYNC_CONSUME", frame_id=2, revision=1, timestamp_ns=119),
               dict(event="FRAME_SUBMIT", frame_id=2, revision=1, timestamp_ns=125)]
        threads = {"helper": dict(roles=["frame_helper"], registered_ns=80, exited_ns=150)}
        header = "revision,update_id,started_ns,completed_ns,consumed_ns,value\n"
        with TemporaryDirectory() as directory:
            file = Path(directory) / "frame_helper.csv"
            for row, valid in (("1,61,106,112,0,17", True),
                               ("1,61,106,112,115,17", False),
                               ("1,60,106,112,0,17", False),
                               ("", False)):
                with self.subTest(row=row):
                    file.write_text(header + (row + "\n" if row else ""), encoding="utf-8")
                    self.assertEqual(not validate_frame_helper(file, "detached", app, threads), valid)
