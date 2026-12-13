# U2-LP3 复现说明

## 固定条件

- 4 vCPU、4096 MiB Parallels VM，openEuler 24.03 LTS SP3 ARM64。
- 黄金快照：`phase-a-v2-runner-golden-20261212-4c85e46`，ID `9edff75c-fe5f-47a6-909f-abf5776b0e58`。
- Vanilla 使用 `S0-matched`；U2 和 U2-LP3 使用 `S3-frame-rtg`，关闭 `RT_THREAD_LIMIT`。
- Qt Quick 6.5.2，Xvfb 下使用线程化 OpenGL，渲染器为 `llvmpipe (LLVM 17.0.6, 128 bits)`。
- 场景固定为 `T6-helper-detached`：每秒 10 个 UI 突发帧，另有 4 个持续 CPU 后台 worker。
- 每个条件 10 轮，每轮 30 个计划槽，共 300 个计划槽。
- U2 只加入 GUI/Render；U2-LP3 再加入同进程的 `llvmpipe-1/2/3`。

实验不发送逐帧提示，不采集调度 trace，也不插桩 swap 调用。

## 运行顺序

宿主入口依次从黄金快照启动：

```text
S0-matched → S3-frame-rtg → S3-frame-rtg → S0-matched
```

两个 Vanilla 块各跑 5 轮，两个 RTG 块各跑 5 对 U2/U2-LP3。两块起始顺序相反，用于平衡顺序偏差。

```bash
bash tools/run_parallels_u2_llvmpipe.sh ui-u2-lp3-vanilla-repro --with-vanilla
```

脚本会核对黄金快照源码包、demo、内核 release/config、GUI/Render 入组、Mesa worker 身份、实际调度策略、退出状态和逐轮指标资格。失败批次不会进入正式统计。

## 离线复算

```bash
python -m tools.analyze_u2_llvmpipe_recheck results/ui-u2-lp3-vanilla-repro
```

期望核心输出：

| 指标 | Vanilla | U2 | U2-LP3 |
| --- | ---: | ---: | ---: |
| 截止错过率中位数 | 95.00% | 83.33% | 23.33% |
| 计划到提交 p95 中位数 | 43.56 ms | 26.76 ms | 19.48 ms |
| 按时提交 / 全部计划槽 | 15 / 300 | 67 / 300 | 229 / 300 |

已发布复验的 `recheck.json` SHA-256 为：

```text
b9859ae585a85dc9771d6f79b7aa66df6ed70d310c008a42a7020b4d0c7589b1
```

## 解释边界

- 主指标是 Qt 软件提交截止，不包含 presentation feedback，因此不能称为屏幕真实掉帧率。
- 结果只适用于该 VM 的 Xvfb/Mesa 软件渲染路径，不能直接外推到真机 GPU。
- U2-LP3 同时改变 RTG 成员关系和调度优先级；本实验没有拆分两者的独立贡献。
- 后台平均吞吐未下降，但后台尾延迟、公平性和长期运行稳定性尚未测量。
