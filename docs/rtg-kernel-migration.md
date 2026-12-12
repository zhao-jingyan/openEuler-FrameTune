# openEuler RTG 内核迁移与验证

## 结论

RTG 已从 OpenHarmony 内核真实移植到 openEuler 6.6，而不是只在用户态模拟“分组”和“按帧提权”。目标 VM 已用 `6.6.0-framertg+` 启动，控制节点、建组、加线程、帧窗口、阶段裕量、回读、销毁和关闭均已实测通过。

性能结果目前只支持有限结论：

- WALT/自定义 RTG 内核相对 stock openEuler，request→submit 的 p95/p99 分别下降约 44% 和 36%，阶段 p95/p99 也有改善；这是整棵 WALT/RTG 调度改动与自定义构建共同带来的结果，不能全部归因于帧 RTG。
- 在同一个 RTG 内核内，显式启用 Frame RTG 与不建活动组相比，主要改善 request→submit p99。合并 24 对重档竞争样本后，配对中位数约下降 4.11 ms（13.3%），24 轮中 14 轮改善。
- 同一组结果没有显示稳定的 p95、阶段时延或提交间隔收益；阶段 p95/p99、request→submit p95 和后台吞吐的中位数有轻微退化或基本不变。因此当前证据支持“RTG 能压低部分尾延迟”，不足以宣称普遍性能提升。

## 源码与补丁

- openEuler 基线：`5078a3a23a1e1825ec136485173ec98668cdd640`
- OpenHarmony kernel 6.6：`05abe5cb2815cc7a2ebb64669a347884db467f6d`
- 关键上游提交：
  - `3aba94a0`：WALT 基础
  - `a74ad38c`：Frame RTG
  - `15628b32`：Frame RTG 修复
- 可应用补丁：[openEuler-frame-rtg.patch](../kernel/rtg/patches/openEuler-frame-rtg.patch)
- 补丁 SHA-256：`8d1d461dc08c206d82e2fed94a8d720deae44bd4cb9c3b9131de273fc7bba294`
- 最小配置：[config.fragment](../kernel/rtg/config.fragment)

补丁已经把后续修复合并进去，包括：

- `kernel/sched/core.c` 引入 RTG 头文件。
- `kernel/sched/walt.c`、`sched.h` 补齐 cputime 和拓扑辅助函数声明。
- 解决 WALT 与 openEuler cgroup-ifS 在 `cputime.c` 中的实现冲突。
- 兼容 openEuler 缺失的 `MAX_USER_RT_PRIO`。
- 修正 `curr_grp_id()` 的无参声明。
- 移除目标源码不存在的证书和未发布头文件依赖。

补丁已在基线提交的干净 worktree 上通过 `git apply --check` 和实际应用检查。

## 内核配置

性能 setup 统一关闭 `CONFIG_SCHED_RTG_DEBUG`；必要的调试构建单独标记，不纳入性能矩阵：

```text
CONFIG_SCHED_WALT=y
CONFIG_SCHED_RTG=y
CONFIG_SCHED_RTG_FRAME=y
# CONFIG_SCHED_RTG_DEBUG is not set
CONFIG_SCHED_RTG_RT_THREAD_LIMIT=y
# CONFIG_SCHED_RTG_CGROUP is not set
```

实验 VM 使用 `make localmodconfig`，只保留当前硬件实际需要的 84 个模块，成功构建：

```text
6.6.0-framertg+
arch/arm64/boot/Image  36 MiB
/proc/self/sched_rtg_ctrl
/proc/self/sched_group_id
```

stock 内核和原 initramfs 保持不动：

```text
/boot/vmlinuz-6.6.0-132.0.0.111.oe2403sp3.aarch64
/boot/initramfs-6.6.0-132.0.0.111.oe2403sp3.aarch64.img
```

RTG 内核作为独立 GRUB 项安装，默认项仍为 stock。实验启动使用 `grub2-reboot` 的一次性 `next_entry`；即使新内核失败，下一次硬重启仍会回到 stock。

## 用户态控制路径

最低层接口位于：

- [linux_rtg.hpp](../src/frametune/include/frametune/linux_rtg.hpp)
- [linux_rtg.cpp](../src/frametune/backend/linux_rtg.cpp)
- [rtg_probe.cpp](../tools/rtg_probe.cpp)

支持的操作：

```text
ENABLE RTG
CREATE RTG GROUP
ADD THREAD TO RTG
SET FRAME RATE / PRIORITY TYPE
BEGIN FRAME
SET MARGIN
END FRAME
SEARCH THREAD GROUP
DESTROY GROUP
DISABLE RTG
```

Qt demo 的 `--rtg` 模式在真实 GUI/Render 线程上执行：

1. GUI 线程创建 VIP 帧组并加入自身。
2. Render 线程首次回调时加入同一组。
3. Build 开始时调用 `BEGIN_FRAME`，裕量为 `-3`。
4. Render 阶段裕量为 `-5`。
5. Submit 阶段裕量为 `-13`，随后调用 `END_FRAME`。
6. 正常退出时销毁分组并关闭 RTG。

`BEGIN_FRAME` 和 `END_FRAME` 由当前线程自己的 RTG 分组生效，因此不能像 nice 后端一样由无关服务线程代调用。这是后续服务化接入的接口边界。

## 功能验证

smoke 输出：

