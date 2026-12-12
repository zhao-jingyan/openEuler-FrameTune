# 参考资料

## 固定源码

- openEuler kernel：`5078a3a23a1e1825ec136485173ec98668cdd640`
- OpenHarmony kernel：`05abe5cb2815cc7a2ebb64669a347884db467f6d`
- OpenHarmony `frame_aware_sched`：`30a8af7c06770211690c1f44a522a530279cc542`

关键 OpenHarmony 提交：

- `3aba94a0`：WALT 基础
- `a74ad38c`：Frame RTG
- `15628b32`：Frame RTG 修复

## 官方文档

- [OpenHarmony frame_aware_sched README](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/README_zh.md)
- [OpenHarmony RTG 内核文档](https://gitee.com/openharmony/docs/blob/master/zh-cn/device-dev/kernel/kernel-standard-sched-rtg.md)
- [Linux tracefs](https://docs.kernel.org/trace/ftrace.html)
- [Qt Quick Window](https://doc.qt.io/qt-6/qquickwindow.html)

## 证据边界

OpenHarmony 文档描述了分组、负载预测、优选 CPU cluster、调频和关键线程优先供给，但没有在该仓库提供可复核的 A/B 性能、功耗或公平性数据。本项目在 openEuler 上的实验数据见 [RTG 内核迁移](rtg-kernel-migration.md)。
