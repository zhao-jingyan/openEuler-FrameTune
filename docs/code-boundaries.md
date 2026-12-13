# 代码边界

当前主线是 openEuler 6.6 上的 WALT/Frame RTG 实现与验证。

## 研究边界

研究问题限定为：在固定、可复现的 OpenHarmony UI burst 模型和后台竞争条件下，内核中的 WALT/RTG/Frame RTG 如何响应 OH 帧机制对应的阶段输入与固定 RTG 控制序列，以及响应是否改善帧及时性、付出何种资源代价。测试程序负责生成负载，并作为确定性驱动器重放所需的帧阶段和控制序列。

本项目不接入真实系统事件总线，不开发 OH 用户态服务或动态场景识别；这是测试环境的替代输入来源，不意味着测试可以使用任意阶段/控制时序。`continuous-4`、`burst-sync` 等描述负载形态，UI burst 还须按固定 OH 参考定义帧阶段及触发顺序。结论限于被测内核机制和已核对的控制序列，不外推为完整 OH 产品链路或真实设备收益。当前 demo 与 OH 参考的逐阶段对齐状态仍须核验。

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
