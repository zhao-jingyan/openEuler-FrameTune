"""只使用本机临时目录和 runner 替身验证 P1 编排。"""

import fcntl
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
ENTRY = ROOT / "tools/run_p1.py"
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

    def check_plan(self, phase, blocks, duration):
        result = self.run_plan(phase, "--plan-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        order = self.read("plan.json")["order"]
        self.assertEqual(len(order), 2 * sum(map(len, blocks)))
        self.assertEqual([row["seq"] for row in order], list(range(1, len(order) + 1)))
        self.assertEqual(len({row["config_id"] for row in order}), len(order))
        for profile in ("light", "heavy"):
            baseline = json.loads((ROOT / "configs" / f"k0-{profile}.json").read_text())
            for block, expected in enumerate(blocks, 1):
                records = [row for row in order if row["profile"] == profile and row["block"] == block]
                self.assertEqual([(row["scheduler"], row["workers"]) for row in records], expected)
                self.assertEqual([row["position"] for row in records], list(range(1, len(expected) + 1)))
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
