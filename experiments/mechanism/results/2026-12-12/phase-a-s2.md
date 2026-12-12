# Phase A：S2 RTG core 结果

> 历史数据，仅供探索性比较；该 run 未按当前 VM baseline、源码包摘要和启动验证要求重新验收。


运行日期：2026-12-12

本轮按照 [当前 Phase A 协议](../../../docs/experimental-protocol.md)
运行。VM 为 Parallels openEuler ARM64，kernel 为 `6.6.0-framertg-core+`，启动配置为：

```text
CONFIG_SCHED_WALT=y
CONFIG_SCHED_RTG=y
# CONFIG_SCHED_RTG_FRAME is not set
# CONFIG_SCHED_RTG_RT_THREAD_LIMIT is not set
```

固定前台为 `F2-steady-heavy`，运行 `P0-inactive`（CLI 中的 `default`），每个场景
9 轮；warmup 500 ms，采样 3 s。表中数值是 9 轮中位数，比例越高越好，miss、尾
延迟和最长连续 miss 越低越好。

## 1. S2 Phase A

| 场景 | on-time | deadline miss | unsubmitted | late ≥2 period | request→submit p99 | frame lateness p99 | 最大连续 miss | 后台 task/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0-none` | 34.4% | 118 | 0 | 0 | 19.27 ms | 5.35 ms | 10 | — |
| `B3-continuous-4` | 6.7% | 168 | 2 | 8 | 40.76 ms | 27.63 ms | 54 | 50,828 |
| `B4-burst-sync-2` | 80.0% | 36 | 0 | 0 | 16.81 ms | 2.62 ms | 2 | 4,432 |

## 2. 与 setup 的关系

S2 没有 Frame RTG 能力，因此不能运行 `controlled` 条件。它的作用是作为机制
拆分中的中间节点：

- `S1 → S2`：估计启用 RTG core（但不启用 Frame RTG）后的增量；
- `S2 → S3`：估计 Frame RTG 内核代码本身的增量；
- `S3 → S4`：估计 `CONFIG_SCHED_RTG_RT_THREAD_LIMIT` 的独立影响。

这意味着 S2 的结果不能解释为“Frame RTG policy 的收益”，只能与同场景的 S0、S1、
S3 结果做 setup-level 比较。

## 3. Clean 执行记录

本轮正式结果的 `manifest.json` 显示：

- status：`completed`；
- setup：`S2-rtg-core`；
- 场景：`B0-none`、`B3-continuous-4`、`B4-burst-sync-2`；
- 每场景 9 轮；
- kernel：`6.6.0-framertg-core+`；
- demo 使用独立的 `build-clean-20261212` 构建目录。

早先使用提交 `192987f` 的源码包做 smoke 时发现，VM 旧目录中的 runner/config 与
该提交不一致，schema 拒绝了多余的 `target_roles` 和 `target_nice` 字段。该 smoke
结果已标记为失败且没有纳入统计；随后改用与当前实验 runner/config 对齐的 VM 工作树，
重新构建 demo 并通过 clean smoke，再运行本轮正式矩阵。这次阻塞验证了 runbook 中
“源码、配置、demo 必须来自同一输入”的要求。

原始 comparison JSON 和 `manifest.json` 保存在本目录的 `phase-a-s2/` 子目录；VM
上的完整 `runs/` 目录保留在 `/home/frametune/frametune-results/phase-a-S2-clean-20261212/`。

## 4. 解释和限制

1. `B3-continuous-4` 是 S2 的主要压力点：on-time 仅 6.7%，request→submit p99
   为 40.76 ms，说明 RTG core 本身并没有解决稳定的前后台帧竞争。
2. `B4-burst-sync-2` 的结果明显好于持续饱和竞争；这说明后台负载的时间形态必须
   单独报告，不能用 burst 场景代表 continuous 场景。
3. 本轮只有 inactive 条件，没有 Frame RTG 控制组，因此不能从 S2 单独得出策略
   优化结论。
4. 当前只报告 9 轮中位数，尚未计算置信区间、配对检验和 Holm 多重比较校正；结果
   只能作为 setup-level 方向性证据，不能单独宣称统计显著。
