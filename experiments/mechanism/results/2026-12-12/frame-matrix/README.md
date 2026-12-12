# 2026-12-12 三层帧矩阵

正式结果：

- [三张汇总表](frame-tables.md)
- [Vanilla 原始矩阵](vanilla-matrix.json)
- [RTG 原始矩阵](rtg-matrix.json)

## 测试环境

- 4 vCPU openEuler aarch64 VM，Xvfb 1024x768。
- Vanilla：stock `6.6.0-132.0.0.111.oe2403sp3.aarch64`，默认调度。
- Modified kernel：`6.6.0-framertg+`，未创建活动 RTG 组。
- RTG policy：同一 `6.6.0-framertg+`，Qt GUI/Render 线程建组并执行 Begin/Margin/End。
- 内核配置包含 `CONFIG_SCHED_RTG=y` 和
  `CONFIG_SCHED_RTG_RT_THREAD_LIMIT=y`。

内核镜像 SHA-256：

```text
stock  7340ca8f0bebc364b67aa0ac19847c9b5e2650cf96e7d359324d8c5728515107
rtg    30b6a0d1255435dc30382246f92b2c814f07604fded3eb2e3b53056f507ee778
```

## 固定参数

- 工作负载：`configs/e1-heavy.json`，Qt Quick 波形，4096 点、64 次变换。
- 单次运行：500 ms warmup，3 s 采样。
- 重复：每个场景 9 轮；RTG 内核中的 default/controlled 按轮交替。
- 场景：no-background、continuous-1、continuous-2、continuous-4、
  burst-sync、burst-stagger。
- 汇总：每个单元格取 9 轮中位数。

采集命令：

```sh
# stock 内核
python3 -m experiments.mechanism.matrix \
  --config configs/e1-heavy.json \
  --output "$HOME/frametune-results/frame-matrix-vanilla-20261212" \
  --demo-bin build/verify/demo/frametune-demo \
  --repetitions 9 --duration-ms 3000 --conditions default

# RTG 内核
python3 -m experiments.mechanism.matrix \
  --config configs/e1-heavy.json \
  --output "$HOME/frametune-results/frame-matrix-rtg-20261212" \
  --demo-bin build/verify/demo/frametune-demo \
  --repetitions 9 --duration-ms 3000

# 三表
python3 -m experiments.mechanism.report \
  --vanilla "$HOME/frametune-results/frame-matrix-vanilla-20261212/matrix.json" \
  --modified "$HOME/frametune-results/frame-matrix-rtg-20261212/matrix.json" \
  --output "$HOME/frametune-results/frame-tables-20261212.md"
```

## 完整性

- Vanilla 54 条记录，RTG 108 条记录；六个场景均有 9 个重复。
- 54 个 controlled 运行均加入 2 个 RTG 线程，`rtg_error` 为空，
  `BEGIN_FRAME == END_FRAME`，每轮完成 144 到 209 个帧窗口。
- `FRAME_SUBMIT` 是软件提交截止，不是 presentation feedback 或实际显示掉帧。

## 结果解释

RTG policy 相对同内核无活动组，在受竞争明显的场景中有一致的轻微改善：

- continuous-4：on-time 4.545% → 8.889%，missed frames 中位数 168 → 164，
  最长连续超时 67 → 42，request→submit p99 中位数下降 17.429 ms。
- burst-sync：on-time 78.889% → 81.111%，missed frames 38 → 34。
- no-background：on-time 27.778% → 35.556%，missed frames 130 → 116。
- continuous-1/2 和 burst-stagger 已接近或达到 100%，改善空间有限。

这些数据不支持“自定义 RTG 内核整体优于 stock”。no-background 和
continuous-4 都显示 RTG 内核本身存在明显回归；RTG policy 只回收了其中一部分。
同时 stage/request 的 p95 指标并非全部同向改善，因此只能把当前结果视为机制可运行、
局部帧截止指标有正向信号的证据，不能视为生产收益验收。
