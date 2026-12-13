# openEuler FrameTune

在 openEuler 6.6 上实现并验证 OpenHarmony 的 WALT 与 Frame RTG 帧感知调度机制。

当前主线已经完成真实内核移植、aarch64 VM 启动、Qt GUI/Render 帧控制、trace 验证和 vanilla/RTG 对照。旧 nice 固定策略和 K0–K5/F0 实验已移出主线，不再作为当前实现依据。

## 工作边界

本项目研究 **kernel 如何响应 OpenHarmony 帧调度机制所面对的 UI burst**：测试程序以固定、可重复的 UI/Render 工作负载模拟该场景，并按固定序列重放 OH 帧机制所需的阶段输入和 RTG 控制；内核执行 WALT/RTG/Frame RTG 调度机制，评价帧及时性与资源代价。测试场景是 OH 帧机制语义的可控模型，不是任意 UI 压力。

本项目不实现真实系统中的用户态事件订阅、服务框架或动态场景识别；测试程序以确定性驱动器代替这些事件来源，负责重放约定的帧阶段和控制序列。当前 demo 的阶段顺序和控制时点是否与固定 OH 参考逐项一致，仍需按源码核对；在完成核对前，不宣称已复刻完整 OH 链路。

## 当前能力

- OpenHarmony WALT/Frame RTG 内核补丁，目标基线为 openEuler `5078a3a23a1e1825ec136485173ec98668cdd640`。
- `/proc/self/sched_rtg_ctrl` 建组、加线程、帧属性、Begin/Margin/End、查询和销毁。
- Qt Quick GUI/Render 线程直接执行真实 RTG 控制。
- runner、collector 和 analyze 支持固定竞争负载、调度 trace 和成对比较。
- vanilla、RTG 无活动组、RTG 帧控制三层六场景矩阵结果。

## 仓库结构

| 路径 | 职责 |
| --- | --- |
| `kernel/rtg/` | openEuler 内核补丁和建议配置 |
| `src/frametune/backend/linux_rtg.cpp` | RTG ioctl 客户端 |
| `demo/` | Qt Quick 波形场景与 `--rtg` 帧控制 |
| `tools/rtg_probe.cpp` | RTG 状态与 smoke 验证 |
| `runner/`、`collector/`、`analyze/` | 测量基础设施 |
| `experiments/mechanism/` | vanilla/FrameTune 成对比较与结果 |
| `docs/` | 当前 RTG 机制、测量契约和源码参考 |

## 构建

目标机需要 Linux、CMake 3.21+、Ninja、C++17 和 Qt 6.4+ Quick。

```sh
cmake -S . -B build/root -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo
cmake --build build/root -j2
```

生成：

```text
build/root/demo/frametune-demo
build/root/src/frametune/frametune-rtg-probe
```

RTG 状态检查：

```sh
./build/root/src/frametune/frametune-rtg-probe status
./build/root/src/frametune/frametune-rtg-probe smoke
```

## 内核

补丁：

```text
kernel/rtg/patches/openEuler-frame-rtg.patch
```

配置：

```text
kernel/rtg/config.fragment
```

内核构建和迁移资料见 [RTG 内核迁移](docs/rtg-kernel-migration.md)。当前正式实验使用已验收的 Parallels 黄金快照，见[实验机器无状态方案](docs/machine-state-plan.md)。

## 实验

实验唯一口径、setup 与 metrics 见[Phase A 实验方案](docs/experimental-protocol.md)。
每档内核的验收与矩阵执行使用 `tools/run_phase_a_setup.py`。

旧三层矩阵和 `phase-a-20261212-clean` 属于探索性历史结果；旧批次把发行版 stock kernel 当作 S0，
不能代表 v2 匹配 setup 梯，也不能与新批次拼接。v2 梯为 `S0-matched → S1 → S2 → S3 → S4`，
发行版 Vanilla 只作为平台参考。Phase A v2 已新增并验收 S0-matched，在新黄金快照上完成五档共 189 轮首批矩阵；结果与边界见[Phase A v2 初步报告](docs/phase-a-v2-results-2026-12-12.md)。

`phase-a-v2-baseline` 冻结首轮仓库；从同一黄金快照独立复跑使用 `tools/run_parallels_phase_a_repro.sh`。
持续竞争的分段归因和候选方向见[模块与机制设计](docs/phase-b-module-design.md)。

历史结果：

- [帧矩阵三表](experiments/mechanism/results/2026-12-12/frame-matrix/frame-tables.md)
- [实验环境、完整性与结果解释](experiments/mechanism/results/2026-12-12/frame-matrix/README.md)

## 文档

- [RTG 内核迁移与验证](docs/rtg-kernel-migration.md)
- [实验方案与 Phase A 协议](docs/experimental-protocol.md)
- [实验环境无状态方案](docs/machine-state-plan.md)
- [Phase A v2 首轮结果与初步比较](docs/phase-a-v2-results-2026-12-12.md)
- [Phase A v2 独立复现](docs/phase-a-v2-reproduction-2026-12-13.md)
- [Phase B 持续竞争瓶颈与改进方向](docs/phase-b-bottleneck-2026-12-13.md)
- [Phase B 模块与机制设计](docs/phase-b-module-design.md)
- [OpenHarmony 机制拆解](docs/openharmony-mechanism-map.md)
- [测量数据契约](docs/interface-contract.md)
- [代码边界](docs/code-boundaries.md)
- [Test bench、setup 与 metric 研究框架](docs/testbench-setup-metric-framework.md)
- [参考资料](docs/references.md)

本项目与 openEuler 官方不存在隶属关系。
