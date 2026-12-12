#!/bin/bash
# 独占基线 VM。不同 S 档分别从同一快照启动；每个 pilot 单独落盘。
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
source "$repo/tools/parallels_phase_a_vm.sh"
batch=${1-}
plan=${2-}
if [[ $# != 2 || ! $batch =~ ^phase-b-[[:alnum:]-]+$ || ! $plan =~ ^(trace-s2|probe-s2|trace-s3|swap-s2)$ ]]; then
  echo "用法：$0 phase-b-<批次标识> {trace-s2|probe-s2|trace-s3|swap-s2}" >&2
  exit 2
fi
out="$repo/results/$batch"
lock_vm
mkdir "$out"
# 保留本轮真正传入来宾的探针源码，避免重跑时依赖工作树是否又有修改。
cp "$repo/tools/run_phase_b_probe.py" "$out/"
if [[ $plan == swap-s2 ]]; then cp "$repo/tools/phase_b_swap_probe.c" "$out/"; fi
case "$plan" in
  trace-s2|probe-s2|swap-s2) setup=S2-rtg-core ;;
  trace-s3) setup=S3-frame-rtg ;;
esac
boot_setup "$setup"
copy_to_guest "$out/run_phase_b_probe.py" "$guest_src/tools/"
if [[ $plan == trace-* || $plan == swap-s2 ]]; then
  # C0 采集器不触碰顶层 tracefs；操作员仅在弃用式 VM 内初始化缓冲区。
  # 归因批次导出后回滚，正式性能批次不会使用这个状态。
  remote 'sudo -n sh -eu -c '\''
    mountpoint -q /sys/kernel/tracing || mount -t tracefs tracefs /sys/kernel/tracing
    cd /sys/kernel/tracing
    echo "初始化前：$(cat buffer_size_kb)"
    case "$(cat buffer_size_kb)" in
      *expanded*) echo 4096 > buffer_size_kb ;;
    esac
    echo "初始化后：$(cat buffer_size_kb)"
  '\''' | tee "$out/tracefs-init.log"
fi
if [[ $plan == swap-s2 ]]; then
  copy_to_guest "$out/phase_b_swap_probe.c" "$guest_src/tools/"
  remote "cd '$guest_src' && cc -Wall -Wextra -Werror -O2 -std=c11 -shared -fPIC tools/phase_b_swap_probe.c -ldl -pthread -o /tmp/frametune-swap-probe.so"
fi

probe() {
  local scene=$1 rc=0
  shift
  local result="$batch-$scene"
  remote "cd '$guest_src' && $guest_python tools/run_phase_b_probe.py --setup-id '$setup' --scene '$scene' --output \"\$HOME/$result\" $*" || rc=$?
  copy_from_guest "$result" "$out/$scene"
  [[ $rc == 0 ]]
}
case "$plan" in
  trace-s2)
    probe continuous-4 --repetitions 6 --trace --cases default background-weight1 no-vsync
    probe no-background --repetitions 3 --trace --cases default
    ;;
  probe-s2)
    probe continuous-4 --repetitions 12 --cases default background-weight1 no-vsync
    probe no-background --repetitions 5 --cases default no-vsync
    probe burst-sync --repetitions 6 --cases default background-weight1 no-vsync
    ;;
  trace-s3)
    probe continuous-4 --repetitions 5 --trace --cases default controlled
    ;;
  swap-s2)
    probe continuous-4 --repetitions 4 --trace --swap-probe /tmp/frametune-swap-probe.so --cases default no-vsync
    probe no-background --repetitions 3 --trace --swap-probe /tmp/frametune-swap-probe.so --cases default
    ;;
esac
restore
