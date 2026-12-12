# FrameTune 第一阶段状态

权威路线见[实验重置计划](docs/experiment-reset-plan.md)，唯一 setup/bench/metric 口径见[实验协议](docs/experimental-protocol.md)。

## 当前进度

- [x] 固定 Phase A v1：五档 kernel setup；S3/S4 各含 default/controlled policy；F2 前台与三种后台场景；每格 9 次。
- [x] 标记旧结果为历史探索数据，并整理初步方向性比较。
- [x] 增加按启动证据、环境探针、源码包和 bench 摘要留档的单 setup 执行脚本。
- [x] 为重装前 VM 建立回退快照；定制 openEuler ISO 正在自动安装。
- [ ] 完成 SSH、软件包、图形、源码构建和快照恢复验收。
- [ ] 重建全部五档 kernel setup；尤其重建 debug-off 的 S2 并更新其摘要。
- [ ] 建立包含全部 setup 的实验黄金快照，证明每次恢复的 VM/boot 身份一致。
- [ ] 在同一快照、源码包和 bench 口径下跑完五档 setup，再生成新统计报告。

## 结论准入

VM 身份、启动 kernel/config、源码包摘要或 bench 版本任一项不一致，该 run 不进汇总。结论须同时报告帧截止主指标、尾部指标和后台吞吐；软件 `FRAME_SUBMIT` 截止不能称为真实显示掉帧。没有跨环境复跑前，不宣布全局最佳 setup。
