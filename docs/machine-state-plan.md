# 实验机器无状态方案

## 结论

后续把 Parallels Desktop（PD）虚拟机当作 disposable runner，而不是长期维护的实验主机。实验的可重复性不依赖“这台 VM 过去做过什么”，而依赖一个经过验收的 golden snapshot、仓库中的源码包摘要、canonical boot manifest 和每轮启动证据。

本轮先采用一个方案：**新建 clean VM、黄金快照加每轮回滚**。当前 VM 只读封存，不再直接删除其 kernel 或 GRUB 入口；正式实验迁移到新 VM 后，再把新 VM 的验收状态保存为黄金快照。

## 为什么不能直接把当前 VM 做成基线

2026-12-12 的只读审计发现：

- 当前内核是 stock：`6.6.0-132.0.0.111.oe2403sp3.aarch64`。
- `/boot/grub2/grub.cfg` 中同时有 S0、S1、S2、S3、S4 自动入口。
- 还有旧的 `6.6.0-framertg+` 入口、重复的自定义 S3 入口，以及 `6.6.0-framertg-limitoff+.old` 入口。
- 当前同名 S2 kernel 的 `/boot/config-6.6.0-framertg-core+` 为 `CONFIG_SCHED_RTG_DEBUG=y`，不符合主性能实验统一 debug-off 的要求。
- 当前 `/etc/grub.d/40_custom` 和 `41_custom` 没有这些 FrameTune 文字，说明入口不是通过当前显式 custom 文件维护的；在没有确认生成来源前，不能直接编辑生成后的 `grub.cfg`。

因此，当前磁盘是“可用于取证的历史实验环境”，不是可以直接封存的 clean baseline。

## 目标状态

黄金快照必须满足：

1. 固定 PD VM 的 vCPU、内存、磁盘、网络模式、显示配置和 Xvfb 参数。
2. 保留 stock 与五档 setup 的 canonical kernel image、initramfs 和 `/boot/config-*`。
3. 每个 setup 只有一个 canonical menuentry；旧 RTG、重复 S3 和 `.old` 入口不再参与实验。
4. 所有正式 setup 都满足 manifest 中的 `CONFIG_SCHED_*` 期望值，并通过 kernel release、`/boot/config` 摘要和内嵌 config 三重验证。
5. 黄金快照创建后，实验运行不在快照磁盘上积累状态；每轮结束后导出结果并回滚。

canonical setup、完整 title、menuentry id 和期望配置见 [boot-setup-manifest.json](../configs/boot-setup-manifest.json)。启动验证入口是 [verify_boot_setup.py](../tools/verify_boot_setup.py)。

## 执行阶段

### 阶段 0：冻结宿主参数

在 PD 宿主机记录 VM 名称、UUID、vCPU、内存、磁盘路径、网络模式和当前快照列表。这个动作只读，不把动态 IP 写进 manifest；登录流程每次从 `prlctl list -i` 重新读取 IPv4。

### 阶段 1：重建 clean baseline

1. 保留 stock 作为恢复入口。
2. 备份 `/etc/grub.d`、`/etc/default/grub`、`/boot/grub2/grub.cfg` 和 EFI 中的 `grub.cfg`。
3. 从同一内核源码树、同一配置片段重新生成 S1 到 S4；S2 必须重新构建为 debug-off。
4. 安装后只依据 manifest 中的完整 title 进行一次性启动，不使用数字 index。
5. 每个 kernel 启动后运行 `verify_boot_setup.py`；失败就停止，不运行 runner。
6. 确认 GRUB 入口生成来源后，删除旧 `framertg+`、重复 S3 和 `.old` 入口，再重新生成 grub 配置。
7. 逐个验证五个 canonical title；保留 stock 和 rescue 恢复能力。

清理的原则是“删入口和无效 kernel artifact，不删历史结果”。如果无法确认某个入口的生成来源，先不删除它，只把它从 canonical manifest 和自动化流程中排除。

### 阶段 2：创建黄金快照

