# tools

当前只保留三组实验闭环：Vanilla、Frame RTG、Frame RTG + Dependencies。

## 共享库

| 路径 | 职责 |
| --- | --- |
| `lib/runtime.py` | 命令、路径、摘要和 Xvfb 生命周期 |
| `lib/ui_run.py` | 辅助结果、RTG 成员关系和计划到提交时延 |
| `lib/parallels_vm.sh` | Parallels VM 启动与恢复 |
| `validate_run.py` | 数据契约校验 |
| `ui_schedule.py` | UI 槽位和测量窗口口径 |

## 实验入口

| 路径 | 职责 |
| --- | --- |
| `run_parallels_frame_rtg_deps.sh` | 宿主侧执行独立启动 trial、导出并自动分析 |
| `run_frame_rtg_deps_experiment.py` | 来宾侧执行单个 arm 的采集 |
| `analyze_frame_rtg_deps_recheck.py` | 宿主机离线审核并复算三组结果 |

## 环境入口

| 路径 | 职责 |
| --- | --- |
| `setup/verify_boot_setup.py` | 验收启动内核 |
| `setup/probe_environment.py` | 记录 CPU、cgroup、图形和模块环境 |
| `setup/prepare_rtg_kernel_source.sh` | 准备固定 openEuler 内核源码 |
| `setup/build_kernel_setup.sh` | 构建 `vanilla-kernel` 或 `frame-rtg-kernel` |
| `setup/make_experiment_bundle.py` | 生成来宾源码包 |
