# Phase A：S1 WALT 结果

> 历史数据，仅供探索性比较；该 run 未按当前 VM baseline、源码包摘要和启动验证要求重新验收。


运行日期：2026-12-12

本轮按照 [当前 Phase A 协议](../../../docs/experimental-protocol.md)
运行。VM 为 Parallels openEuler ARM64，kernel 为 `6.6.0-framertg-walt+`，启动配置为：

```text
CONFIG_SCHED_WALT=y
# CONFIG_SCHED_RTG is not set
# CONFIG_SCHED_RTG_FRAME is not set
# CONFIG_SCHED_RTG_RT_THREAD_LIMIT is not set
```

固定前台为 `F2-steady-heavy`，运行 `P0-inactive`（CLI 中的 `default`），每个场景
9 轮；warmup 500 ms，采样 3 s。表中数值是 9 轮中位数，比例越高越好，miss、尾
延迟和最长连续 miss 越低越好。

## 1. S1 Phase A

| 场景 | on-time | deadline miss | unsubmitted | late ≥2 period | request→submit p99 | frame lateness p99 | 最大连续 miss | 后台 task/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0-none` | 32.8% | 121 | 0 | 0 | 19.92 ms | 5.28 ms | 10 | — |
| `B3-continuous-4` | 5.0% | 168 | 5 | 22 | 47.99 ms | 34.86 ms | 67 | 49,483 |
| `B4-burst-sync-2` | 81.7% | 33 | 0 | 0 | 16.88 ms | 2.80 ms | 2 | 4,429 |

## 2. 与 setup 的关系

S1 只启用 WALT，不启用 RTG core 或 Frame RTG，因此它是 `S0-vanilla → S1-walt`
的第一步机制对照。S1 不能运行 `controlled` 条件；后续比较应保持相同的 VM、前台、
后台场景和 9 轮重复设计。

## 3. Clean 执行记录

本轮正式结果的 `manifest.json` 显示：

- status：`completed`；
- setup：`S1-walt`；
- 场景：`B0-none`、`B3-continuous-4`、`B4-burst-sync-2`；
- 每场景 9 轮；
- kernel：`6.6.0-framertg-walt+`；
- demo 使用独立的 `build-clean-20261212` 构建目录。

原始 comparison JSON 和 `manifest.json` 保存在本目录的 `phase-a-s1/` 子目录；VM
上的完整 `runs/` 目录保留在 `/home/frametune/frametune-results/phase-a-S1-clean-20261212/`。

## 4. 解释和限制

1. S1 在 `B3-continuous-4` 上比 S2 更差：on-time 为 5.0%，request→submit p99
   为 47.99 ms，且有 5 个未提交请求和 22 个晚至少两个周期的帧。这个现象需要在
   S0、S1、S2 的同场景原始轮次上做配对统计，不能只看中位数差异。
2. `B4-burst-sync-2` 仍明显好于持续饱和竞争，说明后台负载的时间形态对结论有决定
   性影响。
3. 本轮只有 inactive 条件，没有 Frame RTG 控制组；S1 不能单独证明或否定 Frame RTG
   policy 的收益。
4. 当前只报告 9 轮中位数，尚未计算置信区间、配对检验和 Holm 多重比较校正；结果
   只能作为 setup-level 方向性证据，不能单独宣称统计显著。