在 VM 关机状态下创建带日期和源码 revision 的 PD snapshot，例如 `frametune-golden-<date>-<revision>`。快照前确认：

- 当前没有实验进程、Xvfb 临时进程和未导出的结果。
- 当前启动回到 stock 或 manifest 指定的已验证 setup。
- 五档 setup 的验证证据已经保存到宿主机。
- VM 内只保留 canonical kernel bank、实验依赖和一个空的结果目录。

黄金快照不是实验结果，也不进入统计；它只是机器状态的恢复点。

### 阶段 3：每轮执行

每个条件都从黄金快照开始：

1. 切换到完整 menuentry title，执行 `grub2-reboot "<exact title>"`。
2. 检查 `grub2-editenv list` 中的 `next_entry`，然后重启。
3. SSH 恢复后运行 `verify_boot_setup.py`，并把 JSON 复制到本轮结果目录。
4. 只有 `passed=true` 才启动 demo、background worker 和 collector。
5. 结果目录使用新的唯一名字；不覆盖、不续跑、不把 smoke 合入正式轮次。
6. 结果复制到宿主机后，关闭 VM 并切回黄金快照。

每轮记录 `boot_id`、kernel release、config SHA-256、setup ID、源码包 SHA-256 和黄金快照标识。这样即使 VM 的动态 IP 改变，也不会改变实验身份。

### 阶段 4：失败恢复

以下任一情况都标记为 `boot-verification-failed`，不得进入统计：

- kernel release 与 setup ID 不一致；
- `/boot/config-*` 不存在、摘要不匹配或关键 `CONFIG_SCHED_*` 不匹配；
- 启动后无法证明内嵌 config 与 `/boot/config-*` 一致；
- `grub2-editenv` 的 `next_entry` 不是目标 title；
- 结果目录已存在或上一轮有残留进程；
- Xvfb、demo 或源码包摘要不匹配。

恢复动作是停止本轮、保存失败证据、回滚黄金快照，再从头重试。禁止在失败结果目录上“补跑几轮”来修复它。

## 当前决策

当前不再把旧 VM 作为正式实验机清理。下一步应使用已有的
`openEuler-24.03-LTS-SP3-netinst-aarch64-dvd.iso` 新建一台稳定路径下的 clean VM：
完成 stock 安装、SSH 登录、源码包校验和环境探针后立即创建黄金快照；随后在新 VM 上
按 manifest 构建/安装五档 kernel，并只保留 canonical 入口。旧 VM 保留为只读历史证据，
不删除、不重注册、不继续采集正式结果。

## PD 宿主机只读盘点（2026-12-12）

旧 VM `openEuler-FrameTune` 的宿主参数为：4 vCPU、4096 MiB 内存、32 GiB expanded
磁盘、ARM64 EFI、shared network、virtio 网卡、3D acceleration 为 highest、vertical
sync 为 on。Guest Tools 未安装，当前没有 Parallels snapshot。

`prlctl list -i` 报告的 VM 配置路径表面上在
`/Users/zhaojingyan/.Trash/openEuler-FrameTune.pvm`，但该路径是指向
`/Users/zhaojingyan/Parallels/openEuler-FrameTune.pvm` 的符号链接，实际磁盘位于后者；
这不是当前主要故障，但新 VM 仍应直接放在稳定路径，不依赖 Trash 符号链接。新 VM 的
UUID、snapshot ID 和磁盘路径必须写入实验记录。

## 当前 VM 状态与验收记录（2026-12-12）

### Phase A v2 更新（2026-12-12）

旧 golden snapshot `phase-a-golden-20261212` 将发行版 stock 与 S1–S4 放在同一 setup 梯中；stock
与候选 kernel 共用基础配置相比有 2,539 个配置项不同，故不能作为匹配 S0。v2 保留 stock 作平台参考，
新增 S0-matched，并使用独立 runner-ready snapshot：`phase-a-v2-runner-golden-20261212-4c85e46`
（`9edff75c-fe5f-47a6-909f-abf5776b0e58`）。

