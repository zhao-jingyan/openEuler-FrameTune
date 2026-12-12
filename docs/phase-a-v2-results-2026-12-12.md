# Phase A v2 首轮结果与初步比较

## 批次身份

- 批次：`phase-a-v2-20261212`；五档均从 Parallels golden snapshot `phase-a-v2-runner-golden-20261212-4c85e46`（`9edff75c-fe5f-47a6-909f-abf5776b0e58`）恢复。
- VM UUID：`af9fb72b-a54e-4c12-8620-4a57777000be`；每档使用独立 boot ID。
- 源码包 revision：`4c85e4649dfd304d201e9989640ec16b5072a8ec`；SHA-256：`fb3b75db5f5eb658249b14fa26796cc84ed978cf565495e0868108421453cb53`。
- bench 配置 SHA-256：`bd75286efc2cd968aede04c108c7b3735cadba0d2187cf7e5b48f25bf17ce824`；demo SHA-256：`2e0d478a8c7952115734c876f40fb6a215af830c50c5ec447218367f9b0e0a6b`。
- 每个 setup 的三种 scene 均有 9 轮；S0–S2 各 27 轮，S3/S4 各 54 轮，总计 189 轮。S0–S2 运行 default；S3/S4 运行 default 与 controlled。
- 五档启动验收、原始矩阵、环境探针和运行 manifest 均通过；矩阵及环境文件摘要与 run manifest 一致。有效 CPU 均为 `[0,1,2,3]`，setup 间 CPU、cgroup 和已加载模块环境一致。
- 原始证据和失败尝试记录保存在被 Git 忽略的 `results/phase-a-v2-20261212/`；自动统计结果见该目录的 `phase-a-analysis.md`。只将结论和冻结身份纳入本报告，不把原始 run 数据提交进 Git。

## 逐 setup × scene 的中位数

每个单元先按轮计算，再对 9 轮取中位数。按时率、未提交率和晚至少两周期比例为百分比；两项 p99 为毫秒；后台吞吐为 task/s。`—` 表示无后台 worker。

| setup | scene | policy | 按时率 | 未提交率 | 晚≥2周期 | frame lateness p99 | request→submit p99 | 最长连续 miss | 后台 task/s |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| S0-matched | 无后台 | default | 71.9% | 0.00% | 0.00% | 6.89 | 22.30 | 3 | — |
| S0-matched | 持续 4 路 | default | 7.0% | 1.16% | 11.80% | 37.04 | 43.60 | 67 | 49,668 |
| S0-matched | 同步 burst | default | 90.0% | 0.00% | 0.00% | 3.37 | 17.41 | 1 | 5,218 |
| S1-walt | 无后台 | default | 74.4% | 0.00% | 0.00% | 4.96 | 19.16 | 2 | — |
| S1-walt | 持续 4 路 | default | 8.8% | 1.12% | 10.73% | 36.76 | 45.77 | 66 | 49,412 |
| S1-walt | 同步 burst | default | 90.0% | 0.00% | 0.00% | 4.77 | 18.65 | 2 | 5,221 |
| S2-rtg-core | 无后台 | default | 72.8% | 0.00% | 0.00% | 4.84 | 19.24 | 2 | — |
| S2-rtg-core | 持续 4 路 | default | 10.4% | 0.00% | 0.00% | 13.29 | 29.17 | 34 | 50,660 |
| S2-rtg-core | 同步 burst | default | 91.1% | 0.00% | 0.00% | 3.61 | 17.61 | 2 | 5,219 |
| S3-frame-rtg | 无后台 | default | 75.0% | 0.00% | 0.00% | 4.24 | 19.10 | 2 | — |
| S3-frame-rtg | 无后台 | controlled | 76.1% | 0.00% | 0.00% | 4.21 | 18.52 | 3 | — |
| S3-frame-rtg | 持续 4 路 | default | 7.4% | 0.56% | 2.78% | 26.12 | 33.77 | 35 | 49,562 |
| S3-frame-rtg | 持续 4 路 | controlled | 13.6% | 0.00% | 0.00% | 12.33 | 27.98 | 28 | 49,573 |
| S3-frame-rtg | 同步 burst | default | 76.7% | 0.00% | 0.00% | 5.24 | 19.41 | 3 | 5,189 |
| S3-frame-rtg | 同步 burst | controlled | 79.4% | 0.00% | 0.00% | 6.49 | 20.07 | 2 | 5,087 |
| S4-frame-rtg-limit | 无后台 | default | 44.4% | 0.00% | 0.00% | 7.46 | 22.07 | 6 | — |
| S4-frame-rtg-limit | 无后台 | controlled | 51.1% | 0.00% | 0.00% | 5.47 | 18.80 | 5 | — |
| S4-frame-rtg-limit | 持续 4 路 | default | 6.1% | 2.82% | 9.04% | 35.50 | 45.69 | 61 | 46,703 |
| S4-frame-rtg-limit | 持续 4 路 | controlled | 8.9% | 0.00% | 0.00% | 13.24 | 28.81 | 45 | 47,816 |
| S4-frame-rtg-limit | 同步 burst | default | 90.0% | 0.00% | 0.00% | 4.82 | 18.92 | 2 | 5,192 |
| S4-frame-rtg-limit | 同步 burst | controlled | 90.6% | 0.00% | 0.00% | 5.03 | 18.70 | 2 | 5,083 |

