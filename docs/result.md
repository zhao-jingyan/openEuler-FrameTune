# Frame RTG 依赖线程入组结果

> 本文记录历史共享 boot 批次。三组全部独立启动的最新实验见
> [Frame RTG 独立启动实验报告](independent-boot-experiment-20261213.md)。

**结论：在这套 VM 的饱和后台负载和突发 UI 场景中，把三个参与软件提交的 `llvmpipe` worker 加入 Frame RTG，能进一步降低提交延迟和截止错过率。** 不能外推到真机 GPU 路径或其他场景。

## 实验设计

- 固定 `T6-helper-detached`：突发 UI 加 4 个持续后台 worker；独立 `frame_helper` 不入组。
- Vanilla 使用 `vanilla-kernel`；Frame RTG 和 Frame RTG + Dependencies 使用 `frame-rtg-kernel`。
- `frame-rtg-kernel` 是内核配置档位，表示 WALT + RTG + Frame RTG，不是单独的实验组。
- Qt Quick 在 Xvfb 下使用线程化 OpenGL，实际渲染器为 `llvmpipe (LLVM 17.0.6, 128 bits)`。
- 三组共用同一二进制。Frame RTG 将 GUI/Render 入组；Frame RTG + Dependencies 再纳入同进程的 `llvmpipe-1/2/3`，实际获得 FIFO 优先级 2。`llvmpipe-0` 和 XCB 都不入组。
- 另做 1 对预检，不计入结果。正式做 10 对，交替两种顺序。核验 TID/starttime、采样前后的分组与调度状态、销毁后的退出、零逐帧提示和软件提交链。

## 同内核配对：Frame RTG vs Dependencies

每组 300 个计划槽，均派发且提交。组值为各轮指标中位数；差值为逐对 `Dependencies − Frame RTG` 的中位数。

| 指标 | Frame RTG | Frame RTG + Dependencies | 配对差值中位数 | Dependencies 更低 / 更高 |
| --- | ---: | ---: | ---: | ---: |
| 截止错过率 | 66.67% | **23.33%** | **−45.00 个百分点** | 10 / 0 |
| 计划到提交 p50 | 18.21 ms | **15.26 ms** | −2.93 ms | 10 / 0 |
| 计划到提交 p95 | 24.55 ms | **18.35 ms** | **−6.25 ms** | 10 / 0 |
| 后台吞吐（任务/s） | 52,553 | 52,675.5 | +362.2 | 1 / 9 |

| 配对 | 先跑 | Frame RTG 错过 / 30 | Dependencies 错过 / 30 |
| ---: | --- | ---: | ---: |
| 1 | Frame RTG | 23 | 2 |
| 2 | Dependencies | 24 | 10 |
| 3 | Frame RTG | 19 | 8 |
| 4 | Dependencies | 24 | 5 |
| 5 | Frame RTG | 21 | 6 |
| 6 | Dependencies | 25 | 10 |
| 7 | Frame RTG | 18 | 11 |
| 8 | Dependencies | 14 | 3 |
| 9 | Frame RTG | 18 | 15 |
| 10 | Dependencies | 16 | 3 |

两种顺序下都改善，逐对少错过 3 到 21 个槽。后台总吞吐中位数未下降，但没有检验后台尾延迟或线程公平性。

## 三组同批复验

同一份 demo、同一 `T6-helper-detached`、同一 4 vCPU VM 和线程化 llvmpipe 图形路径。启动顺序为 `vanilla-kernel → frame-rtg-kernel → frame-rtg-kernel → vanilla-kernel`。

| 指标 | Vanilla | Frame RTG | Frame RTG + Dependencies |
| --- | ---: | ---: | ---: |
| 截止错过率中位数 | 95.00% | 83.33% | **23.33%** |
| 按全部计划槽计算的未按时提交率中位数 | 95.00% | 83.33% | **23.33%** |
| 计划到软件提交 p95 的轮次中位数 | 43.56 ms | 26.76 ms | **19.48 ms** |
| 按时提交 / 全部计划槽 | 15 / 300 | 67 / 300 | **229 / 300** |
| 跳过 / 请求后未提交 | 2 / 9 | 0 / 1 | 0 / 0 |
| 后台吞吐中位数（任务/s） | 52,579.8 | 51,901.7 | 52,047.5 |

**跨内核整套方案：** Vanilla → Frame RTG + Dependencies 的截止错过率组中位数差为 −71.67 个百分点，软件提交 p95 组中位数差为 −24.08 ms。跨内核结果不作逐轮配对。

**同内核单因素：** Frame RTG → Frame RTG + Dependencies 的 10 对错过率和软件提交 p95 均改善；配对差中位数分别为 −60.00 个百分点与 −7.74 ms。后台吞吐配对差中位数为 −46.5 任务/s。

p95 只计算已提交帧，错过率包含已请求但未提交，两者都不是实际屏幕掉帧。结果只证明该 VM 软件提交路径，不外推到真机 GPU。

## 复现

```bash
bash tools/run_parallels_frame_rtg_deps.sh frame-rtg-deps-repro --with-vanilla
python -m tools.analyze_frame_rtg_deps_recheck results/frame-rtg-deps-repro
```

原始数据保留在本地忽略目录，不进入 Git。VM 已恢复到基线快照。
