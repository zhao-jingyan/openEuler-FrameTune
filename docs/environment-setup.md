# 实验环境

正式实验的源码冻结、内核冻结、VM 检查和结果目录规则见
[可重复、clean 的实验执行流程](reproducible-experiment-runbook.md)。本文只保留 VM
登录、启动、kernel 切换和恢复相关的环境信息。

机器状态回滚和 canonical kernel/GRUB 入口见
[实验机器无状态方案](machine-state-plan.md)；setup 的完整启动身份以
[`configs/boot-setup-manifest.json`](../configs/boot-setup-manifest.json) 为准。

当前 FrameTune RTG 目标环境：

- Parallels ARM64 VM，openEuler 24.03 LTS SP3。
- 4 vCPU、约 2.8 GiB RAM、3.2 GiB swap。
- stock 内核：`6.6.0-132.0.0.111.oe2403sp3.aarch64`。
- RTG 内核：`6.6.0-framertg+`。
- Frame RTG limit-off 内核：`6.6.0-framertg-limitoff+`。
- Qt 6.5.2 Quick，Xvfb `:99`，OpenGL/xcb。
- 内核源码与构建目录：`/home/frametune/openeuler-kernel-rtg`。
- FrameTune 构建：`/home/frametune/FrameTune-rtg/build/root`。

VM 没有暴露 cpufreq，因此当前实验不能评价 WALT/RTG 的调频、功耗和温升。CPU 是同构 4 vCPU，也不能覆盖大小核 cluster 选择。

RTG 内核作为独立 GRUB 项安装，默认项继续指向 stock。实验使用 `grub2-reboot` 设置一次性 `next_entry`；新内核异常时，下一次正常重启仍回到 stock。

依赖：

```bash
sudo dnf install gcc-c++ cmake ninja-build git python3-pip \
  qt6-qtbase-devel qt6-qtbase-gui qt6-qtdeclarative-devel qt6-qtshadertools-devel \
  mesa-dri-drivers mesa-libEGL mesa-libGL libxkbcommon-x11 \
  xorg-x11-server-Xorg xorg-x11-drv-libinput xorg-x11-xauth xorg-x11-xinit \
  xorg-x11-utils xterm
```

无桌面时：

```bash
Xvfb :99 -screen 0 1024x768x24 -nolisten tcp
export DISPLAY=:99
export QT_QPA_PLATFORM=xcb
```

完整内核部署和验证步骤见 [RTG 内核迁移](rtg-kernel-migration.md)。

## Parallels VM 连接记录（2026-12-12）

实验机是 Parallels 中的 `openEuler-FrameTune`，不是宿主机本地 Linux 环境。连接信息
不能永久写死在文档或脚本中：Parallels Shared Networking 可能在 VM 重启后重新分配
地址。2026-12-12 的实际状态如下：

- VM 状态：running。
- 当前地址：`10.211.55.29`。
- 登录用户：`frametune`。
- 主机名：`frametune-openeuler`。
- 当前启动内核：按实验轮次变化；本次记录时为
  `6.6.0-framertg-limitoff+`（S3）。
- 已安装的内核：stock `6.6.0-132.0.0.111.oe2403sp3.aarch64`、RTG
  `6.6.0-framertg+` 和 Frame RTG limit-off
  `6.6.0-framertg-limitoff+`。
- FrameTune 仓库：`/home/frametune/FrameTune-rtg`。
- 可执行 demo：`/home/frametune/FrameTune-rtg/build/root/demo/frametune-demo`。
- `Xvfb` 程序已安装，但本次连接检查没有确认 `:99` 正在运行；开始实验前必须重新
  检查或启动它。

### 连接和检查命令

先从宿主机读取 Parallels 当前分配的地址，不要直接沿用历史地址：

```bash
prlctl list -i --vm-name openEuler-FrameTune | rg '^(Name|State|  IP Addresses)'
```

然后使用实验用户和本地配置的 VM key 连接。下面的 `VM_IP` 只代表示例地址，执行前
应替换为上一步读取到的地址：

```bash
VM_IP=10.211.55.29
VM_USER=frametune
VM_KEY="$HOME/.ssh/frametune_vm_20261210_ed25519"

ssh -o BatchMode=yes -o PreferredAuthentications=publickey \
  -o IdentitiesOnly=yes -i "$VM_KEY" \
  "$VM_USER@$VM_IP"
```

进入 VM 后，先执行只读检查：

```bash
hostname
whoami
uname -r
test -x /home/frametune/FrameTune-rtg/build/root/demo/frametune-demo
command -v Xvfb
test -e /tmp/.X11-unix/X99
```

如果 `test -e /tmp/.X11-unix/X99` 失败，在 VM 内启动独立显示：

