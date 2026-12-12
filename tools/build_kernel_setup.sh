#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "用法：$0 <内核源码目录> <S0-matched|S1-walt|S2-rtg-core|S3-frame-rtg|S4-frame-rtg-limit>" >&2
  exit 2
fi
SOURCE_DIR=$(realpath "$1")
SETUP_ID=$2
REPO_ROOT=$(cd "$(dirname "$0")/.." && pwd)
PROFILE="$REPO_ROOT/kernel/rtg/setups/$SETUP_ID.config"
CONFIG_ROOT=/home/frametune/kernel-configs
BASE_CONFIG="$CONFIG_ROOT/openEuler-6.6.0-132.localmod.config"
ARTIFACT_DIR="/home/frametune/kernel-setups/$SETUP_ID"
JOBS=${KERNEL_BUILD_JOBS:-2}

case "$SETUP_ID" in
  S0-matched|S1-walt|S2-rtg-core|S3-frame-rtg|S4-frame-rtg-limit) ;;
  *) echo "不支持的 kernel setup：$SETUP_ID" >&2; exit 2 ;;
esac
[[ -f "$PROFILE" ]] || { echo "缺少 profile：$PROFILE" >&2; exit 2; }
[[ -f "$SOURCE_DIR/kernel/sched/rtg/Kconfig" ]] || {
  echo "内核尚未准备；先运行 tools/prepare_rtg_kernel_source.sh。" >&2; exit 2;
}
[[ -f "/boot/config-$(uname -r)" ]] || { echo "当前启动内核缺少 config。" >&2; exit 2; }

mkdir -p "$CONFIG_ROOT" "$ARTIFACT_DIR"
if [[ -e "$ARTIFACT_DIR/.config" || -e "$ARTIFACT_DIR/build-record.json" ]]; then
  echo "setup 输出已存在，拒绝覆盖：$ARTIFACT_DIR" >&2
  exit 2
fi

cd "$SOURCE_DIR"
if [[ ! -f "$BASE_CONFIG" ]]; then
  [[ "$(uname -r)" == "6.6.0-132.0.0.111.oe2403sp3.aarch64" ]] || {
    echo "只允许从已验收 Vanilla S0 生成共同基础配置。" >&2; exit 2;
  }
  make mrproper
  cp "/boot/config-$(uname -r)" .config
  make olddefconfig
  make localmodconfig
  make olddefconfig
  cp .config "$BASE_CONFIG"
fi

# 初次构建时生成共同 localmodconfig；后续 setup 复用 Kbuild 对象缓存。
cp "$BASE_CONFIG" .config
"$SOURCE_DIR/scripts/kconfig/merge_config.sh" -m -r .config "$PROFILE"
# 固定源码包不含发行版 openeuler-cert.pem，候选 setup 统一不嵌入该证书。
"$SOURCE_DIR/scripts/config" --file .config --set-str SYSTEM_TRUSTED_KEYS ""
make olddefconfig

check_config() {
  local key=$1 expected=$2
  if [[ "$expected" == "n" ]]; then
    # Kconfig 会省略依赖未满足的选项；缺项与显式关闭均表示 n。
    if grep -qE "^${key}=(y|m)$" .config; then
      echo "$key 未按预期关闭。" >&2; exit 3;
    fi
  else
    grep -qx "$key=$expected" .config || {
      echo "$key 未按预期设为 $expected。" >&2; exit 3;
    }
  fi
}
case "$SETUP_ID" in
  S0-matched) check_config CONFIG_SCHED_WALT n; check_config CONFIG_SCHED_RTG n; check_config CONFIG_SCHED_RTG_FRAME n; check_config CONFIG_SCHED_RTG_RT_THREAD_LIMIT n ;;
  S1-walt) check_config CONFIG_SCHED_WALT y; check_config CONFIG_SCHED_RTG n; check_config CONFIG_SCHED_RTG_FRAME n; check_config CONFIG_SCHED_RTG_RT_THREAD_LIMIT n ;;
  S2-rtg-core) check_config CONFIG_SCHED_WALT y; check_config CONFIG_SCHED_RTG y; check_config CONFIG_SCHED_RTG_FRAME n; check_config CONFIG_SCHED_RTG_RT_THREAD_LIMIT n ;;
  S3-frame-rtg) check_config CONFIG_SCHED_WALT y; check_config CONFIG_SCHED_RTG y; check_config CONFIG_SCHED_RTG_FRAME y; check_config CONFIG_SCHED_RTG_RT_THREAD_LIMIT n ;;
  S4-frame-rtg-limit) check_config CONFIG_SCHED_WALT y; check_config CONFIG_SCHED_RTG y; check_config CONFIG_SCHED_RTG_FRAME y; check_config CONFIG_SCHED_RTG_RT_THREAD_LIMIT y ;;
