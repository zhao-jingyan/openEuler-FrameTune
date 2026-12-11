"""只使用本机临时目录和 runner 替身验证批次编排。"""

import fcntl
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
import tempfile
import unittest
from pathlib import Path

from tools.validate_run import _check_schema

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "experiments/batches/run_p1.py"
SCHEMA = json.loads((ROOT / "schemas/contract-v1.schema.json").read_text())

FAKE_RUNNER = '''
import argparse, json, os, signal, sys, time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--config", type=Path, required=True)
parser.add_argument("--output-root", type=Path, required=True)
parser.add_argument("--collector-sudo", action="store_true")
parser.add_argument("--demo-bin", type=Path)
args = parser.parse_args()
assert args.collector_sudo
config = json.loads(args.config.read_text())
assert config["measurement"]["start_at_ns"] is None
mode = os.environ.get("P1_TEST_RUNNER_MODE")
previous = list(args.output_root.glob(config["run_id"] + "-*"))
run_id = config["run_id"] + f"-{0x001122abcdef + len(previous):012x}"
folder = args.output_root / run_id
folder.mkdir()
config["run_id"] = run_id
(folder / "config.json").write_text(json.dumps(config))
loss = dict.fromkeys(("app", "scheduler", "control", "background"), 0)
if mode == "loss" and config["capture"]["scheduler"]:
    loss["scheduler"] = 1
if mode == f"loss:{args.config.stem}":
    loss["scheduler"] = 1
status = dict(run_id=run_id, state="completed", issues=[], lost_events=loss)
(folder / "status.json").write_text(json.dumps(status))
if mode == "error":
    print("替身失败", file=sys.stderr)
    sys.exit(4)
if mode == "interrupt":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    (folder / "started").touch()
    while True:
        time.sleep(1)
print(folder)
'''


