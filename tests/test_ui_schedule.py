"""验证 F3 的绝对槽号以及预热与采样边界。"""

import unittest

from experiments.ui_bench import SCENES, scene_config
from tools.ui_schedule import BURST_SCENE, active_slot, planned_count
from tools.validate_run import SCHEMA_PATH, _read_json, _validator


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
