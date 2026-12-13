"""验证 runner 遇到坏协议或中断时会回收 worker 并留下可读状态。"""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from tools.validate_run import validate_run

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform == "linux", "需要 Linux CPU 亲和性和进程行为")
class RunnerFailures(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name)
        config = json.loads((ROOT / "configs/e1-light.json").read_text())
        config["execution"]["cpus"] = [min(os.sched_getaffinity(0))]
        self.config = path / "config.json"
        self.config.write_text(json.dumps(config))
        self.output = path / "runs"
        self.worker = path / "worker"
        self.command = [sys.executable, "-m", "runner", "--config", self.config, "--output-root", self.output,
                        "--demo-bin", self.worker]

    def make_worker(self, body):
        self.worker.write_text(f"#!{sys.executable}\n{body}")
        self.worker.chmod(0o700)

    def check_status(self, state):
        (run,) = self.output.iterdir()
        status = json.loads((run / "status.json").read_text())
        self.assertEqual(status["state"], state, status)
        self.assertEqual(status["exit_codes"]["demo"], -signal.SIGTERM)
        self.assertIsNone(status["started_ns"])
        self.assertEqual(validate_run(run), [])
        return run, status

    def test_malformed_handshake_is_preserved_outside_lifecycle(self):
        self.make_worker("import time\nprint('坏消息', flush=True)\ntime.sleep(30)\n")
        result = subprocess.run(self.command, cwd=ROOT, capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 5, result.stderr)
        run, _ = self.check_status("failed")
        self.assertEqual((run / "lifecycle.jsonl").read_text(), "")
        self.assertEqual((run / "logs/demo.stdout.log").read_text(), "坏消息\n")

    def test_sigterm_during_handshake_reaps_worker(self):
        self.make_worker("import sys, time\nfrom pathlib import Path\n"
                         "Path(sys.argv[2], 'worker-started').touch()\ntime.sleep(30)\n")
        with subprocess.Popen(self.command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True) as process:
            try:
                deadline = time.monotonic() + 8
                while not list(self.output.glob("*/worker-started")) and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(list(self.output.glob("*/worker-started")))
                process.terminate()
                _, stderr = process.communicate(timeout=8)
                self.assertEqual(process.returncode, 143, stderr)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=8)
        self.check_status("interrupted")

    def test_demo_arguments_are_forwarded_before_run_directory(self):
        self.make_worker(
            "import json, sys\n"
            "from pathlib import Path\n"
            "folder = Path(sys.argv[sys.argv.index('--run-dir') + 1])\n"
            "Path(folder, 'demo-args.json').write_text(json.dumps(sys.argv[1:]))\n"
            "print('坏消息', flush=True)\n"
        )
        command = [*self.command, "--demo-arg=--rtg-profile"]
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 5, result.stderr)
        run, _ = self.check_status("failed")
        arguments = json.loads((run / "demo-args.json").read_text())
        self.assertEqual(arguments[:1], ["--rtg-profile"])
        self.assertEqual(arguments[1], "--run-dir")


if __name__ == "__main__":
    unittest.main()
