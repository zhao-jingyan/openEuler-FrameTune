"""运行 UI 帧级 RTG 测试矩阵。"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import platform
from pathlib import Path
import subprocess
import sys

from experiments.protocol import BACKGROUNDS, FOREGROUNDS, PHASES, SETUPS

ROOT = Path(__file__).resolve().parents[2]

SCENARIOS = {
    "no-background": BACKGROUNDS["B0-none"],
    "continuous-1": BACKGROUNDS["B1-continuous-1"],
    "continuous-2": BACKGROUNDS["B2-continuous-2"],
    "continuous-4": BACKGROUNDS["B3-continuous-4"],
    "burst-sync": BACKGROUNDS["B4-burst-sync-2"],
    "burst-stagger": BACKGROUNDS["B5-burst-stagger-2"],
}

SCENARIO_IDS = {
    "no-background": "B0-none",
    "continuous-1": "B1-continuous-1",
    "continuous-2": "B2-continuous-2",
    "continuous-4": "B3-continuous-4",
    "burst-sync": "B4-burst-sync-2",
    "burst-stagger": "B5-burst-stagger-2",
}


def sha256_file(path):
    """计算输入文件摘要，确保结果可以追溯到具体构建产物。"""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_provenance():
    """记录源码 Git 状态；VM 的无 Git 目录由源码包摘要替代。"""
    try:
        revision = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, check=True,
            capture_output=True, text=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "status", "--porcelain=v1"], cwd=ROOT, check=True,
            capture_output=True, text=True,
        ).stdout.splitlines()
    except (OSError, subprocess.CalledProcessError):
        return {"repository": str(ROOT), "git_available": False}
    return {
        "repository": str(ROOT),
        "git_available": True,
        "revision": revision,
        "dirty": bool(status),
        "status": status,
    }


def write_manifest(args, output, selected):
    """在任何子运行开始前冻结本轮输入和宿主环境。"""
    manifest = {
        "manifest_version": "frame-tune-experiment-v1",
        "status": "running",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "command": [str(item) for item in sys.argv],
        "source": git_provenance(),
        "host": {
            "hostname": platform.node(),
            "platform": platform.platform(),
            "kernel": platform.release(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "display": os.environ.get("DISPLAY"),
        },
        "inputs": {
            "config": str(args.config.resolve()),
            "config_sha256": sha256_file(args.config),
            "demo_bin": str(args.demo_bin.resolve()),
            "demo_bin_sha256": sha256_file(args.demo_bin),
            "setup_id": args.setup_id,
            "phase_id": args.phase_id,
            "foreground_id": args.foreground_id,
            "scenarios": selected,
            "conditions": list(args.conditions),
            "repetitions": args.repetitions,
            "duration_ms": args.duration_ms,
        },
        "execution": {
            "condition_order": (
                "normal order on odd repetitions; reversed order on even repetitions"
            ),
            "output_directory": str(output.resolve()),
        },
    }
    path = output / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def finish_manifest(path, status, error=None):
    """标记矩阵完整结束或失败，避免把半成品误当成正式结果。"""
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["status"] = status
    if error:
        manifest["error"] = error
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--demo-bin", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--duration-ms", type=int, default=3000)
    parser.add_argument("--scenario", action="append", choices=tuple(SCENARIOS))
    parser.add_argument("--setup-id", choices=tuple(SETUPS), default="S4-frame-rtg-limit")
    parser.add_argument("--phase-id", choices=tuple(PHASES), default="phase-a")
    parser.add_argument("--foreground-id", choices=tuple(FOREGROUNDS),
                        default="F2-steady-heavy")
    parser.add_argument("--conditions", nargs="+", choices=("default", "controlled"),
                        default=("default", "controlled"))
    args = parser.parse_args(argv)
    if args.output.exists():
        print(f"输出目录已存在：{args.output}", file=sys.stderr)
        return 2
    args.output.mkdir(parents=True)
    selected = args.scenario or list(SCENARIOS)
    manifest_path = write_manifest(args, args.output, selected)
    reports = {}
    try:
        for name in selected:
            scenario = SCENARIOS[name]
            scenario_output = args.output / name
            command = [
                sys.executable, "-m", "experiments.mechanism.compare",
                "--config", str(args.config),
                "--output", str(scenario_output),
                "--demo-bin", str(args.demo_bin),
                "--repetitions", str(args.repetitions),
                "--workers", str(scenario["workers"]),
                "--background-mode", scenario["mode"],
                "--burst-work-ms", str(scenario["burst_work_ms"]),
                "--burst-idle-ms", str(scenario["burst_idle_ms"]),
                "--phase-stride-ms", str(scenario["phase_stride_ms"]),
                "--duration-ms", str(args.duration_ms),
                "--setup-id", args.setup_id,
                "--phase-id", args.phase_id,
                "--foreground-id", args.foreground_id,
                "--background-id", SCENARIO_IDS[name],
                "--conditions", *args.conditions,
            ]
            print(f"运行场景 {name}", file=sys.stderr, flush=True)
            result = subprocess.run(command, cwd=ROOT)
            if result.returncode:
                finish_manifest(manifest_path, "failed", f"场景 {name} 返回 {result.returncode}")
                return result.returncode
            reports[name] = json.loads((scenario_output / "comparison.json").read_text(
                encoding="utf-8"))
    except Exception as error:
        finish_manifest(manifest_path, "failed", str(error))
        raise
    path = args.output / "matrix.json"
    path.write_text(json.dumps(reports, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    finish_manifest(manifest_path, "completed")
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