```text
启用 RTG 成功
创建 RTG 分组 成功：2
加入当前线程 成功：0
设置帧属性 成功
查询线程分组 成功：2
开始帧 成功
设置 Build 裕量 成功
设置 Render 裕量 成功
结束帧 成功
销毁 RTG 分组 成功
关闭 RTG 成功
```

本轮正式矩阵的 54 个 controlled 运行均满足：

- 每轮加入 `2` 个线程：GUI 与 Qt Render。
- `BEGIN_FRAME` 次数与 `END_FRAME` 次数完全相等。
- `rtg_error` 均为空。
- 每轮开始/结束帧数范围为 144 到 209。
- 运行后控制线程自身不残留 RTG 分组。

全局 RTG tracefs 联调记录包含：

- 3,357 条 `rtg_frame_sched`。
- 154 次 `FRAME_TIMESTAMP`，其中开始 77 次、结束 77 次。
- 308 次 `FRAME_MARGIN`，与每帧 Build/Render/Submit 阶段序列一致。
- 同时记录到 GUI 线程和 `QSGRenderThread` 对同一 RTG group `2` 的帧操作。
- trace 中出现 `frame_vload`、`frame_util`、`preferred_cluster` 等 WALT/RTG 调度反馈。

## 性能实验

测试条件：

- 4 vCPU openEuler aarch64 VM。
- `e1-heavy` Qt Quick 波形，3 秒采样，500 ms warmup。
- 六个固定场景：no-background、continuous-1/2/4、burst-sync、burst-stagger。
- 每个场景重复 9 轮；RTG 内核中的 default/controlled 按轮交错。
- stock、RTG 内核无活动组、RTG 帧控制使用相同工作负载、采样时长和指标。

帧截止结果中位数：

| 场景 | Vanilla on-time / missed | Modified on-time / missed | RTG policy on-time / missed |
| --- | ---: | ---: | ---: |
| no-background | 72.778% / 49 | 27.778% / 130 | 35.556% / 116 |
| continuous-1 | 100.000% / 0 | 99.444% / 1 | 99.444% / 1 |
| continuous-2 | 100.000% / 0 | 99.444% / 1 | 100.000% / 0 |
| continuous-4 | 9.551% / 161 | 4.545% / 168 | 8.889% / 164 |
| burst-sync | 97.191% / 5 | 78.889% / 38 | 81.111% / 34 |
| burst-stagger | 99.444% / 1 | 100.000% / 0 | 100.000% / 0 |

RTG policy 相对同一内核的无活动组，在受竞争明显的场景中有一致的轻微改善：

- continuous-4 的 on-time 从 4.545% 升到 8.889%，最长连续超时从 67 降到 42，
  request→submit p99 配对中位数下降 17.429 ms。
- burst-sync 的 missed frames 中位数从 38 降到 34。
- no-background 的 missed frames 中位数从 130 降到 116。
- continuous-1/2 和 burst-stagger 已接近或达到 100%，改善空间有限。

这些结果不支持“自定义 RTG 内核整体优于 stock”。no-background 和 continuous-4
都显示 RTG 内核本身有明显回归，RTG policy 只回收了其中一部分；阶段和 request
p95 也不是所有场景同向改善。当前只能确认机制真实运行，并观察到局部帧截止指标的正向信号，
不能据此验收生产收益。

完整三表和原始矩阵：

- [三张汇总表](../experiments/mechanism/results/2026-12-12/frame-matrix/frame-tables.md)
- [Vanilla 原始矩阵](../experiments/mechanism/results/2026-12-12/frame-matrix/vanilla-matrix.json)
- [RTG 原始矩阵](../experiments/mechanism/results/2026-12-12/frame-matrix/rtg-matrix.json)
- [实验环境与完整性记录](../experiments/mechanism/results/2026-12-12/frame-matrix/README.md)

## 已知限制

- 当前 demo 直接驱动 RTG ioctl，尚未由 FrameTune 服务统一拥有系统级 RTG 生命周期。
- 未启用 `CONFIG_RTG_AUTHORITY`，因此实验内核不提供 OpenHarmony 的 auth/QoS 权限模型。
- `sched_group_id` 是调试接口，当前权限宽松，不应直接用于生产。
- 本轮已开启 `CONFIG_SCHED_RTG_RT_THREAD_LIMIT`；旧数据不再作为正式结果。
- 异常退出后的持久 RTG 分组回收尚未由系统服务统一处理。
- 当前使用自建 Qt demo，尚未接入真实桌面焦点、输入和全局帧事件。
- stock 与自定义内核的三层比较不是纯 WALT-only ablation；如需拆分 WALT 本身贡献，应再构建 RTG 编译关闭或回滚帧调度路径的对照内核。
- no-background 的 on-time 不呈单调负载趋势，说明当前 VM/Xvfb 仍有明显的空闲态计时或虚拟化噪声。

## 下一步

1. 先做 WALT-only / RTG-frame-only ablation，定位 no-background 和 continuous-4 的内核回归来源。
2. 修正空闲态计时或 Xvfb 噪声后重跑三表，优先验证 no-background 的 72.778% 到 27.778% 回归。
3. 在真实桌面会话、light workload、CPU 配额和输入/滚动突发上重复矩阵。
4. 把 RTG group owner、授权、TTL 和异常回收放入 FrameTune 服务的系统级生命周期。
5. 将 RTG trace 事件纳入 collector/analyze，直接输出帧窗口、裕量和 p99 归因。
6. 只有在帧截止收益跨 workload 可重复且后台成本可接受后，才进入默认启用策略。
