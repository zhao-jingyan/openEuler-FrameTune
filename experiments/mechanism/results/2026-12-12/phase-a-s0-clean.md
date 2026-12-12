# Phase A：S0 Vanilla clean 重跑结果

> 历史数据，仅供探索性比较；该 run 未按当前 VM baseline、源码包摘要和启动验证要求重新验收。


运行日期：2026-12-12

本轮按照 [当前 Phase A 协议](../../../docs/experimental-protocol.md)
运行。VM 为 Parallels openEuler ARM64，stock kernel 为
`6.6.0-132.0.0.111.oe2403sp3.aarch64`。固定前台为 `F2-steady-heavy`，运行
`P0-inactive`（CLI 中的 `default`），每个场景 9 轮；warmup 500 ms，采样 3 s。
表中数值是 9 轮中位数，比例越高越好，miss、尾延迟和最长连续 miss 越低越好。

## 1. S0 Phase A

| 场景 | on-time | deadline miss | unsubmitted | late ≥2 period | request→submit p99 | frame lateness p99 | 最大连续 miss | 后台 task/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0-none` | 35.0% | 117 | 0 | 0 | 19.75 ms | 5.15 ms | 11 | — |
| `B3-continuous-4` | 6.7% | 167 | 1 | 7 | 37.63 ms | 24.18 ms | 48 | 50,425 |
| `B4-burst-sync-2` | 79.4% | 37 | 0 | 0 | 16.79 ms | 2.53 ms | 2 | 4,333 |

## 2. Clean 执行记录

本轮正式结果的 `manifest.json` 显示：

- status：`completed`；
- setup：`S0-vanilla`；
- 场景：`B0-none`、`B3-continuous-4`、`B4-burst-sync-2`；
- 每场景 9 轮；
- stock kernel：`6.6.0-132.0.0.111.oe2403sp3.aarch64`；
- demo 使用独立的 `build-clean-20261212` 构建目录。

这是按照新 runbook 重新获得的 Vanilla 基线。此前的 `frame-matrix/vanilla-matrix.json`
和 `phase-a-s0-s4.md` 保留为历史结果，不与本 clean run 混写。

原始 comparison JSON 和 `manifest.json` 保存在本目录的 `phase-a-s0/` 子目录；VM
上的完整 `runs/` 目录保留在 `/home/frametune/frametune-results/phase-a-S0-clean-20261212/`。

## 3. 解释和限制

1. `B3-continuous-4` 是 stock kernel 下的主要压力点：on-time 仅 6.7%，但仍有
   1 个未提交请求和 7 个晚至少两个周期的帧。
2. `B4-burst-sync-2` 的尾延迟和 miss 明显低于持续饱和竞争，因此后续结论必须按
   后台时间形态分别报告。
3. 本轮只有 default 条件；S0 不具备 Frame RTG policy，因此没有 controlled 条件。
4. 当前只报告 9 轮中位数，尚未计算置信区间、配对检验和 Holm 多重比较校正；结果
   只能作为 clean baseline，不能单独宣称统计显著。
