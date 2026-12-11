# openEuler-FrameTune

把 OpenHarmony 帧感知调度机制迁移并实现在 openEuler 上的工程与验证项目。

**当前状态。** 已有 Qt 绘帧场景、共享数据契约、调度采集、线程控制、运行编排和离线分析基础设施。下一阶段是迁移 OpenHarmony 的绘帧信息收集、事件处理、应用管控、调度参数管控和相关线程组管理机制。实现可以位于用户态并调用操作系统已有能力，也可以修改 openEuler 用户态组件或内核。固定 nice 实验是测试台的既有证据，不是当前工作的边界。见[机制迁移基线](docs/implementation-baseline.md)和[迁移 DAG](docs/execution-dag.md)。本项目与 openEuler 官方不存在隶属关系。

## 工作目标

提供一条在 openEuler 上可运行、可观测、可恢复的帧感知调度路径：应用/图形框架报告绘帧阶段和关键线程，机制组件处理应用与系统事件并管理调度参数或相关线程组，openEuler 调度接口落实控制。实现后测量功能正确性、生命周期、恢复、控制开销、帧时延和后台成本。

用户提供的架构图作为职责拆解参考：绘帧信息收集和帧感知调度机制可以有不同实现边界；后者涵盖事件处理、应用管控、调度参数管控和线程组管理，并通过调度特性接口作用于内核。迁移时保留机制职责，按 openEuler 的实际能力选择进程边界和接口。

不预设必须使用 nice、cgroup、uclamp、sched_ext、RTG 或内核补丁。先核查 openEuler 现有能力，再决定采用用户态实现、调用已有 OS 接口或扩展系统/内核。

## 已有基建

| 模块 | 可复用能力 | 当前边界 |
| --- | --- | --- |
| `src/frametune/` | 机制实现代码的唯一归属位置 | 已预留目录，迁移实现尚未开始 |
| `experiments/` | K3–K5/F0 专项批次和判定脚本 | 已与实现包分离 |
| `demo/` | 可重放 Qt Quick 场景、轻重负载、线程登记、阶段/提交事件 | 实验客户端，尚未接入迁移服务 |
| `schemas/`、`tools/validate_run.py` | 事件契约、运行目录关联与完整性校验 | 测量契约，不是最终 IPC/API |
| `collector/` | tracefs 调度采集、标记、原始轨迹与丢失核验 | 需扩展新控制面和线程组状态观测 |
| `controller/` | 线程身份核验、nice 控制、失败处理和恢复 | 旧实验基线控制，不是机制实现；没有 RTG 类线程组实现 |
| `runner/`、`collector/`、`analyze/`、`tools/` | 运行编排、调度采集、通用统计与数据校验 | 验证基础设施，不是机制实现 |
| `docs/`、`runs/` | openEuler 客体经验、重复实验及边界证据 | 不代表迁移机制已经实现 |

完整清单和机制缺口见[机制迁移基线](docs/implementation-baseline.md)。代码职责与依赖方向见[代码边界](docs/code-boundaries.md)。现有 K5/F0 结果只评价当时冻结的场景与固定 nice 路径；`−10` 的提交 p99 改善中位数为 9.48%，低于当时设定的 10% 门槛。结果记录在[K5、F0a、F0b 实测](docs/k5-render-submit.md)，不作为新机制实现的准入条件。

## 开发与验证

按[迁移 DAG](docs/execution-dag.md)推进：固定 OpenHarmony 上游版本并拆解机制；核查 openEuler 内核、系统接口和运行环境；完成机制映射与实现选型；并行实现应用接入、系统事件/应用管控、调度参数/线程组接口；随后集成闭环、验证故障恢复并测量性能。

任务清单见 [TODO](TODO.md)。验证层次见[迁移实现验证方案](docs/experiment-plan.md)。原始实验协议和报告继续保留，供复核既有测量与作为实现后的对照。

在 Linux 图形会话内，按[目标环境说明](docs/environment-setup.md)安装依赖后，可运行现有 Qt 测试台：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build
run_dir=$(.venv/bin/python -m runner --config configs/e1-light.json --output-root runs)
.venv/bin/python -m analyze --run-dir "$run_dir"
.venv/bin/python tools/validate_run.py "$run_dir"
```

样例配置使用 CPU 0–3；其他设备请将 `execution.cpus` 改为当前进程允许使用的 CPU。实机冒烟记录见 [E1](docs/e1-smoke.md)，合成契约样例位于 `fixtures/s0/valid-run`。

## 仓库文档

- [机制迁移基线](docs/implementation-baseline.md)：已有基建、机制职责和待实现缺口。
- [代码边界](docs/code-boundaries.md)：实现、实验、测试的目录职责与依赖方向。
- [TODO](TODO.md)：迁移任务清单。
- [迁移 DAG](docs/execution-dag.md)：依赖关系、并行工作包与完成定义。
- [迁移实现验证方案](docs/experiment-plan.md)：功能、生命周期、端到端和收益验证。
- [S0 数据契约](docs/interface-contract.md)及[JSON Schema](schemas/contract-v1.schema.json)：现有测量基础设施接口。
- [参考资料](docs/references.md)：官方文档、固定源码版本与调研范围。
- [来源清单](docs/sources.json)：调研来源与原始抓取内容校验值。

K0–K5、F0a/F0b 的实验协议和报告作为历史证据保留。原始大体积轨迹、构建产物和本地配置默认不提交；需发布实验数据时，单独整理目录并附说明。