```bash
Xvfb :99 -screen 0 1024x768x24 -nolisten tcp >/tmp/frametune-xvfb.log 2>&1 &
export DISPLAY=:99
export QT_QPA_PLATFORM=xcb
```

### 本次阻塞及原因

最初使用的历史地址 `10.211.55.13` 已不再对应这台 VM，因此 TCP 22 端口超时。读取
Parallels VM 信息后发现实际地址已经变为 `10.211.55.29`。切换地址后，使用旧的
`parallels` 用户仍然会认证失败；尝试正确的 `frametune` 用户后，现有 key 登录成功。

另外，Parallels Tools 当前未安装，`prlctl exec` 不能作为 VM 内命令执行通道；因此后续
应优先使用 SSH，只有在 SSH 不可用时才通过 Parallels 控制台人工恢复登录。

### 实际登录与 kernel 切换流程

每次重启后先从宿主机读取地址，再使用 `frametune` 用户和 SSH key 登录。不要使用旧的
`parallels` 用户，也不要把历史 IP 固定写进脚本：

```bash
VM_IP=$(prlctl list -i --vm-name openEuler-FrameTune \
  | awk '/IP Addresses/ {print $3; exit}')
VM_KEY="$HOME/.ssh/frametune_vm_20261210_ed25519"
ssh -o BatchMode=yes -o PreferredAuthentications=publickey \
  -o IdentitiesOnly=yes -i "$VM_KEY" "frametune@$VM_IP"
```

登录后的第一条检查命令应同时确认 kernel、网络、demo 和显示服务：

```bash
uname -r
ip -br addr
test -x /home/frametune/FrameTune-rtg/build/root/demo/frametune-demo
test -e /tmp/.X11-unix/X99 || \
  (Xvfb :99 -screen 0 1024x768x24 -nolisten tcp \
    >/tmp/frametune-xvfb.log 2>&1 &)
```

切换到一次性的 GRUB kernel entry 时，只允许使用 manifest 中的完整 title；禁止使用
`grub2-reboot` 的数字编号，因为 `grubby --info=ALL` 的 index 与 GRUB 菜单层级并不
稳定：

```bash
sudo grub2-reboot \
  "openEuler (6.6.0-framertg-limitoff+) 24.03 (LTS-SP3)"
sudo grub2-editenv list
sudo systemctl reboot
```

重启后必须执行 `tools/verify_boot_setup.py` 对应的 VM 内副本，确认
`uname -r`、`/boot/config-*` 摘要和关键 `CONFIG_SCHED_*` 全部匹配，验证失败时不得
运行 demo 或采集器。

重启后循环探测 SSH，直到 `uname -r` 返回目标 kernel。stock kernel 始终保留为恢复
入口；如果目标 kernel 失败，宿主机可以执行 `prlctl reset openEuler-FrameTune`，在
GRUB 菜单选 stock，再重新通过 SSH 登录。

### 本次 GRUB 恢复记录

2026-12-12 切换 S3 时遇到两次容易误判的问题：

1. 自定义 S3 entry 没有声明 boot 分区和 root UUID，GRUB 报
   `file '/vmlinuz-6.6.0-framertg-limitoff+' not found` 或进入 emergency mode。
2. S3 entry 最初没有 `--unrestricted`。看到 `Enter username` 时实际仍在 GRUB
   认证界面，输入 openEuler 用户名会触发 `auth.c:282 access denied`，并没有进入
   Linux 登录界面。

修复后的 entry 必须包含以下要点：

```text
menuentry 'openEuler FrameTune S3 Frame RTG limit-off' --unrestricted {
    set root='hd0,gpt2'
    search --no-floppy --fs-uuid --set=root 21f4bcf2-e442-4c4b-b842-a09016f51898
    linux /vmlinuz-6.6.0-framertg-limitoff+ \
      root=UUID=8529792b-753f-43d9-9982-941d03b7b6c5 ro ...
    initrd /initramfs-6.6.0-framertg-limitoff+.img
}
```

遇到 GRUB 错误时不要继续输入 Linux 用户名或密码；先按任意键回到 GRUB 菜单，或
直接 `prlctl reset`，选择 stock 恢复 SSH。只有看到 Linux 的 `login:` 提示后，才是
操作系统登录流程。当前 VM 已恢复为 SSH key 登录，临时 console 密码和自动登录 drop-in
均已清理。

### 运行前的最小阻断条件

以下条件全部满足后，才开始 Phase A：

1. `uname -r` 和归档中的 setup ID 一致。
2. demo 可执行文件存在且能启动。
3. `DISPLAY=:99` 对应的 Xvfb 或真实显示可用。
4. 本轮结果目录为空或为新的带日期目录，避免覆盖历史结果。
5. 先运行 1 轮 smoke，确认 `config.json` 写入 `experiment.setup_id`、
   `experiment.scene_id` 等协议字段，再启动完整重复实验。
