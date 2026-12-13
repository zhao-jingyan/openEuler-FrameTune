#!/usr/bin/env python3
"""只读采集 E0 环境事实；不挂载 tracefs、不调整 nice、不宣称环境已验收。"""

import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def command(*args):
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=10)
        return {"returncode": result.returncode, "stdout": result.stdout.strip(), "stderr": result.stderr.strip()}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"returncode": None, "stdout": "", "stderr": str(error)}


def probe():
    release = {}
    for line in (read("/etc/os-release") or "").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            release[key] = value.strip('"')
    return {
        "probe_version": "1.0.0",
        "os_release": release,
        "kernel_release": platform.release(),
        "architecture": platform.machine(),
        "page_size": os.sysconf("SC_PAGE_SIZE"),
        "clk_tck": os.sysconf("SC_CLK_TCK"),
        "boot_id": read("/proc/sys/kernel/random/boot_id"),
        "effective_cpus": sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        "loaded_modules": sorted(
            line.split()[0] for line in (read("/proc/modules") or "").splitlines() if line.split()
        ),
        "cgroup": read("/proc/self/cgroup"),
        "autogroup": read("/proc/self/autogroup"),
        "capabilities": [line for line in (read("/proc/self/status") or "").splitlines() if line.startswith("Cap")],
        "session": {name: os.environ.get(name) for name in ("XDG_SESSION_TYPE", "DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR")},
        "tools": {tool: shutil.which(tool) for tool in ("cmake", "c++", "qmake6", "qmake-qt6", "Xvfb")},
        "qt_packages": command("rpm", "-q", "qt6-qtbase", "qt6-qtbase-gui", "qt6-qtbase-devel", "qt6-qtdeclarative", "qt6-qtdeclarative-devel"),
        "virtualization": command("systemd-detect-virt"),
        "verification": {"qt_graphics": "unverified"},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="保存 JSON；省略则输出到 stdout")
    args = parser.parse_args()
    if platform.system() != "Linux":
        parser.exit(3, "E0 环境检测需在 Linux 目标机运行。\n")
    text = json.dumps(probe(), ensure_ascii=False, indent=2) + "\n"
    if args.output:
        if args.output.exists():
            parser.exit(2, "拒绝覆盖已有检测记录。\n")
        args.output.write_text(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
