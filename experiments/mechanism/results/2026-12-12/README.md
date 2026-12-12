# 2026-12-12 结果索引

本轮新协议的 Phase A 实测记录：

- [S0/S4 对照结果](phase-a-s0-s4.md)
- [S0 Vanilla clean 重跑结果](phase-a-s0-clean.md)
- [S1 WALT 结果](phase-a-s1.md)
- [S2 RTG core 结果](phase-a-s2.md)
- [S3 Frame RTG limit-off 结果](phase-a-s3.md)
- [S3 Frame RTG limit-off clean 重跑结果](phase-a-s3-clean.md)
- [S4 Frame RTG limit-on clean 结果](phase-a-s4-clean.md)
- [Phase A 统计汇总](phase-a-statistics.md)

正式交付目录：[frame-matrix](frame-matrix/README.md)

正式目录包含同一测试口径下的 Vanilla、Modified kernel 和 RTG policy 三张表。

以下文件是启用 `CONFIG_SCHED_RTG_RT_THREAD_LIMIT` 前的探索性 continuous-4
结果，仅保留作迁移历史，不再作为性能结论：

- `stock-vanilla.json`
- `rtg-round1.json`
- `rtg-round2.json`
