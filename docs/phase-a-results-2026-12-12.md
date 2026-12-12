# Phase A 正式批次结果与初步分析

> **历史探索批次，不是 Phase A v2 的匹配 setup 梯结果。** 本批次的 `S0 Vanilla` 使用发行版
> kernel，与 S1–S4 共用基础配置相比有 2,539 个配置项差异。下表仍如实保存原始数据，但其中
> S0→S1 不可解释为 WALT 的独立影响；S1–S4 旧数据也不能与新的 S0-matched 批次拼接。

## 批次身份与完整性

- 批次：`phase-a-20261212-clean`；Parallels VM UUID `af9fb72b-a54e-4c12-8620-4a57777000be`。
- 每档都从黄金快照 `phase-a-golden-20261212`（`fec85adc-3ebd-44fd-b0f6-a0fa797974a9`）恢复后启动；五档 boot ID 各不相同，避免同一启动状态串档。
- 源码归档 SHA-256：`28ba7a656c6fedc0a9038b2f5f17da7f9d3799ebcfc34ce07265e5064fac8ff3`；bench 配置 SHA-256：`bd75286efc2cd968aede04c108c7b3735cadba0d2187cf7e5b48f25bf17ce824`。
- 每档三场景都完成 9 轮；S0–S2 共 27 轮/档，S3/S4 各 54 轮/档（default、controlled）。所有记录均通过 `performance_comparison` eligibility；matrix、环境探针、启动证据和源码包 SHA 均与 run manifest 相符。
- 五档有效 CPU 均为 `[0,1,2,3]`，加载模块清单相同（74 项），cgroup 控制器和进程归属语义相同。cgroup 行的控制器编号顺序会随启动变化，所以分析器按控制器名称和归属路径比较，不按编号比较。
- run 结束后 VM 已恢复到黄金快照，运行 Vanilla 默认内核；`:99` Xvfb socket 和 demo/matrix 进程均不存在。

逐轮原始结果、环境探针、启动验证和自动统计表保存在[批次证据目录](../results/phase-a-20261212-clean/)。自动统计表为 [phase-a-analysis.md](../results/phase-a-20261212-clean/phase-a-analysis.md)。历史结果仍独立保留，不与本批次合并。

## 逐 setup × scene 中位数

帧指标来自每轮的 180 次软件帧请求。`按时率`和`截止 miss`互为补数；p99 是先按轮计算，再对 9 轮取中位数。后台吞吐单位为 task/s。

| setup | scene | policy | 按时率 | 未提交率 | frame lateness p99 | request→submit p99 | 最长连续 miss | 后台吞吐 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| S0 Vanilla | 无后台 | default | 75.0% | 0.00% | 4.87 ms | 19.16 ms | 2 | — |
| S0 Vanilla | 4 路持续竞争 | default | 13.3% | 1.69% | 34.41 ms | 41.73 ms | 39 | 53,425 |
| S0 Vanilla | 同步 burst | default | 88.9% | 0.00% | 3.35 ms | 17.51 ms | 2 | 5,208 |
| S1 WALT | 无后台 | default | 75.0% | 0.00% | 3.75 ms | 17.81 ms | 2 | — |
| S1 WALT | 4 路持续竞争 | default | 6.9% | 5.33% | 40.24 ms | 49.78 ms | 66 | 53,202 |
| S1 WALT | 同步 burst | default | 90.6% | 0.00% | 3.01 ms | 17.03 ms | 2 | 5,183 |
| S2 RTG core | 无后台 | default | 73.3% | 0.00% | 4.04 ms | 18.45 ms | 3 | — |
| S2 RTG core | 4 路持续竞争 | default | 7.8% | 2.26% | 37.29 ms | 45.76 ms | 56 | 48,493 |
| S2 RTG core | 同步 burst | default | 89.8% | 0.00% | 3.14 ms | 17.61 ms | 2 | 5,150 |
| S3 Frame RTG | 无后台 | default | 73.3% | 0.00% | 4.82 ms | 19.43 ms | 3 | — |
| S3 Frame RTG | 无后台 | controlled | 78.9% | 0.00% | 3.76 ms | 18.35 ms | 2 | — |
| S3 Frame RTG | 4 路持续竞争 | default | 8.0% | 0.00% | 20.70 ms | 33.64 ms | 48 | 47,266 |
| S3 Frame RTG | 4 路持续竞争 | controlled | 8.3% | 0.00% | 15.92 ms | 31.64 ms | 43 | 43,077 |
| S3 Frame RTG | 同步 burst | default | 89.9% | 0.00% | 4.02 ms | 18.34 ms | 2 | 5,242 |
| S3 Frame RTG | 同步 burst | controlled | 92.8% | 0.00% | 2.48 ms | 17.36 ms | 1 | 5,143 |
| S4 Frame RTG + limit | 无后台 | default | 72.8% | 0.00% | 4.98 ms | 20.21 ms | 3 | — |
| S4 Frame RTG + limit | 无后台 | controlled | 75.6% | 0.00% | 5.53 ms | 19.49 ms | 2 | — |
| S4 Frame RTG + limit | 4 路持续竞争 | default | 5.5% | 0.00% | 18.89 ms | 33.92 ms | 79 | 47,511 |
| S4 Frame RTG + limit | 4 路持续竞争 | controlled | 19.4% | 0.00% | 12.70 ms | 28.35 ms | 32 | 47,975 |
| S4 Frame RTG + limit | 同步 burst | default | 91.1% | 0.00% | 4.60 ms | 18.80 ms | 2 | 5,147 |
| S4 Frame RTG + limit | 同步 burst | controlled | 91.7% | 0.00% | 4.55 ms | 18.48 ms | 2 | 5,212 |