esac
check_config CONFIG_SCHED_RTG_DEBUG n

cp .config "$ARTIFACT_DIR/.config"
CONFIG_SHA=$(sha256sum .config | awk '{print $1}')

make -j"$JOBS" Image modules
# clean source 树的 auto.conf 尚未生成时，kernelrelease 会错误返回 6.6.0+；
# 必须在 Image/modules 构建同步 Kconfig 产物后读取真实 release。
KERNEL_RELEASE=$(make -s kernelrelease)
printf 'setup=%s\nkernel_release=%s\nconfig_sha256=%s\n' \
  "$SETUP_ID" "$KERNEL_RELEASE" "$CONFIG_SHA" | tee "$ARTIFACT_DIR/build-input.txt"
IMAGE="$SOURCE_DIR/arch/arm64/boot/Image"
IMAGE_SHA=$(sha256sum "$IMAGE" | awk '{print $1}')
cp "$IMAGE" "$ARTIFACT_DIR/Image"
sudo make modules_install
sudo make install

BOOT_CONFIG="/boot/config-$KERNEL_RELEASE"
BOOT_IMAGE="/boot/vmlinuz-$KERNEL_RELEASE"
if [[ ! -f "$BOOT_CONFIG" ]]; then
  sudo install -m 0644 "$ARTIFACT_DIR/.config" "$BOOT_CONFIG"
fi
[[ -f "$BOOT_CONFIG" && -f "$BOOT_IMAGE" ]] || {
  echo "安装后缺少 kernel 或 config：$KERNEL_RELEASE" >&2; exit 3;
}
BOOT_CONFIG_SHA=$(sha256sum "$BOOT_CONFIG" | awk '{print $1}')
[[ "$CONFIG_SHA" == "$BOOT_CONFIG_SHA" ]] || {
  echo "安装后的 /boot/config 摘要与构建配置不同。" >&2; exit 3;
}

sudo grubby --set-default "/boot/vmlinuz-6.6.0-132.0.0.111.oe2403sp3.aarch64"
GRUB_INFO=$(sudo grubby --info "$BOOT_IMAGE")
MENU_TITLE=$(printf '%s\n' "$GRUB_INFO" | sed -n 's/^title=//p' | head -1 | tr -d '"')
MENU_ID=$(printf '%s\n' "$GRUB_INFO" | sed -n 's/^id=//p' | head -1 | tr -d '"')

python3 - "$ARTIFACT_DIR/build-record.json" "$SETUP_ID" "$KERNEL_RELEASE" \
  "$CONFIG_SHA" "$IMAGE_SHA" "$BOOT_CONFIG_SHA" "$MENU_TITLE" "$MENU_ID" <<'PY'
import json
import sys
from pathlib import Path
path, setup_id, release, config_sha, image_sha, boot_config_sha, title, menu_id = sys.argv[1:]
Path(path).write_text(json.dumps({
    "setup_id": setup_id,
    "kernel_release": release,
    "config_sha256": config_sha,
    "image_sha256": image_sha,
    "boot_config_sha256": boot_config_sha,
    "menuentry_title": title,
    "menuentry_id": menu_id,
    "status": "built_not_boot_verified"
}, ensure_ascii=False, indent=2) + "\n")
PY

printf '已构建并安装 %s（%s）。启动后须运行 verify_boot_setup.py 验收。\n' \
  "$SETUP_ID" "$KERNEL_RELEASE"
