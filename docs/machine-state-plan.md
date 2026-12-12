# 实验机器无状态方案

## 结论

后续把 Parallels Desktop（PD）虚拟机当作 disposable runner，而不是长期维护的实验主机。实验的可重复性不依赖“这台 VM 过去做过什么”，而依赖一个经过验收的 golden snapshot、仓库中的源码包摘要、canonical boot manifest 和每轮启动证据。

本轮先采用一个方案：**黄金快照加每轮回滚**。暂不直接删除当前 VM 上的 kernel 或 GRUB 入口；先完成一次干净重建和验收，再把验收后的磁盘状态保存为黄金快照。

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

当前不直接清理 VM。下一次对 VM 的写操作应当是一次有备份、可回滚的 clean baseline 重建：先修正 S2 debug 配置并确认 GRUB 生成来源，再清理重复/旧入口，完成五档启动验证，最后创建黄金快照。完成黄金快照后，正式 Phase B 才开始。

## PD 宿主机只读盘点（2026-12-12）

当前 `openEuler-FrameTune` 的宿主参数为：4 vCPU、4096 MiB 内存、32 GiB expanded
磁盘、ARM64 EFI、shared network、virtio 网卡、3D acceleration 为 highest、vertical
sync 为 on。Guest Tools 未安装，当前没有 Parallels snapshot。

还发现一个需要在创建黄金快照前处理的路径风险：`prlctl list -i` 报告的 VM 配置路径在
`/Users/zhaojingyan/.Trash/openEuler-FrameTune.pvm`，但 `hdd0` 镜像路径在
`/Users/zhaojingyan/Parallels/openEuler-FrameTune.pvm/harddisk.hdd`。在未确认这是
Parallels 的正常注册状态、并完成可恢复备份前，不移动、删除或重注册该 VM。黄金快照
应当建立在确认过的稳定 VM 路径上，并把 VM UUID、snapshot ID 和磁盘路径写入实验记录。
