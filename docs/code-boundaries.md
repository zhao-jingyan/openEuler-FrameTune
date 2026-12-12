# 代码边界

当前主线是 openEuler 6.6 上的 WALT/Frame RTG 实现与验证。

## 目录职责

| 目录 | 职责 |
| --- | --- |
| `kernel/rtg/` | 内核补丁、配置和建议上游版本；不使用用户态模拟替代 |
| `src/frametune/` | RTG 用户态接口和服务化演进位置 |
| `demo/` | Qt 固定负载、GUI/Render 帧边界和 `--rtg` 控制 |
| `experiments/mechanism/` | vanilla 与 RTG 成对比较和冻结结果 |
| `runner/`、`collector/`、`analyze/`、`tools/` | 通用测量基础设施 |
| `schemas/` | 测量数据契约 |
| `tests/` | 当前实现和测量工具的自动化测试 |

## 依赖方向

```text
kernel/rtg
    ↑
src/frametune ← demo
    ↑
experiments/mechanism
    ↑
runner/collector/analyze/tools
```

- 内核补丁不依赖用户态实现。
- RTG 客户端只封装可探测、可回读的内核 ABI。
- demo 在 GUI/Render 实际线程上调用 RTG 接口，不把 `BEGIN_FRAME`/`END_FRAME` 转交给无关线程。
- `experiments/` 负责实验条件、重复次数和结果汇总，不把实验阈值写入实现。
- `runner/`、`collector/`、`analyze/` 保持通用，不引入 RTG 专属策略代码。

## 已移除的旧主线

旧 nice 固定策略、K0–K5/F0 批次、阶段 nice 控制器和对应报告已从当前仓库移出。它们不属于当前 RTG 机制实现，也不应继续作为默认后端或文档入口。
