#!/bin/bash
# macOS 宿主入口：用固定快照、源码包、bench 和指标做独立复现。
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
source "$repo/tools/parallels_phase_a_vm.sh"
batch=${1-}
if [[ $# != 1 || ! $batch =~ ^phase-a-v2-repro-[[:alnum:]-]+$ ]]; then
  echo "用法：$0 phase-a-v2-repro-<批次标识>" >&2
  exit 2
fi
out="$repo/results/$batch"
lock_vm
mkdir "$out"
cp "$repo/artifacts/experiment-bundles/$bundle" "$out/"
printf '%s  %s\n' "$bundle_sha" "$out/$bundle" | shasum -a 256 -c
for setup in S0-matched S1-walt S2-rtg-core S3-frame-rtg S4-frame-rtg-limit; do
  boot_setup "$setup"
  result="$batch-$setup"
  rc=0
  remote "cd '$guest_src' && $guest_python tools/run_phase_a_setup.py --setup-id '$setup' --output \"\$HOME/$result\" --vm-baseline-id '$snap' --vm-uuid '$vm' --source-bundle \"\$HOME/$bundle\"" || rc=$?
  # 失败也尽量导出证据；导出失败时不回滚，保留可取证的来宾状态。
  copy_from_guest "$result" "$out/$setup"
  [[ $rc == 0 ]]
done
restore
python3 "$repo/tools/analyze_phase_a.py" --results-root "$out" --output "$out/phase-a-analysis.md"
