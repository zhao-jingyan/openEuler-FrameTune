#!/bin/bash
# 每组独立启动；按重复编号轮换三组顺序。
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
source "$repo/tools/lib/parallels_vm.sh"
batch=${1-}
shift || true
repetitions=10
if [[ $# -gt 0 ]]; then
  if [[ $# -ne 2 || $1 != --repetitions || ! $2 =~ ^[1-9][0-9]*$ || $2 -gt 10 ]]; then
    echo "用法：bash $0 frame-rtg-deps-<批次标识> [--repetitions N]" >&2
    exit 2
  fi
  repetitions=$2
fi
if [[ ! $batch =~ ^frame-rtg-deps-[[:alnum:]-]+$ ]]; then
  echo "用法：bash $0 frame-rtg-deps-<批次标识> [--repetitions N]" >&2
  exit 2
fi
out="$repo/results/$batch"
frozen="$repo/artifacts/frozen-inputs/ui-rtg-build-3ae25f7143b7/source.tar.gz"
source_sha=c0882c95683276f26e15edb1469994fbb295a0b59585a2f2aab0d25f22233269
printf '%s  %s\n' "$source_sha" "$frozen" | shasum -a 256 -c
lock_vm
# 同名批次视为重跑：先清宿主输出，再重建。
if [[ -e $out ]]; then
  echo "清理已有批次输出：$out"
  rm -rf "$out"
fi
mkdir "$out"
files=(bin/frametune-background configs/boot-setup-manifest.json configs/e1-heavy.json
       demo/main.cpp experiments/__init__.py experiments/ui_bench.py
       runner/__init__.py runner/__main__.py runner/main.py
       runner/background/__init__.py runner/background/main.py runner/background/workload.py
       schemas/contract-v1.schema.json
       src/frametune/CMakeLists.txt
       src/frametune/backend/linux_rtg.cpp src/frametune/include/frametune/linux_rtg.hpp
       tools/__init__.py tools/lib/__init__.py tools/lib/runtime.py
       tools/lib/ui_run.py tools/ui_schedule.py tools/validate_run.py
       tools/setup/__init__.py tools/setup/verify_boot_setup.py tools/setup/probe_environment.py
       tools/run_frame_rtg_deps_experiment.py)
tar -C "$repo" -czf "$out/overlay.tar.gz" "${files[@]}"
overlay_sha=$(shasum -a 256 "$out/overlay.tar.gz" | awk '{print $1}')
trap 'rc=$?; trap - EXIT; restore || rc=1; rmdir "$lock" || rc=1; exit "$rc"' EXIT
deploy() {
  remote "mkdir '$batch'"
  copy_to_guest "$frozen" "$batch/source.tar.gz"
  copy_to_guest "$out/overlay.tar.gz" "$batch/"
  remote "cd '$batch' && printf '%s  %s\n' '$source_sha' source.tar.gz '$overlay_sha' overlay.tar.gz | sha256sum -c &&
    $guest_python -m tarfile -e source.tar.gz . && $guest_python -m tarfile -e overlay.tar.gz ."
}

prepare() {
  boot_setup "$1"
  deploy
  if [[ ! -f $out/frametune-demo ]]; then
    remote "cd '$batch' && cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo && cmake --build build -j2" |
      tee "$out/build.log"
    copy_from_guest "$batch/build/demo/frametune-demo" "$out/frametune-demo"
  fi
  local binary_sha
  binary_sha=$(shasum -a 256 "$out/frametune-demo" | awk '{print $1}')
  copy_to_guest "$out/frametune-demo" "$batch/frametune-demo"
  remote "cd '$batch' && printf '%s  %s\n' '$binary_sha' frametune-demo | sha256sum -c"
}

run_trial() {
  local label=$1 rc=0
  shift
  remote "cd '$batch' && env -u LD_PRELOAD -u QSG_NO_VSYNC -u FRAMETUNE_SWAP_TRACE \
    $guest_python -m tools.run_frame_rtg_deps_experiment --output '$label' --demo-bin ./frametune-demo \
    --source-bundle overlay.tar.gz $*" || rc=$?
  copy_from_guest "$batch/$label" "$out/$label"
  return "$rc"
}

orders=(
  "vanilla frame-rtg frame-rtg-deps"
  "vanilla frame-rtg-deps frame-rtg"
  "frame-rtg vanilla frame-rtg-deps"
  "frame-rtg frame-rtg-deps vanilla"
  "frame-rtg-deps vanilla frame-rtg"
  "frame-rtg-deps frame-rtg vanilla"
)
for repetition in $(seq 1 "$repetitions"); do
  read -r -a order <<< "${orders[$(((repetition - 1) % 6))]}"
  for arm in "${order[@]}"; do
    case $arm in
      vanilla) setup=vanilla-kernel ;;
      frame-rtg|frame-rtg-deps) setup=frame-rtg-kernel ;;
    esac
    prepare "$setup"
    run_trial "trial-$(printf '%02d' "$repetition")-$arm" \
      --arm "$arm" --repetition "$repetition"
  done
done

analysis_python="$repo/.venv/bin/python"
[[ -x $analysis_python ]] || analysis_python=python3
(cd "$repo" && PYTHONDONTWRITEBYTECODE=1 "$analysis_python" -B \
  -m tools.analyze_frame_rtg_deps_recheck "$out") > "$out/recheck.json"
echo "外部分析：$out/recheck.json"
