#!/usr/bin/env python3
"""验收当前 kernel setup 并执行固定的 Phase A 帧级矩阵。"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import platform
import shutil
import re
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "configs/boot-setup-manifest.json"
CONFIG = ROOT / "configs/e1-heavy.json"
DEMO = ROOT / "build/root/demo/frametune-demo"
REPETITIONS = 9
SCENARIOS = ("no-background", "continuous-4", "burst-sync")
RTG_SETUPS = {"S3-frame-rtg", "S4-frame-rtg-limit"}
SUPPORTED_SETUPS = {
    "S0-matched", "S1-walt", "S2-rtg-core", *RTG_SETUPS,
}


def 摘要(path):
    """计算文件 SHA-256。"""
    sha = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def 运行(command, cwd=ROOT):
    """运行命令并保留输出，失败时抛出可读错误。"""
    result = subprocess.run(command, cwd=cwd, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(
            f"命令失败（{result.returncode}）：{' '.join(map(str, command))}\n"
            f"{result.stdout}\n{result.stderr}"
        )
    return result.stdout


def 启动显示(output):
    """为本批次启动独占的 Xvfb；发现残留 socket 时停止，避免复用旧会话。"""
    socket_path = Path("/tmp/.X11-unix/X99")
    if socket_path.exists():
        raise RuntimeError("检测到遗留的 Xvfb :99 socket；请还原 VM baseline 后重试")
    binary = shutil.which("Xvfb")
    if not binary:
        raise RuntimeError("缺少 Xvfb")
    log_path = output / "xvfb.log"
    log = log_path.open("wb")
    process = subprocess.Popen(
        [binary, ":99", "-screen", "0", "1024x768x24", "-nolisten", "tcp"],
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    log.close()
    os.environ["DISPLAY"] = ":99"
    os.environ["QT_QPA_PLATFORM"] = "xcb"
    for _ in range(100):
        if socket_path.exists():
            return process
        if process.poll() is not None:
            raise RuntimeError(f"Xvfb 启动失败，详见 {log_path}")
        time.sleep(0.1)
    process.terminate()
    process.wait(timeout=5)
    raise RuntimeError(f"等待 Xvfb :99 超时，详见 {log_path}")


def 停止显示(process):
    """结束本批次启动的 Xvfb，避免状态泄漏到下一个实验。"""
    if process is None:
        return process
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    return process.returncode


def 主程序():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--vm-baseline-id", required=True)
    parser.add_argument("--vm-uuid", required=True)
    parser.add_argument("--source-bundle", type=Path, required=True)
    args = parser.parse_args()

    if platform.system() != "Linux":
        parser.error("必须在目标 Linux VM 内执行")
    if not args.source_bundle.is_file():
        parser.error("找不到源码包，无法确认实验输入身份")
    if args.output.exists():
        parser.error(f"拒绝覆盖已有实验目录：{args.output}")
    if not CONFIG.is_file() or not DEMO.is_file():
        parser.error("缺少冻结配置或 demo；先部署同一源码包并完成构建")

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    setup = manifest["setups"].get(args.setup_id)
    if args.setup_id not in SUPPORTED_SETUPS:
        parser.error(f"setup 不属于冻结的 setup 梯：{args.setup_id}")
    if setup is None:
        parser.error(f"setup manifest 中不存在：{args.setup_id}")
    if setup.get("status") == "rebuild_required" or not setup.get("config_sha256"):
        parser.error(f"setup 未验收或缺少 config 摘要，禁止实验：{args.setup_id}")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.mkdir()
    verification = args.output / "boot-verification.json"
    environment = args.output / "environment.json"
    run_manifest = args.output / "run-manifest.json"
    conditions = ["default", "controlled"] if args.setup_id in RTG_SETUPS else ["default"]
    record = {
        "manifest_version": "frametune-phase-a-run-v1",
        "status": "running",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "setup_id": args.setup_id,
        "policy_conditions": conditions,
        "scenarios": list(SCENARIOS),
        "repetitions_per_cell": REPETITIONS,
        "vm_baseline_id": args.vm_baseline_id,
        "vm_uuid": args.vm_uuid,
        "source_bundle": str(args.source_bundle.resolve()),
        "source_bundle_sha256": 摘要(args.source_bundle),
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "kernel_release": platform.release(),
        "config_sha256": 摘要(Path(f"/boot/config-{platform.release()}")),
        "experiment_config_sha256": 摘要(CONFIG),
        "demo_sha256": 摘要(DEMO),
    }
    run_manifest.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    display_process = None
    try:
        display_process = 启动显示(args.output)
        record["display"] = ":99"
        record["xvfb_pid"] = display_process.pid
        运行([
            sys.executable, str(ROOT / "tools/verify_boot_setup.py"),
            "--manifest", str(MANIFEST), "--setup-id", args.setup_id,
            "--output", str(verification),
        ])
        运行([
            sys.executable, str(ROOT / "tools/probe_environment.py"),
            "--output", str(environment),
        ])
        matrix = args.output / "matrix"
        command = [
            sys.executable, "-m", "experiments.mechanism.matrix",
            "--config", str(CONFIG), "--output", str(matrix),
            "--demo-bin", str(DEMO), "--setup-id", args.setup_id,
            "--phase-id", "phase-a", "--foreground-id", "F2-steady-heavy",
            "--repetitions", str(REPETITIONS), "--duration-ms", "3000",
            "--conditions", *conditions,
        ]
        for scenario in SCENARIOS:
            command.extend(("--scenario", scenario))
        运行(command)
        record["boot_verification_sha256"] = 摘要(verification)
        record["environment_sha256"] = 摘要(environment)
        record["matrix_sha256"] = 摘要(matrix / "matrix.json")
        record["status"] = "completed"
    except Exception as error:
        record["status"] = "failed"
        record["failure"] = str(error)
        raise
    finally:
        record["xvfb_exit_code"] = 停止显示(display_process)
        run_manifest.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")

    print(run_manifest)
    return 0


if __name__ == "__main__":
    raise SystemExit(主程序())