S0-matched release 为 `6.6.0-frametune-s0-matched+`，配置 SHA-256 为
`022d0812c7e486f6ed4056363af5217a33e4878f2ec46d782d71d36babbad584`，镜像 SHA-256 为
`a381c3851504f8976716bf00fa9041379c50d6249fb435c1eaa5187ed15a9b5a`。它通过启动 verifier；证据
`results/phase-a-v2-preflight/S0-matched.json` SHA-256 为
`f70e2e72e284f89339d796a1f7e91ce97e1da80bc6ec918f8b6174b3e536248f`。五档矩阵均从 v2 snapshot
单独恢复执行，结果身份与初步分析见[Phase A v2 结果报告](phase-a-v2-results-2026-12-12.md)。

实验结束后 VM 已恢复到 v2 golden snapshot 并启动为 stock 默认内核。当前 boot ID 已变化，
`:99` Xvfb 不存在，guest results 目录为空；S0-matched 与 S1–S4 kernel bank、冻结源码包和 demo
均保留。VM 为 4 vCPU、4096 MiB RAM、64 GiB 磁盘，动态 IP 仅在连接时查询，不写入批次身份。

这是 2026-12-12 的实机记录；动态 IP 只作本次连接参考，不写入实验身份。

- VM：`openEuler-FrameTune-clean`，UUID `af9fb72b-a54e-4c12-8620-4a57777000be`；4 vCPU、4096 MiB RAM、64 GiB expanded 磁盘、ARM64 EFI、shared virtio network。Parallels Tools 未安装，因此用 SSH 和 Parallels CLI 管理。
- 当前 Vanilla：openEuler 24.03 LTS SP3 aarch64，kernel `6.6.0-132.0.0.111.oe2403sp3.aarch64`，`/boot/config` SHA-256 `71ce67178b806e76299a4befb216873a87af38d97268904fe4cd8882be230f56`。S0 启动验收通过。
- 回退快照 `before-frametune-reinstall-20261212`（ID `{70db83f6-c977-4fe3-a606-9c725a3ed85e}`）只用于重装前恢复。正式 Phase A 黄金快照 `phase-a-golden-20261212`（ID `{fec85adc-3ebd-44fd-b0f6-a0fa797974a9}`）已在 S0 默认内核、S1–S4 kernel bank、冻结源码包和用户态构建均就绪后创建。
- 软件环境已装齐：CMake 3.27.9、Ninja 1.11.1、GCC 12.3.1、Qt 6.5.2、Xvfb 1.20.11、trace-cmd 3.2、jsonschema 4.26.0。RPM NEVRA 清单 `/home/frametune/packages-installed.txt` 的 SHA-256 为 `44d106fc6ff6be48bd38f7b4de6e15e9841a022a262c55bd955b38923037d90d`。Qt 程序已构建；S0 单场景 smoke 通过，但不计入 Phase A 正式结果。
- 固定内核源代码为 openEuler commit `5078a3a23a1e1825ec136485173ec98668cdd640`，FrameTune RTG patch SHA-256 `65e63b6e4573059ea9ac3e805e063067e288c431e2a5dd958d6d5250eee8b8cb`。补丁修正了 `sched_rtg_ctrl` 在 RTG core-only 下未定义实现仍被注册的问题。
- S1–S4 使用从 S0 当前模块状态生成并冻结的共同 `localmodconfig`，SHA-256 `00db7ad37fcd3657dd0ffb9c75e56952c8c2f6eb2f9689609e0eb2ce215fb258`。该配置有 87 个模块项；各正式 run 会核对已加载模块集合一致。源码树缺少发行版 config 所引用的 `certs/openeuler-cert.pem`，因此候选内核统一将 `CONFIG_SYSTEM_TRUSTED_KEYS` 置空；这是与 S0 明确记录的受控差异。
- S0–S4 都已按完整 GRUB menuentry title 启动，并通过 release、`/boot/config` SHA-256 和 WALT/RTG/Frame/limit/debug 配置验收。逐档原始 verifier JSON 保存在仓库忽略目录 `results/phase-a-preflight-20261212/`。候选内核的实际身份如下：

