# openEuler-FrameTune

面向 openEuler 的 Qt 图形应用帧时延分析与 CPU 调优工具。

**当前状态：原 [GUI 阶段关口 A](docs/k4-competition.md)未通过；随后在原始记录中[定位到渲染线程排队](docs/k4-submit-diagnosis.md)。下一步按[新协议](docs/render-submit-criteria.md)独立复验 Qt 提交长尾；关口 A-R 尚未验收。** 本项目与 openEuler 官方不存在隶属关系。

## 要回答的问题

当图形应用与后台任务竞争 CPU 时，Qt 提交间隔的长尾是否因为渲染线程等不到 CPU 而变长？如果存在这一问题，应用提供的帧阶段与工作时长信息，能否帮助用户态工具调整线程优先级，在控制后台吞吐损失的条件下减少长尾时延？

依次验证三个假设：

1. 目标场景中存在可重复、可归因的 CPU 排队问题。
2. 固定提高关键线程优先级能改善这一问题。
3. 帧感知策略相对合理调参后的固定策略，仍有额外收益。

每个假设都允许被实验否定。只战胜默认设置，不能说明帧感知有价值。

## 实现边界

首版支持一个可修改、可重复运行的 Qt Quick 场景，以 Linux 线程 nice 作为唯一调优接口。应用提供帧阶段和线程身份，用户态服务决定何时调参，内核调度器负责实际调度。

```text
Qt 应用：场景修订、帧阶段、工作时长、目标线程
                         ↓
用户态策略：固定设置 / 阶段控制 / 耗时反馈
                         ↓
内核接口：调整目标线程 nice
                         ↓
测量反馈：调度等待、阶段时延、提交节奏、后台吞吐
```

初版不依赖修改内核、移植 OpenHarmony RTG、强化学习或整套桌面适配。cgroup、uclamp 和 sched_ext 不纳入第一轮策略变量。

源码核查样本中，openEuler 24.03 LTS SP3 的 x86 和 ARM64 defconfig 都未启用 `CONFIG_UCLAMP_TASK`。这是特定提交的源码配置结论，不代表所有版本或实际安装包；因此不能以 uclamp 默认可用为前提。具体提交与出处见[参考资料](docs/references.md)。

## 计划交付

| 模块 | 用途 | 状态 |
| --- | --- | --- |
| demo | 可重放的 Qt 场景及轻重负载 | [轻重档已校准](docs/k0-calibration.md)，[提交修订已验证](docs/k1-revisions.md) |
| collector | 调度轨迹采集与导出 | [已接入实机调度采集](docs/r1-capture.md) |
| controller | 固定与动态策略、超时撤销和状态恢复 | [固定接口已在独立线程验证](controller/README.md)，Qt 固定策略未进入实验 |
| runner | 实验编排、运行目录和元数据 | 支持默认策略、[后台竞争](docs/r2-background.md)和调度采集 |
| analyze | 应用统计、后台吞吐与逐线程调度时间线 | [已用实机验证时钟与调度归因](docs/k2-clock.md) |

