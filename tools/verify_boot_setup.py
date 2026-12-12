#!/usr/bin/env python3
"""在 VM 内验证当前启动内核是否与 canonical setup 完全匹配。"""

import argparse
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path


CONFIG_LINE = re.compile(r"^(CONFIG_[A-Za-z0-9_]+)=(.*)$")


def sha256_file(path):
    """计算文件摘要，避免只依赖文件名判断内核身份。"""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_config(path):
    """读取 /boot/config 文件，并把未设置的 CONFIG 统一成 n。"""
    values = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("# ") and line.endswith(" is not set"):
            values[line[2:-len(" is not set")] ] = "n"
            continue
        match = CONFIG_LINE.match(line)
        if match:
            values[match.group(1)] = match.group(2)
    return values


def command(*args):
    """执行只读命令；失败时保留 stderr，便于写入证据。"""
    try:
        result = subprocess.run(args, check=False, capture_output=True, text=True)
    except OSError as error:
        return {"returncode": None, "stdout": "", "stderr": str(error)}
    return {
        "returncode": result.returncode,
        "stdout": result.stdout.strip(),
        "stderr": result.stderr.strip(),
    }


def verify(manifest, setup_id):
    """比较当前运行内核、/boot/config 和目标 setup 的期望值。"""
    setup = manifest["setups"].get(setup_id)
    if setup is None:
        raise ValueError(f"manifest 中不存在 setup：{setup_id}")

    release = platform.release()
    config_path = Path(f"/boot/config-{release}")
    failures = []
    if release != setup["kernel_release"]:
        failures.append(f"kernel release 不匹配：实际 {release}，期望 {setup['kernel_release']}")
    if not config_path.is_file():
        failures.append(f"缺少启动配置：{config_path}")
        config_values = {}
        config_sha256 = None
    else:
        config_values = read_config(config_path)
        config_sha256 = sha256_file(config_path)
        expected_sha256 = setup.get("config_sha256")
        if expected_sha256 and config_sha256 != expected_sha256:
            failures.append(
                f"config sha256 不匹配：实际 {config_sha256}，期望 {expected_sha256}"
            )

    config_checks = {}
    for key, expected in setup["expected_config"].items():
        actual = config_values.get(key, "n")
        config_checks[key] = {"expected": expected, "actual": actual}
        if actual != expected:
            failures.append(f"{key} 不匹配：实际 {actual}，期望 {expected}")

    return {
        "verification_version": "frame-tune-boot-verify-v1",
        "setup_id": setup_id,
        "expected": {
            "kernel_release": setup["kernel_release"],
            "menuentry_title": setup["menuentry_title"],
            "menuentry_id": setup["menuentry_id"],
        },
        "actual": {
            "kernel_release": release,
            "config_path": str(config_path),
            "config_sha256": config_sha256,
            "hostname": platform.node(),
            "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        },
        "config_checks": config_checks,
        "passed": not failures,
        "failures": failures,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--setup-id", required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)

    if platform.system() != "Linux":
        parser.error("该验证必须在目标 Linux VM 内运行")
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    result = verify(manifest, args.setup_id)
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        if args.output.exists():
            parser.error(f"拒绝覆盖已有证据：{args.output}")
        args.output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
