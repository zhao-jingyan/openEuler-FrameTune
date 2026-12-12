# Phase A：S0 与 S4 对照结果

运行日期：2026-12-12

本轮实验在 Parallels openEuler ARM64 VM 中完成，固定前台为
`F2-steady-heavy`，每个场景 9 轮。

- `S0-vanilla`：stock kernel
  `6.6.0-132.0.0.111.oe2403sp3.aarch64`，只运行 `default`。
- `S4-frame-rtg-limit`：`6.6.0-framertg+`，分别运行 `default`（inactive）和
  `controlled`（active Frame RTG policy）。
- 采样时长：warmup 500 ms，采样 3 s。
- 显示：Xvfb `:99`，1024×768。
- 原始结果保存在 VM 的
  `/home/frametune/frametune-results/` 下：

  - `phase-a-S0-no-background-20261212`
  - `phase-a-S0-continuous-4-20261212`
  - `phase-a-S0-burst-sync-20261212`
  - `phase-a-S4-no-background-20261212`
  - `phase-a-S4-continuous-4-20261212`
  - `phase-a-S4-burst-sync-20261212`

## 1. S0 vanilla 与 S4 inactive

表中数值是 9 轮的中位数。百分比指标越高越好；miss、unsubmitted、尾延迟和最长
连续 miss 越低越好。

| 场景 | Setup | on-time | deadline miss | unsubmitted | late ≥2 period | request→submit p99 | frame lateness p99 | 最大连续 miss | 后台 task/s |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `B0-none` | S0 vanilla | 75.6% | 24.4% | 0.0% | 0.0% | 16.84 ms | 2.32 ms | 3 | — |
| `B0-none` | S4 inactive | 70.0% | 30.0% | 0.0% | 0.0% | 17.33 ms | 2.71 ms | 3 | — |
| `B3-continuous-4` | S0 vanilla | 10.8% | 89.2% | 0.56% | 1.14% | 35.72 ms | 20.51 ms | 34 | 50,065 |
| `B3-continuous-4` | S4 inactive | 8.3% | 91.7% | 0.0% | 0.0% | 28.13 ms | 14.18 ms | 42 | 50,674 |
| `B4-burst-sync-2` | S0 vanilla | 91.7% | 8.3% | 0.0% | 0.0% | 20.14 ms | 5.37 ms | 3 | 4,385 |
| `B4-burst-sync-2` | S4 inactive | 98.9% | 1.1% | 0.0% | 0.0% | 15.15 ms | 0.18 ms | 1 | 4,048 |

## 2. S4 inactive 与 active policy

同一 S4 kernel 内，`controlled - default` 的中位数差值如下。这里只用于观察
Frame RTG policy 的方向，不能把它解释成 kernel setup 的差异。

| 场景 | on-time 差值 | deadline miss 差值 | request→submit p99 差值 | frame lateness p99 差值 | 后台 task/s 差值 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `B0-none` | +3.33 个百分点 | -6 帧 | -0.32 ms | -0.16 ms | — |
| `B3-continuous-4` | -2.78 个百分点 | 未单独汇总 | +3.18 ms | -0.14 ms | -1,088 |
| `B4-burst-sync-2` | +0.44 个百分点 | 0 帧 | -0.69 ms | 0 ms | +96 |

## 3. 当前可得结论

1. 结果高度依赖场景和指标，不能给 S4 一个脱离场景的总排名。
2. `B4-burst-sync-2` 是目前最清晰的正向场景：S4 inactive 相对 S0 同时提高
   on-time，并显著降低 request/frame 尾延迟。
3. `B3-continuous-4` 中，S4 的 request/frame 尾延迟和后台吞吐较好，但 on-time
   比例略低、最长连续 miss 更长；这属于指标间 trade-off，不能只报 p99。
4. `B0-none` 中 S0 vanilla 略优于 S4 inactive，说明完整 RTG kernel 本身没有
   普遍收益。
5. 这些结果还没有做跨 setup 的置信区间、配对检验和多重比较校正，因此只能作为
   Phase A 的方向性证据，不能宣称统计显著优化。

## 4. 尚未完成的 setup

当前 VM 只安装了 stock kernel 和完整 `6.6.0-framertg+` kernel。尚未有可启动、可
核验的独立内核档位：

- `S1-walt`
- `S2-rtg-core`
- `S3-frame-rtg`

因此本轮没有用同一个完整 RTG kernel 伪装成这三档。下一步需要根据
[实验方案](../../../../docs/experimental-protocol.md) 分别构建和安装 ablation kernel，
然后在相同三类场景上补齐矩阵。
