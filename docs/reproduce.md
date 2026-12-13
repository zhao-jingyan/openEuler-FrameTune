# 三组实验复现说明

## 固定条件

- 4 vCPU、4096 MiB Parallels VM，openEuler 24.03 LTS SP3 ARM64。
- 基础快照：`phase-a-v2-runner-golden-20261212-4c85e46`，ID `9edff75c-fe5f-47a6-909f-abf5776b0e58`。
- Vanilla 快照：`frame-tune-vanilla-kernel-20261213`，ID `fcdd551a-3729-4209-b787-09236344f56d`。
- Frame RTG 快照：`frame-tune-frame-rtg-kernel-20261213`，ID `9b2a25d2-4185-4b7a-aed4-c6352e0f2e70`。
- Qt Quick 6.5.2，Xvfb 下使用线程化 OpenGL，渲染器为 `llvmpipe (LLVM 17.0.6, 128 bits)`。
- 场景固定为 `T6-helper-detached`：每秒 10 个 UI 突发帧，另有 4 个持续 CPU 后台 worker。
- 默认每个实验组 10 次独立启动、10 轮，每轮 30 个计划槽，共 300 个计划槽。
- 每次启动只运行一个实验组；三组不再共享 boot。
- 实验不发送逐帧提示，不采集调度 trace，也不插桩 swap 调用。

## 三组条件

| 实验组 | 内部标识 | RTG 成员 | 内核档位 |
| --- | --- | --- | --- |
| Vanilla | `vanilla` | 无 | `vanilla-kernel` |
| Frame RTG | `frame-rtg` | GUI、Render | `frame-rtg-kernel` |
| Frame RTG + Dependencies | `frame-rtg-deps` | GUI、Render、`llvmpipe-1/2/3` | `frame-rtg-kernel` |

`frame-rtg-kernel` 表示 WALT + RTG + Frame RTG 的内核档位，不是第三套调度策略。

## 运行顺序

宿主入口按 six-order 循环轮换三组顺序，每次只运行一个 arm：

```text
repetition 1: Vanilla → Frame RTG → Dependencies
repetition 2: Vanilla → Dependencies → Frame RTG
repetition 3: Frame RTG → Vanilla → Dependencies
repetition 4: Frame RTG → Dependencies → Vanilla
repetition 5: Dependencies → Vanilla → Frame RTG
repetition 6: Dependencies → Frame RTG → Vanilla
```

默认执行 10 个 repetition，共 `3 × 10 = 30` 次独立 VM 启动。`Vanilla` 切换到
`vanilla-kernel` 快照；另外两组切换到 `frame-rtg-kernel` 快照。每次启动只运行一个实验组。

```bash
bash tools/run_parallels_frame_rtg_deps.sh frame-rtg-deps-repro
```

短流程验证可执行：

```bash
bash tools/run_parallels_frame_rtg_deps.sh frame-rtg-deps-smoke --repetitions 1
```

脚本会核对基线快照源码包、demo、内核 release/config、GUI/Render 入组、Mesa worker
身份、实际调度策略、退出状态和逐轮指标资格。失败批次不会进入正式统计。

每个 trial 结束后，脚本先把来宾中的原始运行目录完整复制到宿主机。全部 trial 完成后，
宿主机再执行修订关联、指标计算和批量复核，并写出：

```text
results/frame-rtg-deps-repro/recheck.json
```

来宾不生成最终性能指标。

## 离线复算

```bash
python -m tools.analyze_frame_rtg_deps_recheck results/frame-rtg-deps-repro
```

上面的命令主要用于对已经导出的批次重新分析；正常入口会自动执行一次。

`frame_rtg_vs_deps` 按 repetition 编号匹配，但两组来自不同 boot。输出中会明确标记：

```json
"pairing": "matched_repetition_separate_boot"
```

历史同 boot 配对结果仍见[实验结果](result.md)，不能与独立启动批次合并统计。

## 解释边界

- 主指标是 Qt 软件提交截止，不包含 presentation feedback，因此不能称为屏幕真实掉帧率。
- 结果只适用于该 VM 的 Xvfb/Mesa 软件渲染路径，不能直接外推到真机 GPU。
- Frame RTG + Dependencies 同时改变 RTG 成员关系和调度优先级；本实验没有拆分两者的独立贡献。
- 后台平均吞吐未下降，但后台尾延迟、公平性和长期运行稳定性尚未测量。
