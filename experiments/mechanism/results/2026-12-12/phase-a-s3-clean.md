# Phase A：S3 Frame RTG limit-off clean 结果

> 历史数据，仅供探索性比较；该 run 未按当前 VM baseline、源码包摘要和启动验证要求重新验收。


运行日期：2026-12-12

本轮按照[当前 Phase A 协议](../../../docs/experimental-protocol.md)
运行。S3 的配置为：

```text
CONFIG_SCHED_WALT=y
CONFIG_SCHED_RTG=y
CONFIG_SCHED_RTG_FRAME=y
# CONFIG_SCHED_RTG_RT_THREAD_LIMIT is not set
# CONFIG_SCHED_RTG_DEBUG is not set
CONFIG_LOCALVERSION="-framertg-limitoff"
```

启动后的 kernel 为 `6.6.0-framertg-limitoff+`，构建配置 SHA-256 为：

```text
40ad6c80e3eee58bdf77427dd6ebb870258e5f1bc3d5b303c24a432f5bc5f504
```

固定前台为 `F2-steady-heavy`，每个场景分别运行 `default`（`P0-inactive`）和
`controlled`（`P1-frame-controlled`），每个条件 9 轮；warmup 500 ms，采样 3 s。
表中数值是 9 轮中位数；比例越高越好，miss、尾延迟和最长连续 miss 越低越好。

## 1. S3 default 与 controlled

| 场景 | on-time | deadline miss | unsubmitted | late ≥2 period | request→submit p99 | frame lateness p99 | 最大连续 miss | 后台 task/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0-none` default | 33.3% | 120 | 0 | 0 | 19.10 ms | 4.82 ms | 12 | — |
| `B0-none` controlled | 41.7% | 105 | 0 | 0 | 19.50 ms | 4.91 ms | 10 | — |
| `B3-continuous-4` default | 7.9% | 164 | 1 | 9 | 45.48 ms | 38.24 ms | 49 | 49,619 |
| `B3-continuous-4` controlled | 10.0% | 162 | 0 | 0 | 28.83 ms | 12.74 ms | 32 | 49,090 |
| `B4-burst-sync-2` default | 80.0% | 36 | 0 | 0 | 16.49 ms | 2.44 ms | 2 | 4,440 |
| `B4-burst-sync-2` controlled | 80.6% | 35 | 0 | 0 | 16.66 ms | 2.40 ms | 2 | 4,249 |

## 2. controlled 相对 default 的配对方向

配对差值按相同 repetition 计算，再取中位数；百分比的差值使用百分点。

| 场景 | on-time | request→submit p99 | frame lateness p99 | 最大连续 miss |
| --- | ---: | ---: | ---: | ---: |
| `B0-none` | +4.4 个百分点 | +0.54 ms | +0.57 ms | -3 |
| `B3-continuous-4` | +1.9 个百分点 | -15.88 ms | -24.00 ms | -15 |
| `B4-burst-sync-2` | +4.4 个百分点 | +0.33 ms | +0.09 ms | 0 |

`B3-continuous-4` 的后台吞吐中位数从 49,619 task/s 降到 49,090 task/s，约下降
1.1%；`B4-burst-sync-2` 从 4,440 降到 4,249 task/s，约下降 4.3%。这两个代价
目前只作为描述性结果，不把单轮配对差值当成稳定的吞吐结论。

## 3. 解释和限制

1. clean 的 S3 在 `B3-continuous-4` 上仍然降低了 request→submit p99、frame
   lateness p99 和最长连续 miss，并消除了本轮的 `late ≥2 period` 与
   `unsubmitted`；但 on-time 只从 7.9% 上升到 10.0%，收益弱于此前 debug-on
   历史结果，说明调试开关不能与性能结论混用。
2. `B0-none` 和 `B4-burst-sync-2` 的尾延迟没有改善，`controlled` 在空载场景的
   两个 p99 反而略高；Frame RTG 的收益不能从无竞争或 burst 场景外推。
3. 本轮已经完成 clean smoke 和 3 个正式场景的完整 9 轮矩阵，`phase-a-s3-clean/`
   中的 `manifest.json` 状态为 `completed`，每个场景都有 18 条正式记录。
4. 当前仍只报告中位数和配对方向，尚未进行置信区间、配对统计检验和 Holm 多重比较
   校正，因此不能宣称统计显著。显著性判断要在 S0–S4 的完整配对数据齐全后统一进行。

原始 9 轮的完整 `runs/` 目录保留在 VM：
`/home/frametune/frametune-results/phase-a-S3-clean-20261212/`。
本地保留 `manifest.json`、`matrix.json` 和三个场景的 `comparison.json`。