## 初步观察

1. **匹配基线消除了旧批次最主要的对照混杂。** S0-matched 与 S1–S4 共用 kernel source revision、localmodconfig 基础配置和构建流程；发行版 Vanilla 留作平台参考，不参与本表 setup 梯比较。S0→S1 在持续 4 路场景的按时率从 7.0% 到 8.8%，但置换检验没有显著信号，暂时只能视为方向性变化。
2. **RTG core 在持续竞争下出现较强的方向性改善。** S1→S2 的 frame lateness p99 中位数从 36.76 ms 降至 13.29 ms，最长连续 miss 从 66 降至 34，未提交率中位数降为 0；后台吞吐中位数上升约 1,248 task/s。分析器未将这些 setup 梯变化标记为局部显著，需复跑确认。
3. **S3 default 的表现依赖 scene。** 相较 S2，持续竞争下晚至少两周期比例从 0.00% 升至 2.78%，超期 p99 从 13.29 ms 升至 26.12 ms；同步 burst 按时率则从 91.1% 降至 76.7%，这项经局部 Holm 校正后达到显著。该反向结果说明不能用单一压力场景概括 RTG 效果。
4. **S4 limit-on default 有明显场景代价。** S3→S4 在无后台场景的按时率中位数下降 30.6 个百分点（局部显著）；持续竞争下按时率也由 7.4% 降至 6.1%，最长连续 miss 上升。S4 controlled 相对 default 在无后台按时率提高 6.7 个百分点、持续竞争下提高 2.8 个百分点，但持续竞争下按时率仍只有 8.9%，且连续 miss 中位数为 45，不能据此认为已解决卡顿。
5. **同步 burst 中 S4 default 恢复到约 90% 按时率。** S2→S3 按时率下降 14.4 个百分点，S3→S4 上升 13.3 个百分点，两项均被局部校正标为显著；这进一步表明 setup 排名与 scene 相关。

统计表使用两组均值差作置换检验，效应量报告中位数差；Holm 只在每个 setup×scene 的 8 个指标族内调整。自动报告中未校正跨全部 setup、scene 和 metric 的全局多重比较。局部统计信号不等于工程收益，尚需同时看尾延迟、连续 miss 与后台吞吐。

## 结论边界

- 这是一台 Parallels VM、一个冻结 bench、同一日的一轮实验；还没有跨日重复，不能声称结果已经稳定或存在全局最佳 setup。
- `FRAME_SUBMIT` 衡量软件提交截止，不代表显示器实际 presentation feedback。无后台场景的 `background_tasks_per_s` 为空是预期情况。
- 运行脚本曾因矩阵 setup registry 未登记 `S0-matched` 而产生一次失败尝试；失败证据单独保存在 `S0-matched-cli-rejected/`，未纳入 189 轮正式数据。修复后的五档全部完成并通过分析器完整性检查。
- 旧批次 `phase-a-20261212-clean` 继续作为 stock Vanilla 平台参考探索结果保存；旧批次和本 v2 结果不合并。

## 下一步

在不更改 bench、metrics、内核配置梯或 VM snapshot 的前提下，跨日独立重复同一五档矩阵。若方向可复现，再针对持续竞争中的 S2/S3 和 S4 controlled 做机制归因与调优；先报告收益与吞吐代价，再决定是否进入下一阶段。
