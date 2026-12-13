# openEuler FrameTune

把 OpenHarmony 的 WALT/Frame RTG 调度机制移植到 openEuler 6.6，并在固定的「突发 UI + 饱和后台」场景中比较三种调度条件：

- **Vanilla**：匹配基线内核，不建立 RTG 组。
- **U2**：只把 GUI 和 Render 线程加入 Frame RTG。
- **U2-LP3**：在 U2 基础上，再纳入三个参与软件渲染提交的 `llvmpipe` worker。

## 核心结果

三组使用同一份 demo、同一个 `T6-helper-detached` 场景，各跑 10 轮、300 个计划槽。

| 指标 | Vanilla | U2：GUI + Render 入组 | U2-LP3：再加入 3 个渲染 worker |
| --- | ---: | ---: | ---: |
| 截止错过率中位数 | 95.00% | 83.33% | **23.33%** |
| 计划到软件提交 p95 的轮次中位数 | 43.56 ms | 26.76 ms | **19.48 ms** |
| 按时提交 / 全部计划槽 | 15 / 300 | 67 / 300 | **229 / 300** |

U2-LP3 相比 Vanilla 将软件提交截止错过率降低了 **71.67 个百分点**。U2 与 U2-LP3 使用同一内核，10 对交替实验中 10 对全部改善。

这不是屏幕实际掉帧率。`FRAME_SUBMIT` 表示 Qt 软件提交点；实验环境是 4 vCPU VM、Xvfb 和 Mesa `llvmpipe`，不能直接外推到真机 GPU 路径。完整结果和边界见 [实验结果](docs/result.md)。

## 仓库结构

| 路径 | 职责 |
| --- | --- |
| `demo/` | 生成 T6 UI 负载，并执行 Vanilla、U2 或 U2-LP3 |
| `runner/`、`collector/`、`analyze/` | 运行、采集和计算冻结指标 |
| `src/frametune/` | RTG ioctl 用户态接口 |
| `kernel/rtg/` | S0-matched / S3-frame-rtg 内核补丁与配置 |
| `tools/` | U2-LP3 实验入口、离线分析和环境准备 |
| `tests/` | 数据契约与运行骨架测试 |
| `docs/` | 主结果与复现说明 |

当前仓库只保留这条主线。已完成的其他探索已从当前树移除，需要时从 Git 历史找回。

## 复现

```bash
# 1. 准备并构建两个内核条件
tools/setup/prepare_rtg_kernel_source.sh
tools/setup/build_kernel_setup.sh <内核源码目录> S0-matched
tools/setup/build_kernel_setup.sh <内核源码目录> S3-frame-rtg

# 2. 在宿主运行三组对照
bash tools/run_parallels_u2_llvmpipe.sh ui-u2-lp3-vanilla-repro --with-vanilla

# 3. 离线复算表格
python -m tools.analyze_u2_llvmpipe_recheck results/ui-u2-lp3-vanilla-repro
```

实验依赖已验收的 Parallels 黄金快照和本地冻结源码包，详细条件见 [复现说明](docs/reproduce.md)。

## 构建

目标机需要 Linux、CMake 3.21+、Ninja、C++17 和 Qt 6.4+ Quick。

```bash
cmake -S . -B build/root -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo
cmake --build build/root -j2
```

生成：

```text
build/root/demo/frametune-demo
build/root/src/frametune/frametune-rtg-probe
```

RTG 状态检查：

```bash
./build/root/src/frametune/frametune-rtg-probe status
./build/root/src/frametune/frametune-rtg-probe smoke
```
