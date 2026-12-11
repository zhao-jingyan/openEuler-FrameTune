"""核对实验门槛使用逐区组差值，且不把诊断轮代作关口证据。"""

import unittest

from experiments.analysis.p1 import compare_k3, compare_k4


class P1Gates(unittest.TestCase):
    def test_k3_uses_paired_deltas_and_rejects_heavy_tracking_overhead(self):
        runs = {}
        for profile in ("light", "heavy"):
            for block in range(1, 4):
                for enabled in (False, True):
                    base = 1_000_000 if profile == "light" else 5_000_000
                    change = (0, 200_000, 400_000)[block - 1] if profile == "light" else 600_000
                    runs[profile, block, enabled] = dict(stage_p95_ns=base + change * enabled,
                        stage_p99_ns=base, submit_interval_p99_ns=20_000_000,
                        stage_over_budget_ratio=0.02, skip_ratio=0)
        results = compare_k3(runs)
        failed = [r for r in results if not r["passed"]]
        self.assertEqual([(r["profile"], r["metric"], r["ceiling"]) for r in failed],
                         [("heavy", "stage_p95_ns", 500_000)])

    def test_k4_requires_wait_increase_in_every_block(self):
        runs = {}
        for repetition in range(1, 4):
            runs["heavy", repetition, 0] = dict(stage_p99_ns=5_000_000, tail_runnable_ns=100_000)
            runs["heavy", repetition, 4] = dict(stage_p99_ns=6_000_000,
                tail_runnable_ns=100_000 if repetition == 2 else 400_000)
            runs["heavy", repetition, 8] = dict(stage_p99_ns=7_000_000, tail_runnable_ns=700_000)
        self.assertEqual([row["passed"] for row in compare_k4(runs)], [False, True])
