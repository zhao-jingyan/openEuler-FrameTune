"""各实验入口共用的路径、进程和 Xvfb 生命周期。"""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import time


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "configs/boot-setup-manifest.json"
CONFIG = ROOT / "configs/e1-heavy.json"
DEMO = ROOT / "build/root/demo/frametune-demo"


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
