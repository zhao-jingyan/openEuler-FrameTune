# 实验宿主的共享启动流程；由批次脚本引用，不能直接执行。
# 只操作已经验收的专用实验 VM；不硬编码 DHCP 地址。
vm=af9fb72b-a54e-4c12-8620-4a57777000be
base_snap=${FRAMETUNE_BASE_SNAPSHOT:-9edff75c-fe5f-47a6-909f-abf5776b0e58}
vanilla_snap=${FRAMETUNE_VANILLA_SNAPSHOT:-fcdd551a-3729-4209-b787-09236344f56d}
frame_rtg_snap=${FRAMETUNE_FRAME_RTG_SNAPSHOT:-9b2a25d2-4185-4b7a-aed4-c6352e0f2e70}
guest_src=FrameTune-4c85e4649dfd/FrameTune-4c85e4649dfd
guest_python='"$HOME/FrameTune-86346d5c28d6/.venv/bin/python"'
bundle=frametune-experiment-4c85e4649dfd.tar.gz
bundle_sha=fb3b75db5f5eb658249b14fa26796cc84ed978cf565495e0868108421453cb53
bench_sha=bd75286efc2cd968aede04c108c7b3735cadba0d2187cf7e5b48f25bf17ce824
demo_sha=2e0d478a8c7952115734c876f40fb6a215af830c50c5ec447218367f9b0e0a6b
ssh_opts=(-q -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=4 -o ServerAliveInterval=30
          -o ServerAliveCountMax=3 -o IdentitiesOnly=yes -i "${FRAMETUNE_VM_KEY:-$HOME/.ssh/frametune_vm_20261210_ed25519}")
stock=6.6.0-132.0.0.111.oe2403sp3.aarch64

vm_ip() {
  prlctl list -i "$vm" | awk '/IP Addresses:/ {sub(/,.*/, "", $3); if ($3 ~ /^[0-9]+\./) print $3; exit}'
}

remote() { ssh "${ssh_opts[@]}" "$guest" "$@"; }
copy_from_guest() { scp "${ssh_opts[@]}" -p -r "$guest:$1" "$2"; }
copy_to_guest() { scp "${ssh_opts[@]}" -p "$1" "$guest:$2"; }

wait_kernel() {
  local wanted=$1 prior=${2-} identity='' ip try
  for ((try=0; try<80; try++)); do
    ip=$(vm_ip)
    if [[ -n $ip ]] && identity=$(ssh "${ssh_opts[@]}" "frametune@$ip" 'echo "$(uname -r) $(cat /proc/sys/kernel/random/boot_id)"' 2>/dev/null); then
      if [[ $identity == "$wanted "* && ${identity#* } != "$prior" ]]; then
        guest="frametune@$ip"; boot_id=${identity#* }; return 0
      fi
    fi
    sleep 3
  done
  echo "等待内核失败：${wanted}（上次状态 ${identity}）" >&2
  return 1
}

restore() {
  echo "恢复 stock 基线快照"
  prlctl snapshot-switch "$vm" -i "$base_snap"
  if ! prlctl status "$vm" | grep -q 'running'; then prlctl start "$vm"; fi
  wait_kernel "$stock"
  remote 'test ! -e /tmp/.X11-unix/X99'
}

boot_setup() {
  local setup=$1 release snapshot
  case "$setup" in
    vanilla-kernel) snapshot=$vanilla_snap ;;
    frame-rtg-kernel) snapshot=$frame_rtg_snap ;;
    *) echo "未知内核快照：$setup" >&2; return 2 ;;
  esac
  release=$(manifest_get "$setup" kernel_release)
  echo "切换到 ${setup} 快照"
  prlctl snapshot-switch "$vm" -i "$snapshot"
  if ! prlctl status "$vm" | grep -q 'running'; then prlctl start "$vm"; fi
  wait_kernel "$release"
  remote "cd '$guest_src' && printf '%s\n' '$demo_sha  build/root/demo/frametune-demo' '$bench_sha  configs/e1-heavy.json' \"$bundle_sha  \$HOME/$bundle\" | sha256sum -c"
  echo "已验证 ${setup} 的冻结输入，boot ID: ${boot_id}"
}

manifest_get() {
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["setups"][sys.argv[2]][sys.argv[3]])' \
    "$repo/configs/boot-setup-manifest.json" "$@"
}

lock_vm() {
  mkdir -p "$repo/results"
  lock="$repo/results/.frame-rtg-deps-vm-lock"
  if ! mkdir "$lock"; then
    echo "已有实验占用 VM（${lock}），核实之前不要重跑或回滚。" >&2
    return 1
  fi
  trap 'rmdir "$lock"' EXIT
}