模块统一遵守 [S0 接口契约](docs/interface-contract.md)。在 Linux 图形会话内，按[目标环境说明](docs/environment-setup.md)安装依赖后，运行：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build
run_dir=$(.venv/bin/python -m runner --config configs/e1-light.json --output-root runs)
.venv/bin/python -m analyze --run-dir "$run_dir"
.venv/bin/python tools/validate_run.py "$run_dir"
```

可换用 `configs/e1-heavy.json` 跑重档。样例配置使用 CPU 0–3；其他设备请将 `execution.cpus` 改为当前进程允许使用的 CPU。实测结果与当前限制见 [E1 冒烟记录](docs/e1-smoke.md)。`fixtures/s0/valid-run` 是合成样例，可单独用于校验器联调。

## 实验顺序

1. 建立固定输入、轻重两档的 Qt 图形场景。
2. 采集应用与调度事件，区分运行、可运行等待和阻塞。
3. 用独立的后台竞争批次复验提交长尾和渲染排队（A-R）。
4. 比较默认、仅 GUI 和仅渲染；再独立扫描渲染线程的固定优先级（B）。
5. 实现 BEGIN/END 事件链路，测量开销与调参是否及时。
6. 比较阶段控制、普通 CPU 反馈和帧耗时反馈。
7. 随机化顺序、重复运行，比较 UI 时延与后台吞吐的取舍。
8. 在独立场景复验，并验证退出、事件丢失和状态恢复。

先完成第 1—4 步，通过验证后才投入动态策略。操作、数据格式和阶段通过条件见[分步实验方案](docs/experiment-plan.md)，执行清单见 [TODO](TODO.md)。开发按[执行 DAG](docs/execution-dag.md)领取就绪工作包并行推进；实测按关口放行，同一实验机的性能采样独占运行。

## 怎么判断有效

正式对照包含默认调度、渲染线程的多档固定优先级、阶段控制、普通 CPU 负载反馈与帧反馈。除固定策略的位置对照外，各调优组使用相同渲染线程目标；各组保持工作量、调度层级、CPU 范围和测量配置一致。

主指标是 **Qt 提交间隔 p99**；用最长 1% 间隔中两段渲染线程可运行等待做归因，同时核对相邻更新槽位子集、未独立提交比例与后台吞吐。GUI 阶段耗时和超预算率留作诊断。Qt 的提交信号不等于实际显示；没有关联实际呈现反馈时，不报告显示掉帧率。

暂定项目收益门槛：**后台吞吐相对默认下降不超过 5% 时，相对满足同一约束的最佳固定策略，目标长尾时延改善至少 10%，且差异超过重复运行波动。** 这两个百分比是投入标准，尚不是最终实验判定；试验校准后、正式对照开始前，必须冻结主指标、参数范围和判定办法，不能看到结果后追改。

## 何时停止优化主线

- 慢帧缺少可改善的 CPU 排队，主要瓶颈在其他位置。
- 确认线程、权限和配置无误后，固定提权仍无法稳定改善结果。
- 合理扫描固定策略后，帧感知仍无额外收益，或开销抵消收益。
- 可获得的帧事件太晚，在允许的接入范围内无法及时控制目标阶段。
- 收益只出现在刻意构造的条件，独立图形场景不能复现，或改善依赖少处理更新、严重牺牲其他任务。

停止时保存原始数据和负面结论，不继续把成果描述为已实现 UI 性能提升，也不以增加策略复杂度代替验证。

## 现有工作与可能的贡献

OpenHarmony 已有帧感知框架，Android 已有目标与实际工作时长反馈，GameMode 已有用户态调优，openEuler 也已有 FangTian 和 oeAware 相关代码。因此，本项目不声称首次提出帧感知调度。

候选贡献是：在明确的 openEuler/Qt 场景中，实现帧与调度等待的关联、可撤销的用户态调优，以及能检验增量收益的测试台。性能贡献是否成立，以实验为准。调研依据与适用范围见[参考资料](docs/references.md)。

## 仓库内容

- [README](README.md)：问题、范围、验证标准和停止条件。
- [TODO](TODO.md)：按验证关口排序的执行清单。
- [分步实验方案](docs/experiment-plan.md)：逐步操作、对照与数据约定。
- [执行 DAG](docs/execution-dag.md)：任务依赖、并行工作包、汇合点和关口放行规则。
- [渲染提交链验收协议](docs/render-submit-criteria.md)：新指标、独立复验、固定策略与通过门槛。
- [S0 接口契约](docs/interface-contract.md)：事件、时钟、线程身份、运行目录、CLI 与就绪协议。
- [契约 schema](schemas/contract-v1.schema.json)：JSON/CSV 结构定义与固定列序。
- [参考资料](docs/references.md)：官方文档、固定源码提交和已确认限制。
- [来源清单](docs/sources.json)：调研来源与原始抓取内容的校验值。

原始大体积轨迹、构建产物和本地配置默认不提交。需要发布实验数据时，以明确的整理目录和说明单独纳入版本管理。
