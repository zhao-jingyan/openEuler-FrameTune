# E0：openEuler 目标环境

2026-12-10 在 Apple Silicon 上安装并启动独立 Parallels 虚拟机 `openEuler-FrameTune`。客体为 openEuler 24.03 LTS SP3（aarch64），内核 `6.6.0-132.0.0.111.oe2403sp3.aarch64`，4 vCPU、4 GiB 内存、32 GiB 扩展磁盘，页大小 4096 字节，`CLK_TCK=100`。现有 Ubuntu 虚拟机不用于本次验收。

从[官方 ISO 目录](https://repo.openeuler.org/openEuler-24.03-LTS-SP3/ISO/aarch64/)取 `openEuler-24.03-LTS-SP3-netinst-aarch64-dvd.iso`，与同目录 `.sha256sum` 比对。原版镜像实测校验值为：

```text
1af4688214c578877ad0b2927a91f851c28c2ae4401de94b1cc27b8152b3ca30  openEuler-24.03-LTS-SP3-netinst-aarch64-dvd.iso
```

本次使用 ARM64 EFI、共享网络、virtio 显卡/网卡与 SATA 扩展磁盘。安装器使用 SP3 的 [aarch64 OS 源](https://repo.openeuler.org/openEuler-24.03-LTS-SP3/OS/aarch64/)；安装完成后断开 ISO，从虚拟硬盘启动。也可在独立空 VM 中使用安装器手动安装。原版镜像与 VM 部署文件保存在仓库之外。

## 安装图形和开发依赖

以下依赖已在该客体安装，使用 SP3 的 `OS`、`everything` 与 `update` 仓库：

```bash
sudo dnf install gcc-c++ cmake ninja-build git python3-pip \
  qt6-qtbase-devel qt6-qtbase-gui qt6-qtdeclarative-devel qt6-qtshadertools-devel \
  mesa-dri-drivers mesa-libEGL mesa-libGL libxkbcommon-x11 \
  xorg-x11-server-Xorg xorg-x11-drv-libinput xorg-x11-xauth xorg-x11-xinit \
  xorg-x11-utils xterm
```

客体安装的 `qt6-qtbase` 为 `6.5.2-18.oe2403sp3`，`qt6-qtdeclarative` 为 `6.5.2-2.oe2403sp3`，CMake 3.27.9，GCC 12.3.1，Ninja 1.11.1，Python 3.11.6。

在本地 X11 或 Wayland 会话中运行 demo 即可。E0 使用的是客体本地 Xorg（虚拟控制台 tty7）；SSH 只负责启动命令，窗口渲染到客体连接的 `Virtual-1` 显示器。若空白实验 VM 没有桌面，可在 `:0` 和 tty7 尚未被占用时启动独立 Xorg：

```bash
umask 077
touch "$HOME/.Xauthority"
xauth add :0 . "$(mcookie)"
sudo systemd-run --unit=frametune-x11 --property=TTYPath=/dev/tty7 \
  --property=StandardInput=tty -- /usr/bin/Xorg :0 vt7 -nolisten tcp -noreset \
  -auth "$HOME/.Xauthority"
export DISPLAY=:0
export XDG_SESSION_TYPE=x11
xrandr --current
```

虚拟显示器实测为 1400×768、59.95 Hz。`glxinfo -B` 报告 direct rendering、Mesa 24.0.3、`virgl (Apple M3 (Compat))`，并标为加速；这只描述这台客体的图形路径。Qt 首轮运行实际使用 OpenGL 后端，GUI 和 render 角色分别由不同线程承担。VNC、SSH X11 转发和 Qt offscreen 均未用于本次验证。若已有桌面，不另起 Xorg；使用现有图形会话自己的 `DISPLAY` 或 `WAYLAND_DISPLAY`。

## 组调度、权限与后续验证

```bash
python3 tools/probe_environment.py
sudo python3 tools/probe_environment.py
```

- 该客体可用 CPU 为 0–3。E0 的探针和 runner 由 SSH 启动，进程处于 `sshd.service` 的 cgroup v1 配置，CPU/cpuacct 控制器路径为 `/`，autogroup 的 nice 为 0。后续每轮仍要检查实际组调度条件。
- 普通用户不能访问 tracefs。`sudo` 下 `/sys/kernel/tracing` 可读，五个所需 sched 事件的 `enable` 均报告可写；`trace_clock` 默认 `[local]`，另有 `mono` 等候选。该检查没有开启事件或修改时钟，K2 的归因验证仍待完成。
- 通过 `sudo` 启动的独立短命进程对自己执行 nice `0 → -5 → 0`，每一步回读一致。没有对 Qt 线程设置 nice；控制器、异常恢复与竞争对照仍需分别验证。

环境探针输出的是观察值，里面的验证标记不会自动改变。虚拟机上的结果只适用于记录的客体与宿主条件。
