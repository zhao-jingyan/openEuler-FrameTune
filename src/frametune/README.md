# FrameTune RTG

当前实现提供 openEuler Frame RTG 的用户态控制接口：

- 打开 `/proc/self/sched_rtg_ctrl`；
- 启用和关闭 RTG；
- 创建和销毁 RTG 组；
- 添加线程并设置 VIP/普通类型；
- 设置帧率和优先级属性；
- 开始帧、设置阶段 margin、结束帧；
- 查询线程当前组和 RTG 全局状态。

主要文件：

```text
include/frametune/linux_rtg.hpp
backend/linux_rtg.cpp
```

`BEGIN_FRAME` 和 `END_FRAME` 依据调用线程当前所属 RTG 生效，因此必须由 GUI/Render 等目标线程自己调用。

内核实现、ABI 来源、已验证行为和性能边界见 [RTG 迁移文档](../../docs/rtg-kernel-migration.md)。
