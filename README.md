# openEuler FrameTune

将 OpenHarmony 的 WALT/Frame RTG 移植到 openEuler 6.6，在固定 UI 和后台负载下，比较内核对不同帧提示和线程依赖信息的调度响应。测试程序生成场景并发送固定提示，不实现产品级用户态调度服务，也不复刻完整 OpenHarmony 链路。

## 实验结果

- [U2-LP3 同批复验](docs/u2-llvmpipe-membership.md)，标签 `ui-frame-rtg-lp3-baseline-20261213`。在 4 vCPU、四路后台竞争的 UI 突发场景 `T6-helper-detached` 下，Vanilla、仅 GUI/Render 入组（U2）、再将三个 `llvmpipe` 依赖线程入组（U2-LP3）的软件提交截止错过率中位数分别为 **95.00%、83.33%、23.33%**。U2 与 U2-LP3 同内核，10 对均改善；结果不代表屏幕实际掉帧，后台尾延迟也尚未测量。
- [帧依赖与分级 RTG 的 297 轮正式矩阵](docs/ui-frame-rtg-results.md)，标签 `ui-frame-rtg-results-20261213`。比较入组、帧窗口和阶段提示的增量效果，以及帧是否依赖辅助线程；更多提示并不总是更好。
- [渲染交接诊断](docs/u2-render-handoff.md)说明为何优先检查软件渲染依赖。Phase A 的[五档内核基线](docs/phase-a-v2-results-2026-12-12.md)、[独立复验](docs/phase-a-v2-reproduction-2026-12-13.md)与[更早的探索结果](experiments/mechanism/results/2026-12-12/README.md)分开解读，不合并统计。

## 仓库结构

| 路径 | 职责 |
| --- | --- |
| `kernel/rtg/` | openEuler 内核补丁和建议配置 |
| `src/frametune/backend/linux_rtg.cpp` | RTG ioctl 客户端 |
| `demo/`、`experiments/`、`configs/` | Qt Quick 测试场景、对照与配置 |
| `runner/`、`collector/`、`analyze/`、`tools/` | 执行、采集、验收与复算 |
| `tests/`、`fixtures/`、`schemas/` | 自动化测试、样例与数据契约 |
| `docs/` | 实验协议、结果与机制说明 |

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

## 实验复现

- 场景、策略和指标见 [Test bench、setup 与 metric](docs/testbench-setup-metric-framework.md)；Phase A 内核梯见[实验协议](docs/experimental-protocol.md)。
- 使用已验收的黄金快照和冻结源码包，按 [U2-LP3 实验报告](docs/u2-llvmpipe-membership.md)复跑。目前没有已验证的非 Parallels 一键重跑流程。
- 有原始数据即可离线复算：`python -m tools.analyze_u2_llvmpipe_recheck <批次目录>`。Python 依赖见 `requirements-dev.txt`；本地原始批次在 `results/`，不随 Git 标签分发。

参考：[OpenHarmony 机制](docs/openharmony-mechanism-map.md)、[代码边界](docs/code-boundaries.md)、[数据契约](docs/interface-contract.md)、[资料索引](docs/references.md)。

本项目与 openEuler 官方不存在隶属关系。