## 初步观察

1. **WALT-only 在 4 路持续竞争场景明显恶化。** S0→S1 的按时率中位数从 13.3% 降到 6.9%，未提交率从 1.69% 升到 5.33%，p99 和最长连续 miss 也上升。分析器在该场景报告若干指标通过 setup×scene 内 Holm 校正；这是本批次局部证据，提示后续优先复核 S1 配置和负载交互。
2. **加入 RTG core 后，吞吐有代价，帧体验仅部分恢复。** S1→S2 持续竞争吞吐中位数降低约 4,709 task/s，按时率只从 6.9% 到 7.8%；晚至少两周期和未提交比例改善，但连续 miss 仍长达 56 帧。不能把这一档概括为整体更好。
3. **Frame RTG limit-off 的默认档在持续竞争下改善尾部，但不确定性仍大。** S2→S3 的 frame lateness p99 中位数由 37.29 ms 降到 20.70 ms，分析器未将这项标为局部显著。controlled 条件进一步把 p99 降到 15.92 ms，但后台吞吐从 47,266 降至 43,077 task/s，需同时权衡前后台。
4. **limit-on 的效果依赖 policy。** S4 default 在持续竞争下按时率为 5.5%、最长连续 miss 为 79；controlled 后分别为 19.4% 和 32，吞吐中位数约 47,975 task/s。controlled 的按时率提升为方向性信号（自动报告 Holm=0.082），尚未达到预设 0.05 阈值，不能据此宣布 S4 控制策略胜出。
5. **同步 burst 相对稳定。** 多数 setup 的按时率在 88.9%–91.1%；S3 controlled 为 92.8%，相对 S3 default 提升 2.9 个百分点且通过本地指标族校正，但其余 setup 梯差异没有形成一致证据。

## 结论边界与下一步

- 这是一批 VM、一个冻结 bench、每格 9 轮的初步证据；同日同快照可控了主要输入，但尚无独立日期复跑，不能声称跨运行稳定或有全局最佳 setup。
- 自动置换检验以均值差计算 p 值、以中位数差报告 effect；Holm 在每个 setup×scene 的指标族内校正，没有覆盖全部 setup、场景和指标的全局比较。未显著不代表相同，局部显著也不代表工程收益。
- `FRAME_SUBMIT` 代表软件帧提交截止，不是实际显示 presentation feedback；`frame lateness p99` 只对已提交帧计算，必须与未提交率、miss 和连续 miss 一起读。
- `CONFIG_SYSTEM_TRUSTED_KEYS` 在 S1–S4 统一置空以适配固定源码树缺失的发行版证书；该项与 S0 的受控构建差异已记录，后续对外结论需带上这一限制。
- S0 连续竞争场景记录到 32 次未提交请求（跨 9 轮合计），S1 为 110 次；这不是丢失的测试记录，而是 workload 运行时未提交帧，已进入 `frame_unsubmitted_rate`。每轮性能 eligibility 均为 true。

建议先复核 S1 在持续竞争中的回归和 S4 controlled 的大幅方向性改善，再独立重跑整批 Phase A；本批次数据和自动分析保留原样，不与历史数据拼接。
