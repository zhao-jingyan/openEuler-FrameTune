# openEuler FrameTune

把 OpenHarmony 的 WALT/Frame RTG 调度机制移植到 openEuler 6.6，并在固定的「突发 UI + 饱和后台」场景中比较三套条件：

| 实验组 | 含义 |
| --- | --- |
| **Vanilla** | 匹配基线内核，不建立 RTG 组 |
| **Frame RTG** | 只把 GUI 和 Render 线程加入 Frame RTG |
| **Frame RTG + Dependencies** | 在 Frame RTG 基础上，再加入三个参与软件提交的 `llvmpipe` 渲染 worker |

内部标识分别是 `vanilla`、`frame-rtg` 和 `frame-rtg-deps`。

## 核心结果

完整的独立启动实验设计、术语、逐轮结果和限制见
[Frame RTG 独立启动实验报告](docs/independent-boot-experiment-20261213.md)。

三组使用同一份 demo、同一个 `T6-helper-detached` 场景。每组独立启动 10 次，每次运行 30 个计划槽。

| 指标 | Vanilla | Frame RTG | Frame RTG + Dependencies |
| --- | ---: | ---: | ---: |
| 截止错过率中位数 | 88.33% | 69.48% | **23.33%** |
| 计划到软件提交 p95 的轮次中位数 | 30.88 ms | 25.63 ms | **18.53 ms** |
| 按时提交 / 全部计划槽 | 41 / 300 | 100 / 300 | **210 / 300** |

`Frame RTG + Dependencies` 相比 Vanilla 的截止错过率中位数降低 **65.00 个百分点**。两个 Frame RTG 实验组使用同一内核，但各自独立启动；按 repetition 匹配后，Dependencies 的提交 p95 在 **10/10** 次启动中更低。

这不是屏幕实际掉帧率。`FRAME_SUBMIT` 表示 Qt 软件提交点；实验环境是 4 vCPU VM、Xvfb 和 Mesa `llvmpipe`，不能直接外推到真机 GPU 路径。完整结果和边界见 [实验结果](docs/result.md)。

## 内核条件

仓库用两个有语义的内核档位，它们不是实验组：

| 内核档位 | 配置 | 使用实验组 |
| --- | --- | --- |
| `vanilla-kernel` | WALT、RTG、Frame RTG 全部关闭 | Vanilla |
| `frame-rtg-kernel` | WALT + RTG + Frame RTG | Frame RTG、Frame RTG + Dependencies |

已经安装的 kernel release 和 GRUB title 仍保留历史构建后缀，用于匹配基线快照身份；仓库不再用这些后缀称呼实验条件。

## 仓库结构

| 路径 | 职责 |
| --- | --- |
| `demo/` | 生成 T6 UI 负载并执行三套实验组 |
| `runner/`、`analyze/` | 运行和计算冻结指标 |
| `src/frametune/` | RTG ioctl 用户态接口 |
| `kernel/rtg/` | 两种内核档位的补丁与配置 |
| `tools/` | 三组实验入口、离线分析和环境准备 |
| `tests/` | 数据契约与运行骨架测试 |
| `docs/` | 主结果与复现说明 |

当前仓库只保留这条主线。已完成的其他探索已从当前树移除，需要时从 Git 历史找回。

## 复现

```bash
# 1. 准备并构建两个内核档位
tools/setup/prepare_rtg_kernel_source.sh
tools/setup/build_kernel_setup.sh <内核源码目录> vanilla-kernel
tools/setup/build_kernel_setup.sh <内核源码目录> frame-rtg-kernel

# 2. 在宿主运行三组独立启动对照（默认 10 次重复）
bash tools/run_parallels_frame_rtg_deps.sh frame-rtg-deps-repro

# 3. 外部复算已导出的结果（脚本已自动执行一次）
python -m tools.analyze_frame_rtg_deps_recheck results/frame-rtg-deps-repro
```

实验依赖已验收的 Parallels 基线快照和本地冻结源码包，详细条件见 [复现说明](docs/reproduce.md)。

宿主机、来宾用户态和内核之间的完整关系见 [架构说明](docs/architecture.md)。

## 构建

目标机需要 Linux、CMake 3.21+、Ninja、C++17 和 Qt 6.4+ Quick。

```bash
cmake -S . -B build/root -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo
cmake --build build/root -j2
```

生成：

```text
build/root/demo/frametune-demo
```
