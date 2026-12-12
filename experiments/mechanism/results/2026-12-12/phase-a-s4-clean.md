# Phase A：S4 Frame RTG limit-on clean 结果

> 历史数据，仅供探索性比较；该 run 未按当前 VM baseline、源码包摘要和启动验证要求重新验收。


运行日期：2026-12-12

本轮按照[当前 Phase A 协议](../../../docs/experimental-protocol.md)
运行。S4 的配置为：

```text
CONFIG_SCHED_WALT=y
CONFIG_SCHED_RTG=y
CONFIG_SCHED_RTG_FRAME=y
CONFIG_SCHED_RTG_RT_THREAD_LIMIT=y
# CONFIG_SCHED_RTG_DEBUG is not set
CONFIG_LOCALVERSION="-framertg-clean"
```

启动后的 kernel 为 `6.6.0-framertg-clean+`，构建配置 SHA-256 为：

```text
1ebacaafd0626917d183cb9078b0e514c9250ae381ddd61bd8ff0469c032bb0d
```

固定前台为 `F2-steady-heavy`，每个场景分别运行 `default`（`P0-inactive`）和
`controlled`（`P1-frame-controlled`），每个条件 9 轮；warmup 500 ms，采样 3 s。
表中数值是 9 轮中位数；比例越高越好，miss、尾延迟和最长连续 miss 越低越好。

## 1. S4 default 与 controlled

| 场景 | on-time | deadline miss | unsubmitted | late ≥2 period | request→submit p99 | frame lateness p99 | 最大连续 miss | 后台 task/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0-none` default | 27.8% | 130 | 0 | 0 | 19.32 ms | 4.80 ms | 14 | — |
| `B0-none` controlled | 38.9% | 110 | 0 | 0 | 19.22 ms | 4.45 ms | 12 | — |
| `B3-continuous-4` default | 6.1% | 168 | 3 | 4 | 41.39 ms | 28.63 ms | 54 | 47,825 |
| `B3-continuous-4` controlled | 7.2% | 167 | 0 | 0 | 27.58 ms | 11.92 ms | 44 | 49,122 |
| `B4-burst-sync-2` default | 79.4% | 37 | 0 | 0 | 16.51 ms | 2.67 ms | 2 | 4,425 |
| `B4-burst-sync-2` controlled | 87.8% | 22 | 0 | 0 | 16.13 ms | 2.19 ms | 2 | 4,272 |

## 2. controlled 相对 default 的配对方向

配对差值按相同 repetition 计算，再取中位数；百分比的差值使用百分点。

| 场景 | on-time | request→submit p99 | frame lateness p99 | 最大连续 miss |
| --- | ---: | ---: | ---: | ---: |
| `B0-none` | +10.6 个百分点 | -0.07 ms | -0.39 ms | -2 |
| `B3-continuous-4` | +1.1 个百分点 | -10.93 ms | -15.03 ms | -10 |
| `B4-burst-sync-2` | +4.4 个百分点 | -0.48 ms | -0.39 ms | -1 |

`B3-continuous-4` 的后台吞吐中位数从 47,825 task/s 变为 49,122 task/s；由于
9 轮配对值波动较大，当前只报告这两个描述性中位数，不把它解释为稳定的吞吐收益。
`B4-burst-sync-2` 的后台吞吐中位数从 4,425 降到 4,272 task/s，约下降 3.5%。

## 3. 与 S3 clean 的关系

S3 与 S4 的唯一机制差异是 `CONFIG_SCHED_RTG_RT_THREAD_LIMIT`。在本轮 clean
结果中，S4 的 `B4-burst-sync-2` controlled on-time 为 87.8%，高于 S3 clean 的
80.6%；S4 的 `B3-continuous-4` controlled request→submit p99 为 27.58 ms，低于
S3 clean 的 28.83 ms。但这只是两个独立 setup 的中位数对照，不能替代相同 VM 状态
下的逐轮配对检验。

## 4. 解释和限制

1. S4 controlled 在三个场景都降低了 frame lateness p99；在持续竞争场景还消除了
   本轮的 `unsubmitted` 和 `late ≥2 period`，但 on-time 仍只有 7.2%，所以不能把
   结果描述成“解决了持续饱和竞争”。
2. `B4-burst-sync-2` 是本轮最清晰的正向场景：on-time 从 79.4% 提升到 87.8%，
   deadline miss 从 37 降到 22，request/frame 尾延迟也同步下降。
3. 本轮已经完成 clean smoke 和 3 个正式场景的完整 9 轮矩阵，`phase-a-s4-clean/`
   中的 `manifest.json` 状态为 `completed`，每个场景都有 18 条正式记录。
4. 当前仍只报告中位数和配对方向，尚未进行置信区间、配对统计检验和 Holm 多重比较
   校正，因此不能宣称统计显著。显著性判断要在 S0–S4 的完整配对数据齐全后统一进行。

原始 9 轮的完整 `runs/` 目录保留在 VM：
`/home/frametune/frametune-results/phase-a-S4-clean-20261212/`。
本地保留 `manifest.json`、`matrix.json` 和三个场景的 `comparison.json`。
