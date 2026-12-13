#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR=${1:-/home/frametune/openeuler-kernel-rtg}
BASE_REV=5078a3a23a1e1825ec136485173ec98668cdd640
PATCH_FILE="$(cd "$(dirname "$0")/../.." && pwd)/kernel/rtg/patches/openEuler-frame-rtg.patch"
REMOTE=https://gitee.com/openeuler/kernel.git

if [[ ! -d "$SOURCE_DIR/.git" ]]; then
  git clone --filter=blob:none --no-checkout "$REMOTE" "$SOURCE_DIR"
fi

CURRENT_REV=$(git -C "$SOURCE_DIR" rev-parse HEAD)
if [[ "$CURRENT_REV" != "$BASE_REV" ]]; then
  echo "内核源码 revision 不匹配：$CURRENT_REV" >&2
  exit 2
fi

if [[ -f "$SOURCE_DIR/kernel/sched/rtg/Kconfig" ]]; then
  echo "RTG 补丁标记已存在；检查工作区状态后退出，避免重复应用。" >&2
  if [[ -z "$(git -C "$SOURCE_DIR" status --porcelain)" ]]; then
    echo "标记文件存在但 Git 工作区干净，状态不一致。" >&2
    exit 2
  fi
  exit 0
fi

if [[ -n "$(git -C "$SOURCE_DIR" status --porcelain)" ]]; then
  echo "内核源码工作区非干净，拒绝应用补丁。" >&2
  exit 2
fi

git -C "$SOURCE_DIR" apply --check "$PATCH_FILE"
git -C "$SOURCE_DIR" apply "$PATCH_FILE"
test -f "$SOURCE_DIR/kernel/sched/rtg/Kconfig"
printf '已基于 %s 应用 FrameTune RTG 补丁。\n' "$BASE_REV"
