#!/usr/bin/env python3
"""从 clean Git tree 生成可部署到实验 VM 的源码包和来源清单。"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def run_git(*args):
    """执行只读 Git 命令，并把失败转换为用户可读错误。"""
    try:
        return subprocess.run(
            ["git", *args], cwd=ROOT, check=True,
            capture_output=True, text=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        raise RuntimeError(f"Git 命令失败：git {' '.join(args)}") from error


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", default="HEAD", help="要打包的 Git revision")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "artifacts" / "experiment-bundles")
    args = parser.parse_args(argv)

    status = run_git("status", "--porcelain=v1").splitlines()
    if status:
        print("工作区不是 clean，拒绝生成实验包：", file=sys.stderr)
        print("\n".join(status), file=sys.stderr)
        return 2

    revision = run_git("rev-parse", "--verify", args.revision).strip()
    short_revision = revision[:12]
    args.output_dir.mkdir(parents=True, exist_ok=True)
    archive = args.output_dir / f"frametune-experiment-{short_revision}.tar.gz"
    manifest = args.output_dir / f"frametune-experiment-{short_revision}.json"
    if archive.exists() or manifest.exists():
        print(f"输出已存在，拒绝覆盖：{archive} 或 {manifest}", file=sys.stderr)
        return 2

    # gzip -n 清除时间戳，保证同一 revision 的归档字节可重复。
    archive_cmd = ["git", "archive", "--format=tar", f"--prefix=FrameTune-{short_revision}/", revision]
    tar = subprocess.run(archive_cmd, cwd=ROOT, check=True, capture_output=True).stdout
    gzip = subprocess.run(["gzip", "-n"], input=tar, check=True, capture_output=True).stdout
    archive.write_bytes(gzip)
    manifest.write_text(json.dumps({
        "manifest_version": "frame-tune-source-bundle-v1",
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "revision": revision,
        "archive": archive.name,
        "archive_sha256": sha256(archive),
        "repository": str(ROOT),
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "archive": str(archive),
        "manifest": str(manifest),
        "revision": revision,
        "archive_sha256": sha256(archive),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
