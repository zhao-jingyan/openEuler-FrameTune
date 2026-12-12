# 实验环境

当前 FrameTune RTG 目标环境：

- Parallels ARM64 VM，openEuler 24.03 LTS SP3。
- 4 vCPU、约 2.8 GiB RAM、3.2 GiB swap。
- stock 内核：`6.6.0-132.0.0.111.oe2403sp3.aarch64`。
- RTG 内核：`6.6.0-framertg+`。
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
- 当前启动内核：`6.6.0-framertg+`。
- 已安装的内核：stock `6.6.0-132.0.0.111.oe2403sp3.aarch64` 和 RTG
  `6.6.0-framertg+`。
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

### 运行前的最小阻断条件

以下条件全部满足后，才开始 Phase A：

1. `uname -r` 和归档中的 setup ID 一致。
2. demo 可执行文件存在且能启动。
3. `DISPLAY=:99` 对应的 Xvfb 或真实显示可用。
4. 本轮结果目录为空或为新的带日期目录，避免覆盖历史结果。
5. 先运行 1 轮 smoke，确认 `config.json` 写入 `experiment.setup_id`、
   `experiment.scene_id` 等协议字段，再启动完整重复实验。