| setup | kernel release | config SHA-256 | 启动验收 |
| --- | --- | --- | --- |
| S0 Vanilla | `6.6.0-132.0.0.111.oe2403sp3.aarch64` | `71ce67178b806e76299a4befb216873a87af38d97268904fe4cd8882be230f56` | 通过 |
| S1 WALT | `6.6.0-frametune-s1-walt+` | `381f52158bf64a8d1e44c224565184af3e6150638eb55bf9bbdf0666010078b8` | 通过 |
| S2 RTG core | `6.6.0-frametune-s2-rtg-core+` | `0e67081da9dc58797dcff4379d4fdddc067857ae0540fc6d286607d3b0e0f44f` | 通过 |
| S3 Frame RTG limit-off | `6.6.0-frametune-s3-frame-rtg+` | `5bf70a3191043f1e6551b8899fae91e77b3823431f33563af4f2a92065ab2030` | 通过 |
| S4 Frame RTG limit-on | `6.6.0-frametune-s4-frame-rtg-limit+` | `9ceed0101211379f2a3a72f90c9fc06f0f0af825a78ef212476a242bf0d15d28` | 通过 |

- 黄金快照已执行一次 `snapshot-switch` 还原验收；还原后的 kernel release、stock 默认项、S0 config SHA、源码包 SHA 均匹配，Xvfb :99 socket 不存在，且 boot ID 已变化。该快照仅对应旧 Phase A 探索批次；v2 实验使用下文记录的新 snapshot 与匹配基线。
- 黄金快照内冻结的实验源码包为 revision `86346d5c28d6866309ec49877f25c298e5fd1de2`，归档 SHA-256 `28ba7a656c6fedc0a9038b2f5f17da7f9d3799ebcfc34ce07265e5064fac8ff3`；路径 `/home/frametune/frametune-experiment-86346d5c28d6.tar.gz`。旧探索批次使用该包及旧 snapshot ID；v2 批次身份见上方 Phase A v2 更新。

## 首次安装后的环境固化

Kickstart 只安装最小 core、SSH、sudo 和 Python。首次 SSH 后，通过 Parallels CLI 动态获取地址并验证公开密钥登录：

```sh
VM_IP=$(prlctl list -i --vm-name openEuler-FrameTune-clean \
  | awk '/IP Addresses/ {print $3; exit}')
ssh -o BatchMode=yes -o IdentitiesOnly=yes \
  -i "$HOME/.ssh/frametune_vm_20261210_ed25519" "frametune@$VM_IP" \
  'hostname; whoami; uname -r; ip -br addr'
```

安装构建、Qt Quick、Xvfb 和 trace 工具：

```sh
sudo dnf install gcc-c++ cmake ninja-build git python3-pip \
  bc bison flex elfutils-libelf-devel openssl-devel ncurses-devel dwarves perl rsync \
  qt6-qtbase-devel qt6-qtbase-gui qt6-qtdeclarative-devel qt6-qtshadertools-devel \
  mesa-dri-drivers mesa-libEGL mesa-libGL libxkbcommon-x11 \
  xorg-x11-server-Xorg xorg-x11-server-Xvfb xorg-x11-drv-libinput \
  xorg-x11-xauth xorg-x11-xinit xorg-x11-utils xterm trace-cmd
```

用固定 commit 的源码归档部署源码；在 VM 新目录解压后记录压缩包 SHA-256。构建用户态程序：

```sh
cmake -S . -B build/root -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo
cmake --build build/root -j2
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
```

正式矩阵入口会独占启动 `Xvfb :99 -screen 0 1024x768x24 -nolisten tcp`，并在 run 结束后退出，避免进程状态跨 setup 泄漏。不要手动预启动 `:99` 再调用矩阵脚本；上面的显示参数仅由执行入口管理。需要交互诊断时可单独启动 Xvfb，但诊断 session 不纳入实验。

