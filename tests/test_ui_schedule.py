"""验证 F3 的绝对槽号以及预热与采样边界。"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from experiments.ui_bench import PAIR_BASES, PAIRED_SCENES, SCENES, scene_config
from tools.ui_schedule import BURST_SCENE, active_slot, planned_count
from tools.validate_run import SCHEMA_PATH, _read_json, _validator, validate_frame_helper


class UiScheduleTests(unittest.TestCase):
    def test_frozen_configs_preserve_work_even_when_pressure_changes(self):
        configs = [scene_config(scene) for scene in SCENES]
        validator = _validator("config", _read_json(SCHEMA_PATH))
        for config in configs:
            validator.validate(config)
            self.assertEqual(config["measurement"], configs[0]["measurement"])
            self.assertEqual(config["strategy"], {"kind": "default"})
        self.assertEqual([c["competition"]["workers"] for c in configs], [0, 0, 2, 4, 0, 4])
        self.assertEqual(configs[2]["workload"], configs[1]["workload"])
        self.assertEqual(configs[3]["workload"], configs[1]["workload"])
        for index in (4, 5):
            self.assertEqual(configs[index]["workload"], dict(configs[1]["workload"], scene_id=BURST_SCENE))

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

    def test_paired_configs_only_switch_dependency(self):
        self.assertEqual(len(PAIRED_SCENES), 6)
        validator = _validator("config", _read_json(SCHEMA_PATH))
        for key, base_scene in PAIR_BASES.items():
            detached, required = (scene_config(f"{key}-helper-{mode}") for mode in ("detached", "required"))
            base = scene_config(base_scene)
            for paired in (detached, required):
                validator.validate(paired)
                self.assertEqual(paired["competition"], base["competition"])
                self.assertEqual(paired["measurement"], base["measurement"])
                self.assertTrue(all(active_slot(paired["workload"], slot) == active_slot(base["workload"], slot)
                                    for slot in range(210)))
            required["run_id"] = detached["run_id"]
            required["workload"]["scene_id"] = detached["workload"]["scene_id"]
            self.assertEqual(required, detached)

    def test_helper_evidence_requires_the_same_revision_before_submission(self):
        app = [dict(event="UPDATE_REQUEST", update_id=61, revision=1, timestamp_ns=100),
               dict(event="STAGE_END", revision=1, timestamp_ns=118),
               dict(event="SYNC_CONSUME", frame_id=2, revision=1, timestamp_ns=119),
               dict(event="FRAME_SUBMIT", frame_id=2, revision=1, timestamp_ns=125)]
        threads = {"helper": dict(roles=["frame_helper"], registered_ns=80, exited_ns=150)}
        header = "revision,update_id,started_ns,completed_ns,consumed_ns,value\n"
        with TemporaryDirectory() as directory:
            file = Path(directory) / "frame_helper.csv"
            for mode, row, valid in (("required", "1,61,106,112,115,17", True),
                                     ("detached", "1,61,106,112,0,17", True),
                                     ("required", "1,61,106,112,0,17", False),
                                     ("detached", "1,61,106,112,115,17", False),
                                     ("required", "1,61,106,112,111,17", False),
                                     ("required", "1,61,106,112,120,17", False),
                                     ("required", "1,60,106,112,115,17", False),
                                     ("required", "", False)):
                with self.subTest(mode=mode, row=row):
                    file.write_text(header + (row + "\n" if row else ""), encoding="utf-8")
                    self.assertEqual(not validate_frame_helper(file, mode, app, threads), valid)
            file.write_text(header + "1,61,106,112,115,17\n", encoding="utf-8")
            self.assertTrue(validate_frame_helper(file, "required", [*app[:2], app[-1]], threads))
