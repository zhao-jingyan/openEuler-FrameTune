#!/bin/bash
# 从黄金快照运行独立的交换调用诊断；不修改场景、RTG 配置或交换策略。
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
source "$repo/tools/parallels_phase_a_vm.sh"
batch=${1-}
mode=${2-}
if [[ $# -gt 2 || ! $batch =~ ^ui-u2-swap-[[:alnum:]-]+$ || ( -n $mode && $mode != --diagnostic-waking ) ]]; then
  echo "用法：bash $0 ui-u2-swap-<批次标识> [--diagnostic-waking]" >&2
  exit 2
fi
out="$repo/results/$batch"
inputs="$repo/results/ui-rtg-build-3ae25f7143b7"
source_sha=c0882c95683276f26e15edb1469994fbb295a0b59585a2f2aab0d25f22233269
ui_demo_sha=a2abf690a7fa6410a3cdc7b9197a65b05757e90dbe25a40f1348b7682f3cc0e2
printf '%s  %s\n' "$source_sha" "$inputs/source.tar.gz" "$ui_demo_sha" "$inputs/frametune-demo" |
  shasum -a 256 -c
lock_vm
mkdir "$out"
cp "$repo/tools/"{run_u2_render_probe.py,phase_b_swap_probe.c} "$out/"
trap 'rc=$?; trap - EXIT; restore || rc=1; rmdir "$lock" || rc=1; exit "$rc"' EXIT
boot_setup S3-frame-rtg
remote "mkdir '$batch'"
copy_to_guest "$inputs/source.tar.gz" "$batch/"
copy_to_guest "$inputs/frametune-demo" "$batch/"
copy_to_guest "$out/run_u2_render_probe.py" "$batch/"
copy_to_guest "$out/phase_b_swap_probe.c" "$batch/"
remote "cd '$batch' && printf '%s  %s\n' '$source_sha' source.tar.gz '$ui_demo_sha' frametune-demo | sha256sum -c &&
  $guest_python -m tarfile -e source.tar.gz . && cp run_u2_render_probe.py tools/ &&
  cc -Wall -Wextra -Werror -O2 -std=c11 -shared -fPIC phase_b_swap_probe.c -ldl -pthread -o swap-probe.so"
if [[ -n $mode ]]; then
  for file in runner/main.py collector/{main,normalize,tracefs}.py; do
    mkdir -p "$out/$(dirname "$file")"
    cp "$repo/$file" "$out/$file"
    copy_to_guest "$out/$file" "$batch/$file"
  done
fi
# C0 采集器只操作私有实例；顶层初始化在专用 VM 内完成并随回滚清除。
remote 'sudo -n sh -eu -c '\''
  mountpoint -q /sys/kernel/tracing || mount -t tracefs tracefs /sys/kernel/tracing
  cd /sys/kernel/tracing
  echo "初始化前：$(cat buffer_size_kb)"
  case "$(cat buffer_size_kb)" in
    *expanded*) echo 4096 > buffer_size_kb ;;
  esac
  echo "初始化后：$(cat buffer_size_kb)"
'\''' | tee "$out/tracefs-init.log"
rc=0
remote "cd '$batch' && env -u LD_PRELOAD -u QSG_NO_VSYNC -u FRAMETUNE_SWAP_TRACE $guest_python -m tools.run_u2_render_probe \
  --output \"\$PWD/data\" --demo-bin \"\$PWD/frametune-demo\" --swap-probe \"\$PWD/swap-probe.so\" $mode" || rc=$?
copy_from_guest "$batch/data" "$out/data"
exit "$rc"