class P1Test(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()
        self.runner = self.work / "fake_runner.py"
        self.runner.write_text(FAKE_RUNNER, encoding="utf-8")
        self.batch = self.work / "batch"
        self.lock = self.work / "guest.lock"

    def command(self, phase, *extra):
        return [sys.executable, str(ENTRY), phase, "--output-root", str(self.batch), "--runner", str(self.runner),
                "--lock-file", str(self.lock), *extra]

    def run_plan(self, phase, *extra, mode="normal"):
        return subprocess.run(self.command(phase, *extra), capture_output=True, text=True, timeout=15,
                              env={**os.environ, "P1_TEST_RUNNER_MODE": mode})

    def read(self, name):
        return json.loads((self.batch / name).read_text())

    def journal(self):
        return [json.loads(line) for line in (self.batch / "runs.jsonl").read_text().splitlines()]

    def check_plan(self, phase, blocks, duration, *, profiles=("light", "heavy")):
        result = self.run_plan(phase, "--plan-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = self.read("plan.json")
        self.assertEqual(plan["phase"], phase)
        order = plan["order"]
        self.assertEqual(
            [(row["seq"], row["profile"], row["block"], row["position"], row["scheduler"], row["workers"])
             for row in order],
            [(seq, *row) for seq, row in enumerate(
                ((profile, block, position, capture, workers)
                 for profile in profiles for block, conditions in enumerate(blocks, 1)
                 for position, (capture, workers) in enumerate(conditions, 1)), 1)],
        )
        self.assertEqual(len({row["config_id"] for row in order}), len(order))
        for profile in profiles:
            baseline = json.loads((ROOT / "configs" / f"k0-{profile}.json").read_text())
            for block, expected in enumerate(blocks, 1):
                records = [row for row in order if row["profile"] == profile and row["block"] == block]
                for row in records:
                    config = self.read(row["config"])
                    errors = []
                    _check_schema(config, "config", SCHEMA, "config", errors)
                    self.assertEqual(errors, [])
                    self.assertEqual(config["run_id"], row["config_id"])
                    for key in ("workload", "execution", "strategy", "frozen"):
                        self.assertEqual(config[key], baseline[key])
                    self.assertEqual(config["measurement"], {"start_at_ns": None, "warmup_ns": 2_000_000_000,
                                                             "duration_ns": duration * 1_000_000_000})
                    self.assertEqual((config["capture"]["scheduler"], config["competition"]["workers"]),
                                     (row["scheduler"], row["workers"]))
                    self.assertEqual(config["competition"]["task_iterations"], baseline["competition"]["task_iterations"])
        self.assertEqual({p.name for p in self.batch.iterdir()}, {"plan.json", "configs"})
        self.assertFalse(self.lock.exists())

    def test_k3_plan(self):
        off, on = (False, 0), (True, 0)
        self.check_plan("k3", [[off, on], [on, off], [off, on]], 20)

    def test_k4_plan(self):
        self.check_plan("k4", [[(True, n) for n in block] for block in ((0, 4, 8), (4, 8, 0), (8, 0, 4))], 30)

    def test_k5_plan(self):
        self.check_plan("k5", [[(True, n) for n in block] for block in ((0, 4, 8), (4, 8, 0), (8, 0, 4))], 30,
                        profiles=("heavy",))

    def test_f0a_plan_rotates_frozen_strategies(self):
        result = self.run_plan("f0a", "--plan-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = self.read("plan.json")
        self.assertEqual(plan["phase"], "f0a")
        order = plan["order"]
        self.assertEqual([(row["block"], row["position"], row["condition"]) for row in order], [
            (1, 1, "default"), (1, 2, "gui"), (1, 3, "render"),
            (2, 1, "gui"), (2, 2, "render"), (2, 3, "default"),
            (3, 1, "render"), (3, 2, "default"), (3, 3, "gui"),
        ])
        baseline = json.loads((ROOT / "configs/k0-heavy.json").read_text())
        strategies = {
            "default": {"kind": "default", "target_roles": ["gui", "render"], "target_nice": None},
            "gui": {"kind": "fixed", "target_roles": ["gui"], "target_nice": -5},
            "render": {"kind": "fixed", "target_roles": ["render"], "target_nice": -5},
        }
        for seq, row in enumerate(order, 1):
            with self.subTest(seq=seq):
                self.assertEqual((row["seq"], row["profile"], row["scheduler"], row["workers"]),
                                 (seq, "heavy", True, 4))
                config_id = f"f0a-heavy-{row['block']}-{row['condition']}"
                self.assertEqual(row["config_id"], config_id)
                config = self.read(f"configs/{config_id}.json")
                self.assertEqual(row["config"], f"configs/{config_id}.json")
                errors = []
                _check_schema(config, "config", SCHEMA, "config", errors)
                self.assertEqual(errors, [])
                self.assertEqual(config["run_id"], config_id)
                for key in ("workload", "execution"):
                    self.assertEqual(config[key], baseline[key])
                self.assertEqual(config["competition"], dict(baseline["competition"], workers=4))
                self.assertEqual(config["capture"], {"scheduler": True})
                self.assertEqual(config["measurement"], {"start_at_ns": None, "warmup_ns": 2_000_000_000,
                                                         "duration_ns": 30_000_000_000})
                self.assertEqual(config["frozen"], {"workload": True, "targets": True, "protocol": True})
                strategy = strategies[row["condition"]]
                self.assertEqual(config["strategy"], strategy)
                for key in ("target_roles", "target_nice"):
                    self.assertEqual(row[key], strategy[key])
        self.assertEqual({p.name for p in self.batch.iterdir()}, {"plan.json", "configs"})
        self.assertFalse(self.lock.exists())

    def test_f0a_requires_passed_k5_report_with_four_workers(self):
        result = self.run_plan("f0a")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--k5-passed", result.stderr)
        report = self.work / "k5-result.json"
        approved = {"phase": "k5", "passed": True, "selected_workers": 4}
        for invalid in ({"phase": "k4"}, {"passed": False}, {"passed": None}, {"selected_workers": 8}):
            with self.subTest(invalid=invalid):
                report.write_text(json.dumps(approved | invalid))
                result = self.run_plan("f0a", "--k5-passed", str(report))
                self.assertEqual(result.returncode, 2)
                self.assertIn("不能启动 F0a", result.stderr)
        self.assertFalse(self.batch.exists())
        self.assertFalse(self.lock.exists())

    def test_f0a_resume_keeps_original_k5_report_and_failed_run(self):
        report = self.work / "k5-result.json"
        content = json.dumps({"phase": "k5", "passed": True, "selected_workers": 4, "issues": []})
        report.write_text(content)
        args = ("--k5-passed", str(report))
        result = self.run_plan("f0a", *args, mode="loss:f0a-heavy-1-gui")
        self.assertEqual(result.returncode, 5, result.stderr)
        before = self.journal()
        self.assertEqual([(row["seq"], row["state"]) for row in before[1::2]], [(1, "completed"), (2, "failed")])
        evidence = self.read("execution.json")["k5_pass_evidence"]
        self.assertEqual(evidence["path"], str(report))
        self.assertRegex(evidence["sha256"], r"^[0-9a-f]{64}$")

        report.write_text(content + "\n")
        result = self.run_plan("f0a", "--resume", *args)
        self.assertEqual(result.returncode, 2)
        self.assertIn("K5 结论", result.stderr)
        self.assertEqual(self.journal(), before)

        report.write_text(content)
        result = self.run_plan("f0a", "--resume", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        after = self.journal()
        self.assertEqual(after[:len(before)], before)
        completed = [row for row in after if row["state"] == "completed"]
        self.assertEqual([(row["seq"], row["attempt"]) for row in completed],
                         [(1, 1), (2, 2)] + [(seq, 1) for seq in range(3, 10)])
        self.assertNotEqual(before[-1]["run_id"], completed[1]["run_id"])
        self.assertTrue(Path(before[-1]["run_dir"]).is_dir())

    def test_f0b_plan_freezes_seed_and_balances_positions(self):
        result = self.run_plan("f0b", "--plan-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = self.read("plan.json")
        self.assertEqual((plan["phase"], plan["seed"], plan["blocks"], plan["default_nice"]),
                         ("f0b", 2026121102, 5, 0))
        self.assertEqual(len(set(plan["block_seeds"])), 5)
        order = plan["order"]
        names = ("default", "render-5", "render-10")
        expected_orders = [
            ("render-5", "render-10", "default"), names, ("render-5", "default", "render-10"),
            ("default", "render-10", "render-5"), ("render-10", "default", "render-5"),
        ]
        self.assertEqual([(row["block"], row["position"], row["condition"]) for row in order],
                         [(block, position, name) for block, block_order in enumerate(expected_orders, 1)
                          for position, name in enumerate(block_order, 1)])
        for position in range(3):
            self.assertEqual(sorted(sum(block[position] == name for block in expected_orders) for name in names),
                             [1, 2, 2])
        baseline = json.loads((ROOT / "configs/k0-heavy.json").read_text())
        default = baseline["strategy"]
        for seq, row in enumerate(order, 1):
            with self.subTest(seq=seq):
                self.assertEqual((row["seq"], row["profile"], row["scheduler"], row["workers"]),
                                 (seq, "heavy", True, 4))
                name = row["condition"]
                config_id = f"f0b-heavy-{row['block']}-{name}"
                self.assertEqual(row["config_id"], config_id)
                config = self.read(row["config"])
                self.assertEqual(config["workload"]["seed"], plan["block_seeds"][row["block"] - 1])
                nice = dict(zip(names, (None, -5, -10)))[name]
                strategy = default if nice is None else {"kind": "fixed", "target_roles": ["render"], "target_nice": nice}
                self.assertEqual((row["target_roles"], row["target_nice"]), (strategy["target_roles"], nice))
                self.assertEqual(config, dict(
                    baseline, run_id=config_id,
                    workload=dict(baseline["workload"], seed=plan["block_seeds"][row["block"] - 1]),
                    strategy=strategy, capture={"scheduler": True},
                    competition=dict(baseline["competition"], workers=4),
                    measurement={"start_at_ns": None, "warmup_ns": 2_000_000_000, "duration_ns": 30_000_000_000},
                    frozen={"workload": True, "targets": True, "protocol": True},
                ))
        self.assertEqual({p.name for p in self.batch.iterdir()}, {"plan.json", "configs"})
        self.assertFalse(self.lock.exists())

    def f0b_reports(self):
        k5 = self.work / "k5-result.json"
        k5.write_text(json.dumps({"phase": "k5", "passed": True, "selected_workers": 4, "issues": []}))
        f0a = self.work / "f0a-result.json"
        runs = {f"f0a-heavy-{block}-{name}-001122abcdef": {"block": block, "condition": name, "issues": []}
                for block in range(1, 4) for name in ("default", "gui", "render")}
        f0a.write_text(json.dumps({"phase": "f0a", "issues": [], "runs": runs,
                                  "comparison": [{"condition": "gui"}, {"condition": "render"}]}))
        return k5, f0a

    def test_f0b_requires_both_predecessor_reports(self):
        k5, f0a = self.f0b_reports()
        for phase, extra in (("k5", ("--f0a-report", str(f0a))), ("f0a", ("--k5-passed", str(k5)))):
            result = self.run_plan("f0b", *extra)
            self.assertEqual(result.returncode, 2)
            self.assertIn("--k5-passed" if phase == "k5" else "--f0a-report", result.stderr)

        args = ("--k5-passed", str(k5), "--f0a-report", str(f0a))
        approved = json.loads(f0a.read_text())
        for invalid in ({"phase": "k5"}, {"issues": ["采集丢失"]}, {"runs": {}}, {"comparison": []}):
            with self.subTest(invalid=invalid):
                f0a.write_text(json.dumps(approved | invalid))
                result = self.run_plan("f0b", *args)
                self.assertEqual(result.returncode, 2)
                self.assertIn("F0a 报告", result.stderr)
        f0a.write_text(json.dumps(approved))
        k5.write_text(json.dumps({"phase": "k5", "passed": True, "selected_workers": 8}))
        result = self.run_plan("f0b", *args)
        self.assertEqual(result.returncode, 2)
        self.assertIn("未选定 4 worker", result.stderr)
        self.assertFalse(self.batch.exists())
        self.assertFalse(self.lock.exists())

    def test_f0b_resume_checks_both_report_hashes_and_retries_failed_round(self):
        k5, f0a = self.f0b_reports()
        args = ("--k5-passed", str(k5), "--f0a-report", str(f0a))
        result = self.run_plan("f0b", *args, mode="loss:f0b-heavy-1-render-10")
        self.assertEqual(result.returncode, 5, result.stderr)
        before = self.journal()
        self.assertEqual([(row["seq"], row["state"]) for row in before[1::2]], [(1, "completed"), (2, "failed")])
        receipt = self.read("execution.json")
        for key, path in (("k5_pass_evidence", k5), ("f0a_report_evidence", f0a)):
            with self.subTest(report=key):
                content = path.read_bytes()
                self.assertEqual(receipt[key], {"path": str(path), "sha256": hashlib.sha256(content).hexdigest()})
                path.write_bytes(content + b"\n")
                result = self.run_plan("f0b", "--resume", *args)
                self.assertEqual(result.returncode, 2)
                self.assertIn("K5 结论和 F0a 报告", result.stderr)
                self.assertEqual(self.journal(), before)
                path.write_bytes(content)
        result = self.run_plan("f0b", "--resume", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        after = self.journal()
        self.assertEqual(after[:len(before)], before)
        completed = [row for row in after if row["state"] == "completed"]
        self.assertEqual([(row["seq"], row["attempt"]) for row in completed],
                         [(1, 1), (2, 2)] + [(seq, 1) for seq in range(3, 16)])
        self.assertTrue(Path(before[-1]["run_dir"]).is_dir())

    def test_executes_generated_k3_plan_and_records_actual_ids(self):
        self.assertEqual(self.run_plan("k3", "--plan-only").returncode, 0)
        result = self.run_plan("k3")
        self.assertEqual(result.returncode, 0, result.stderr)
        events = self.journal()
        self.assertEqual([row["state"] for row in events], ["started", "completed"] * 12)
        for planned, observed in zip(self.read("plan.json")["order"], events[1::2]):
            self.assertEqual(observed["seq"], planned["seq"])
            self.assertEqual(observed["run_id"], f"{planned['config_id']}-001122abcdef")
            self.assertTrue(Path(observed["run_dir"]).is_dir())
        self.assertEqual(self.run_plan("k3").returncode, 2)
        self.assertEqual(self.journal(), events)

    def test_k4_requires_operator_evidence_only_when_executing(self):
        self.assertEqual(self.run_plan("k4", "--plan-only").returncode, 0)
        blocked = self.run_plan("k4")
        self.assertEqual(blocked.returncode, 2)
        self.assertFalse((self.batch / "runs.jsonl").exists())
        report = self.work / "k3-result.json"
        report.write_text(json.dumps({"phase": "k3", "passed": False}))
        self.assertEqual(self.run_plan("k4", "--k3-passed", str(report)).returncode, 2)
        report.write_text(json.dumps({"phase": "k3", "passed": True}))
        result = self.run_plan("k4", "--k3-passed", str(report))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.journal()), 36)
        evidence = self.read("execution.json")["k3_pass_evidence"]
        self.assertEqual(evidence["path"], str(report))
        self.assertRegex(evidence["sha256"], r"^[0-9a-f]{64}$")

    def test_k5_requires_k3_evidence_and_resumes_failed_round(self):
        self.assertEqual(self.run_plan("k5", "--plan-only").returncode, 0)
        self.assertEqual(self.run_plan("k5").returncode, 2)
        self.assertFalse((self.batch / "runs.jsonl").exists())
        report = self.work / "k3-result.json"
        report.write_text(json.dumps({"phase": "k3", "passed": False}))
        self.assertEqual(self.run_plan("k5", "--k3-passed", str(report)).returncode, 2)
        self.assertFalse((self.batch / "runs.jsonl").exists())
        report.write_text(json.dumps({"phase": "k3", "passed": True}))
        args = ("--k3-passed", str(report))
        self.assertEqual(self.run_plan("k5", *args, mode="loss:k5-heavy-1-w4").returncode, 5)
        before = self.journal()
        self.assertEqual([(row["seq"], row["state"]) for row in before[1::2]], [(1, "completed"), (2, "failed")])
        self.assertIn("丢失", before[-1]["reason"])

        result = self.run_plan("k5", *args, "--resume")
        self.assertEqual(result.returncode, 0, result.stderr)
        after = self.journal()
        self.assertEqual(after[:len(before)], before)
        completed = [row for row in after if row["state"] == "completed"]
        self.assertEqual([(row["seq"], row["attempt"]) for row in completed],
                         [(1, 1), (2, 2)] + [(seq, 1) for seq in range(3, 10)])
        self.assertNotEqual(before[-1]["run_id"], completed[1]["run_id"])
        self.assertTrue(Path(before[-1]["run_dir"]).is_dir())
        self.assertTrue((self.batch / "logs/02-k5-heavy-1-w4-try1.stderr.log").is_file())

    def test_lock_contention_keeps_plan_without_starting_runner(self):
        with self.lock.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.run_plan("k3")
        self.assertEqual(result.returncode, 2)
        self.assertIn("已被占用", result.stderr)
        self.assertTrue((self.batch / "plan.json").is_file())
        self.assertFalse((self.batch / "runs").exists())

    def test_nonzero_exit_preserves_partial_run_and_stops(self):
        result = self.run_plan("k3", mode="error")
        self.assertEqual(result.returncode, 5)
        started, failure = self.journal()
        self.assertEqual((started["seq"], failure["seq"], failure["state"], failure["runner_exit_code"]),
                         (1, 1, "failed", 4))
        self.assertEqual(failure["run_id"], "k3-light-1-off-001122abcdef")
        self.assertTrue(Path(failure["run_dir"]).is_dir())
        self.assertIn("替身失败", next((self.batch / "logs").glob("*.stderr.log")).read_text())

    def test_reported_loss_stops_the_batch_without_discarding_runs(self):
        result = self.run_plan("k3", mode="loss")
        self.assertEqual(result.returncode, 5)
        self.assertEqual([event["state"] for event in self.journal()], ["started", "completed", "started", "failed"])
        self.assertIn("丢失", self.journal()[-1]["reason"])

    def test_frozen_plan_rejects_changed_config(self):
        self.assertEqual(self.run_plan("k3", "--plan-only").returncode, 0)
        path = self.read("plan.json")["order"][0]["config"]
        config = self.read(path)
        config["workload"]["seed"] += 1
        (self.batch / path).write_text(json.dumps(config))
        result = self.run_plan("k3")
        self.assertEqual(result.returncode, 2)
        self.assertIn("不一致", result.stderr)
        self.assertFalse(self.lock.exists())

    def test_resume_repeats_failed_round_and_keeps_both_run_ids(self):
        self.assertEqual(self.run_plan("k3", mode="loss").returncode, 5)
        result = self.run_plan("k3", "--resume")
        self.assertEqual(result.returncode, 0, result.stderr)
        events = [r for r in self.journal() if r["state"] != "started"]
        self.assertEqual([(r["seq"], r["attempt"], r["state"]) for r in events[:4]],
                         [(1, 1, "completed"), (2, 1, "failed"), (2, 2, "completed"), (3, 1, "completed")])
        self.assertEqual(events[-1]["seq"], 12)
        self.assertNotEqual(events[1]["run_id"], events[2]["run_id"])
        self.assertTrue(all(Path(event["run_dir"]).is_dir() for event in events))

    def test_sigterm_is_forwarded_and_run_id_is_preserved(self):
        with subprocess.Popen(self.command("k3"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              env={**os.environ, "P1_TEST_RUNNER_MODE": "interrupt"}) as process:
            try:
                deadline = time.monotonic() + 5
                while not list(self.batch.glob("runs/*/started")) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(list(self.batch.glob("runs/*/started")))
                process.send_signal(signal.SIGTERM)
                _, stderr = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 143, stderr)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)
        started, failure = self.journal()
        self.assertEqual((started["state"], failure["state"], failure["runner_exit_code"]),
                         ("started", "failed", 143))
        self.assertEqual(failure["run_id"], "k3-light-1-off-001122abcdef")
        with self.lock.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