在 VM 关机前，将安装介质及软件包清单、源码归档摘要、Qt/CMake 版本、VM 配置和所需 kernel bank 一并记录。正式 run 前不能依赖 dnf 的浮动仓库结果；应保存安装 RPM NEVRA 列表及仓库元数据/快照标识。每个 kernel setup 的源码 commit、patch、`.config` 和镜像摘要必须写入 `configs/boot-setup-manifest.json`，以目标 VM 的首次启动验收结果为准。


从 Vanilla stock 启动后，按固定源码 commit 准备并构建候选 kernel：

```sh
cd /home/frametune/FrameTune-<revision>
.venv/bin/python tools/verify_boot_setup.py \
  --manifest configs/boot-setup-manifest.json --setup-id S0-vanilla
tools/prepare_rtg_kernel_source.sh /home/frametune/openeuler-kernel-rtg
tools/build_kernel_setup.sh /home/frametune/openeuler-kernel-rtg S1-walt
tools/build_kernel_setup.sh /home/frametune/openeuler-kernel-rtg S2-rtg-core
tools/build_kernel_setup.sh /home/frametune/openeuler-kernel-rtg S3-frame-rtg
tools/build_kernel_setup.sh /home/frametune/openeuler-kernel-rtg S4-frame-rtg-limit
```

构建脚本从 S0 当前启动内核生成一次共同 `localmodconfig`，冻结后供 S1–S4 共用；按 profile 合并 Kconfig 并验证 scheduler 开关。每档使用独立 localversion，保留 stock 默认启动项，保存 `.config`、镜像摘要和 GRUB title 到 `/home/frametune/kernel-setups/<setup>/`。正式实验还会比较各 setup 的有效 CPU、cgroup 和已加载模块集合。固定上游源码树缺少 Vanilla config 所引用的 `certs/openeuler-cert.pem`，因此 S1–S4 统一将 `CONFIG_SYSTEM_TRUSTED_KEYS` 置空，并在结果边界披露。每个 kernel 安装后必须用完整 menuentry title 启动并通过 verifier；当前 VM 的 title 和摘要已写入 manifest。

如果需手动切换 kernel，只允许使用 manifest 中完整 GRUB title：

```sh
sudo grub2-reboot '<manifest 中的完整 menuentry title>'
sudo grub2-editenv list
sudo reboot
```

重新 SSH 后先由 `tools/run_phase_a_setup.py` 执行 setup 验收。不要固定写 VM IP、不要用 GRUB 数字序号、不要在 setup 未验收时启动 demo。

## v2 冻结基线的宿主入口

`phase-a-v2-baseline` 绑定首轮报告提交；宿主脚本仍要求 VM 中锁定的 `4c85e46` 源码包及其构建好的 demo，不会拿当前源码覆盖它。脚本逐档恢复快照，用冻结 manifest 的完整 title 一次性启动，核对镜像所在 boot 的内核标识、bench、demo 和源码包摘要。来宾使用快照已带的 `FrameTune-86346d5c28d6/.venv/bin/python`（运行的是 `4c85e46` 的 Python 源码；虚拟环境仅提供依赖），并以 SCP 导出，不要求系统 Python 安装 `jsonschema` 或来宾安装 `tar`。失败不把不完整的目录充当有效数据，也不在导出失败时回滚销毁证据。

```sh
# 不要在同一 VM 同时跑两个批次，也不要从已存在的批次目录重跑。
batch=phase-a-v2-repro-YYYYMMDD
caffeinate -i tools/run_parallels_phase_a_repro.sh "$batch"
python3 tools/compare_phase_a_batches.py results/phase-a-v2-20261212 "results/$batch"
```

归因轮单独使用 `tools/run_parallels_phase_b.sh <phase-b-批次标识> <trace-s2|probe-s2|trace-s3|swap-s2>`。仅 trace 批次初始化 tracefs；仅向来宾冻结仓库放入额外的探针入口，不改现有工作负载、内核、镜像、协议或正式指标。任何 `QSG_NO_VSYNC` 与后台权重干预都是分开记名的试验，不能补进正式 Phase A 复现矩阵。
