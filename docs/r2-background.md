# R2 后台负载实机联调

2026-12-11 在 openEuler 24.03 LTS SP3 ARM64 客体运行 12 项后台专项测试和 2 项 runner 异常用例，全部通过。测试覆盖共同采样窗、任务计数、协议拒绝、提前结束和进程回收。

随后沿用 E1 轻档，连续运行无后台和 4 worker 两个条件。两轮均通过契约校验，退出无错误，应用与后台均报告零丢失。4 个 worker 与应用共享 CPU 0–3，以 `lcg64-v1` 每任务 1000 次迭代，采样 3 秒，合计完成 123,605 个任务。0 worker 时分析器将后台吞吐留空。

原始运行目录在 `runs/r2-20261211/`：`e1-light-9b3a0cb63298`、`r2-loaded-beed20366e35`。四 worker 复跑可从 `configs/e1-light.json` 复制配置并设 `competition.workers=4`，按 E1 命令运行后执行 `python -m analyze --run-dir "$RUN_DIR"`。此处只验收编排和计数；竞争能否增加长尾等待由 K4 验证。
