# Phase A 统计汇总（历史结果）

> 本报告来自旧 VM 执行流程；未记录统一黄金快照身份，且 S2 的 kernel 配置已知不符合新实验规范。仅作探索性历史证据，不作为新协议下的验收结论。


本报告由旧版 `tools/analyze_phase_a.py` 从五档 Phase A 的 `matrix.json` 生成。
所有 setup 都固定为 `F2-steady-heavy`、9 轮重复；S0–S2 比较 `default`，
S3/S4 另外比较 `default` 与 `controlled`。

## 统计口径

- setup ladder（S0→S1→S2→S3→S4）使用两组 9 轮数据的双侧精确标签置换检验。
- 同一 setup 的 P0→P1 使用相同 repetition 的双侧精确符号置换检验。
- p 值的检验统计量是均值差；表中 effect 是中位数差，更贴近主结果表的报告口径。
- Holm 校正在每个“setup × scene”的 8 个指标族内进行；因此这是局部显著性，
  不是把所有 setup、scene、metric 混成一个全局结论。跨全部 138 个检验时，
  没有指标在 Holm 校正后保持显著。
- `p < 0.05` 且 `Holm < 0.05` 才标记为“局部显著”；其余只能称为方向性变化。

## 局部显著结果

| scene | contrast | metric | median effect | p | Holm |
| --- | --- | --- | ---: | ---: | ---: |
| `no-background` | S3→S4 | on-time | -5.6 个百分点 | 0.0070 | 0.0492 |
| `no-background` | S3→S4 | deadline miss | +10.0 | 0.0070 | 0.0492 |
| `no-background` | S4 P0→P1 | on-time | +11.1 个百分点 | 0.0039 | 0.0273 |
| `no-background` | S4 P0→P1 | deadline miss | -20.0 | 0.0039 | 0.0273 |

## 全部对照的方向性摘要

下表列出每个 setup×scene 对照中，按中位数改善幅度最大的最多三个帧体验指标；
它们不是显著性筛选结果，`Holm` 列仍需结合上面的局部显著规则解释。

| scene | contrast | top directional metrics |
| --- | --- | --- |
| `no-background` | S0→S1 | deadline miss +4.0 (Holm 1.000), on-time -2.2 个百分点 (Holm 1.000), max consecutive miss -1.0 (Holm 1.000) |
| `no-background` | S1→S2 | deadline miss -3.0 (Holm 1.000), on-time +1.7 个百分点 (Holm 1.000), request→submit p99 -0.65 ms (Holm 1.000) |
| `no-background` | S2→S3 | deadline miss +2.0 (Holm 1.000), max consecutive miss +2.0 (Holm 1.000), on-time -1.1 个百分点 (Holm 1.000) |
| `no-background` | S3→S4 | deadline miss +10.0 (Holm 0.049), on-time -5.6 个百分点 (Holm 0.049), max consecutive miss +2.0 (Holm 1.000) |
| `no-background` | S3 P0→P1 | deadline miss -15.0 (Holm 0.082), on-time +8.3 个百分点 (Holm 0.082), max consecutive miss -2.0 (Holm 0.645) |
| `no-background` | S4 P0→P1 | deadline miss -20.0 (Holm 0.027), on-time +11.1 个百分点 (Holm 0.027), max consecutive miss -2.0 (Holm 1.000) |
| `continuous-4` | S0→S1 | background task/s -943 (Holm 1.000), max consecutive miss +19.0 (Holm 1.000), late >=2 period +15.0 (Holm 1.000) |
| `continuous-4` | S1→S2 | background task/s +1,345 (Holm 1.000), late >=2 period -14.0 (Holm 1.000), max consecutive miss -13.0 (Holm 1.000) |
| `continuous-4` | S2→S3 | background task/s -1,209 (Holm 1.000), frame lateness p99 +10.61 ms (Holm 1.000), max consecutive miss -5.0 (Holm 1.000) |
| `continuous-4` | S3→S4 | background task/s -1,794 (Holm 1.000), frame lateness p99 -9.61 ms (Holm 1.000), late >=2 period -5.0 (Holm 1.000) |
| `continuous-4` | S3 P0→P1 | background task/s -529 (Holm 1.000), frame lateness p99 -25.50 ms (Holm 0.156), max consecutive miss -17.0 (Holm 0.969) |
| `continuous-4` | S4 P0→P1 | background task/s +1,297 (Holm 1.000), frame lateness p99 -16.71 ms (Holm 0.094), request→submit p99 -13.80 ms (Holm 0.219) |
| `burst-sync` | S0→S1 | background task/s +96 (Holm 1.000), deadline miss -4.0 (Holm 1.000), on-time +2.2 个百分点 (Holm 1.000) |
| `burst-sync` | S1→S2 | deadline miss +3.0 (Holm 1.000), background task/s +3 (Holm 1.000), on-time -1.7 个百分点 (Holm 1.000) |
| `burst-sync` | S2→S3 | background task/s +8 (Holm 1.000), request→submit p99 -0.31 ms (Holm 1.000), frame lateness p99 -0.18 ms (Holm 1.000) |
| `burst-sync` | S3→S4 | background task/s -14 (Holm 1.000), deadline miss +1.0 (Holm 1.000), on-time -0.6 个百分点 (Holm 1.000) |
| `burst-sync` | S3 P0→P1 | background task/s -190 (Holm 0.531), deadline miss -1.0 (Holm 0.711), on-time +0.6 个百分点 (Holm 0.711) |
| `burst-sync` | S4 P0→P1 | background task/s -153 (Holm 1.000), deadline miss -15.0 (Holm 0.250), on-time +8.3 个百分点 (Holm 0.250) |

## 结论边界

1. 严格按全局多重比较校正，当前没有可以宣称为统计显著的 setup×scene×metric。
2. 在预先限定为单个 setup×scene 对照的局部指标族内，S3→S4 在 `B0-none` 的
   on-time 和 deadline miss，以及 S4 的 `B0-none` P0→P1，在本轮达到 Holm<0.05；
   这些结论不能外推到所有场景，也不能替代后续跨天复现实验。
3. `B3-continuous-4` 上 S3/S4 的 controlled 条件对 request/frame 尾延迟和连续
   miss 有明显方向性改善，但当前样本量下未通过局部 Holm 校正；应作为下一轮
   重复实验的重点，而不是写成已证实显著。
4. 后台 task/s 必须作为代价指标同时报告；只要帧指标改善而后台吞吐下降，就不能
   把该 setup 归类为无代价优化。
