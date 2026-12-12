# Phase A：S3 Frame RTG limit-off 结果

运行日期：2026-12-12

本轮在 Parallels openEuler ARM64 VM 中运行，kernel 为
`6.6.0-framertg-limitoff+`，配置为：

```text
CONFIG_SCHED_WALT=y
CONFIG_SCHED_RTG=y
CONFIG_SCHED_RTG_FRAME=y
# CONFIG_SCHED_RTG_RT_THREAD_LIMIT is not set
```

固定前台为 `F2-steady-heavy`，每个场景分别运行 `default`（inactive）和
`controlled`（active Frame RTG policy），每个条件 9 轮；warmup 500 ms，采样 3 s。
表中数值是 9 轮中位数，百分比越高越好，miss、尾延迟和最长连续 miss 越低越好。

## 1. S3 default 与 controlled

| 场景 | on-time | deadline miss | unsubmitted | late ≥2 period | request→submit p99 | frame lateness p99 | 最大连续 miss | 后台 task/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0-none` default | 70.6% | 53 | 0 | 0 | 17.45 ms | 3.39 ms | 4 | — |
| `B0-none` controlled | 78.5% | 38 | 0 | 0 | 17.89 ms | 2.68 ms | 3 | — |
| `B3-continuous-4` default | 0.9% | 146 | 9 | 9 | 97.56 ms | 90.97 ms | 86 | 50,510 |
| `B3-continuous-4` controlled | 21.7% | 141 | 0 | 0 | 29.08 ms | 13.03 ms | 19 | 49,190 |
| `B4-burst-sync-2` default | 83.3% | 30 | 0 | 0 | 15.73 ms | 2.12 ms | 3 | 4,735 |
| `B4-burst-sync-2` controlled | 83.9% | 29 | 0 | 0 | 16.35 ms | 2.66 ms | 2 | 4,548 |

## 2. controlled 相对 default

配对差值按相同 repetition 计算，再取中位数；由于比例和计数的中位数不是线性
运算，表中的差值不一定等于两列中位数的直接相减。

| 场景 | on-time 配对差值 | request p99 配对差值 | frame lateness p99 配对差值 | 最大连续 miss 配对差值 | 后台 task/s 配对差值 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `B0-none` | +4.44 个百分点 | -0.66 ms | -0.91 ms | -1 | — |
| `B3-continuous-4` | +16.11 个百分点 | -68.47 ms | -71.36 ms | -63 | -2,108 |
| `B4-burst-sync-2` | -2.22 个百分点 | +0.40 ms | +0.16 ms | 0 | -240 |

## 3. 解释和限制

1. S3 在 `B3-continuous-4` 上出现最明显的正向结果：controlled 大幅降低
   request/frame 尾延迟，并消除本轮的 unsubmitted 与 late ≥2 period；代价是后台
   吞吐约下降 4.2%。
2. `B0-none` 只有轻度改善，request p99 反而略升；这说明 Frame RTG 的收益主要
   出现在前后台竞争时，不能从空载场景外推。
3. `B4-burst-sync-2` 没有稳定收益，controlled 的尾延迟略差；burst 场景和持续
   竞争场景应分开报告。
4. 本轮仍未计算置信区间、配对检验和 Holm 多重比较校正，因此以上是方向性结果，
   不能单独宣称统计显著。
5. S3 与 S4 的差别是 `CONFIG_SCHED_RTG_RT_THREAD_LIMIT` 是否启用；要判断该
   limit 的独立影响，仍需在完全相同的 VM 状态下完成配对的 setup-level 比较。

原始 9 轮 `comparison.json` 保存在同目录的 `phase-a-s3/` 子目录；VM 上的完整
`runs/` 目录保留在 `/home/frametune/frametune-results/phase-a-S3-20261212/`。
