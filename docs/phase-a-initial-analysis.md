# Phase A 初步比较（历史数据）

> 这份比较复用 2026-12-12 已归档的 Phase A 结果，不是本轮干净 VM 上的新跑数。新执行入口和接受规则见[实验协议](experimental-protocol.md)。历史结果的 setup/VM 身份没有满足新规，不能作为最终结论。

## setup 对比观察

既有统计覆盖 S0–S4、`F2-steady-heavy`、无后台/4 路持续竞争/同步突发，每个条件 9 次。各轮来自同一轮旧实验流程，但没有统一的黄金快照身份；S2 内核还被发现 `CONFIG_SCHED_RTG_DEBUG=y`，违反性能 setup 约定，需重建。因此数值仅用于确定后续重点。

- **S0→S1（WALT）**、**S1→S2（RTG core）**、**S2→S3（Frame RTG limit-off）**：三个场景均未显示经局部 Holm 校正后稳定的差异；S2 的 config 问题进一步限制了 S1/S2/S3 的归因。
- **S3→S4（limit 开关）**：无后台场景中 S4 的 on-time 中位数低 5.6 个百分点、miss 多 10 帧，局部 Holm=0.049；该差异说明不能把 limit 开关视为无成本改进。其余场景无显著差异。
- **Frame RTG policy（P0→P1）**：S4 无后台时 on-time 中位数高 11.1 个百分点、miss 少 20 帧，局部 Holm=0.027；但连续 4 worker 下尾延迟改善只有方向性信号（request→submit p99 −13.80 ms，Holm=0.219；frame lateness p99 −16.71 ms，Holm=0.094）。同步 burst 没有校正后显著差异。
- 连续竞争下后台吞吐也变化：S3 policy 的 task/s 中位数下降 529，S4 policy 上升 1,297。方向不一致，需同时复测帧收益和公平性成本。

## 初步结论

目前没有可推荐的全局最佳 setup。旧结果的主要价值是提出两个待验证假设：Frame RTG policy 可能改善部分场景的帧截止尾部；`RT_THREAD_LIMIT` 可能改变无负载与饱和竞争下的权衡。新一轮必须在同一黄金快照、同一源码包和冻结 bench 下复跑五档 setup，特别先重建 S2；旧结果不与新轮次合并。

所有“miss”均是基于 `FRAME_SUBMIT` 的**软件帧截止未达成**，不是显示设备报告的真实掉帧。

## 原始证据

- [Phase A 历史统计表](../experiments/mechanism/results/2026-12-12/phase-a-statistics.md)
- [S0 vanilla 历史基线](../experiments/mechanism/results/2026-12-12/phase-a-s0-clean.md)
- [S3 / S4 clean 重跑与矩阵](../experiments/mechanism/results/2026-12-12/phase-a-s3-clean.md)
- [S4 历史结果](../experiments/mechanism/results/2026-12-12/phase-a-s4-clean.md)
