# Phase B 持续竞争：归因与单变量探针

**不改原 testbench 或指标。** 固定 `F2-steady-heavy`、60 Hz、500 ms 预热、3 s 采样；主场景仍是四路持续 CPU 后台，护栏用无后台和两路同步 burst。`phase-a-v2-baseline` 指首轮仓库，来宾仍运行黄金快照中的原 demo。正式复现与以下独立实验分开统计。

## 两个问题，三组实验

1. **迟帧是在等 CPU，还是线程已经阻塞？** 在 S2 和 S3 上采集独立调度轨迹。采集所有在线 CPU 的 wakeup、switch、migrate 等；要求应用/后台/调度零丢失并经每 CPU 首尾标记核验同一时钟。沿同一 revision 的「计划 → 实际请求 → GUI 算完 → Render 消费 → 渲染结束 → 软件提交」逐段，看对应 GUI/Render 线程的运行、可运行等待、阻塞、未知。只按已提交、边界完整且落在验证窗内的帧归因；未提交、跳槽和排空期提交另计，正式按时率保持原分母。
2. **改哪里会移动按时率？** 在同一 S2 boot 中比较三臂：
   - `default`：同一 wrapper，不改后台优先级、不请求关闭同步交换。
   - `background-weight1`：只给原后台负载增加一级 nice；若来宾启用 autogroup，也仅降低该后台独立 session 的组权重。仍是同样的四路 worker 和工作量，核对设置回读和后台实际吞吐。这是 CPU 份额的正控制，不等于新的按帧策略。
   - `no-vsync`：仅设置 `QSG_NO_VSYNC=1`，两臂均用相同 Qt 启动日志核对 swap interval=0 请求。它是提交路径扰动；不能单靠请求日志认定驱动关闭了同步或具备显示质量保证，不是默认方案。
3. **S3 现有 Frame RTG 的控制改变了哪段？** 同一 S3 内核在 B3 交错跑 `default` / `controlled` 的 trace；核对 GUI/Render TID、成功入组、Begin/End 配对并看实际切入优先级。该对照整体开关 VIP、组帧控制和各阶段 margin，不单独归功于某项机制。

B3 无 trace 测试按 `default / background-weight1 / no-vsync` 每臂 12 轮、三臂的六种顺序各出现两次；B4 各 6 轮、B0 仅 default 和 no-vsync 各 5 轮。S2 trace 的 B3 各 6 轮、B0 default 3 轮；S3 trace 的 B3 两臂各 5 轮。轮的完整性先验收，再报中位数及成对效应；成对 p 值与 Holm 仅供本探索批次同场景的按时率对照，不能代替正式晋升门槛。

## 第二层验证：交换 API 是否占据最后一段

如果在 `RENDER_END → FRAME_SUBMIT` 看到明显阻塞，使用 `swap-s2` 单列探针：只给 demo 加载观察器，按 `CLOCK_MONOTONIC` 在内存中记录 `glXSwapBuffers` / `eglSwapBuffers` 的进入与返回，退出时才落盘。只把同 Render TID、完整落在同一帧结束到提交之间、恰好一次的调用配对；不把「无匹配」解释成「没有交换」，也不根据 API 墙钟时间宣称 GPU 忙。与同轮调度状态合用可以区分「在这个函数内等待 CPU」与「该线程在此函数内阻塞」。无插桩性能数据独立保留。

## 判断规则

- 正式主指标是实际请求的按时软件提交率，另外检查每计划槽的按时提交数、跳槽、未提交、超期 p99、最长 miss 与后台 `task/s`。不以抽掉漏帧、改 deadline 或牺牲大量后台吞吐换收益。
- 排队时长削减而按时率不变，不能断言提高普通优先级会达标。若阻塞明显、请求关闭同步交换改变最后一段和按时率，则下一步拆 Qt/GL/X11 的真实唤醒链，而非先加 RT 优先级；若设置有回读却未改变该段，则记录负结果，继续定位阻塞源。
- 调度事件证实的阻塞，不等于证明 GPU、fence、VSync 或 X server 是阻塞者。p99 等正式对照只用无 trace 轮；不把 trace 批次直接拼到复现结果。

## 重跑入口

在 macOS 仓库根目录独占运行下列脚本；每次用新批次名，有效结果在宿主 `results/`（原始数据不纳入 Git）。详细机器状态见 [VM 方案](machine-state-plan.md)。

```sh
caffeinate -i tools/run_parallels_phase_b.sh phase-b-s2-trace-YYYYMMDD trace-s2
caffeinate -i tools/run_parallels_phase_b.sh phase-b-s2-probe-YYYYMMDD probe-s2
caffeinate -i tools/run_parallels_phase_b.sh phase-b-s3-trace-YYYYMMDD trace-s3
caffeinate -i tools/run_parallels_phase_b.sh phase-b-s2-swap-YYYYMMDD swap-s2
.venv/bin/python tools/analyze_phase_b_probe.py results/phase-b-s2-trace-YYYYMMDD/continuous-4
```
