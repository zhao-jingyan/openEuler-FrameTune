# R1 调度采集接入实测

2026-12-11 在 openEuler 24.03 LTS SP3 ARM64 客体，将 tracefs 顶层默认缓冲从延迟状态 `7 (expanded: 1408)` 显式初始化为 1408 KiB。操作前核对顶层 `current_tracer=nop`、调度事件禁用、无其他实例。采集器本身只写本轮创建的实例。C0 独立实测记录 495 条调度事件和 4 个跨 CPU 时钟标记，零丢失，验收前后顶层设置及实例列表一致。

| 运行 ID | 条件 | 调度事件 | 时钟标记 | 丢失 |
| --- | --- | ---: | ---: | ---: |
| `r1-light-efb83100d06e` | 轻档、无后台 | 6668 | 8 | 0 |
| `r1-heavy-dc7334b64343` | 重档、4 worker | 6312 | 8 | 0 |
| `r1-interrupted-887b09d2ed21` | SIGTERM 中断 | 导出已捕获轨迹 | 保留 | 记录到退出 |

前两轮在同一个共同起点下启动应用和采集。采集器由 `sudo -n` 单独提权，应用仍由普通用户运行。两轮通过契约校验，原始、纳秒轨迹、调度 CSV 和时钟证据文件均可由普通用户读取。中断一轮验证 runner 返回 143，采集器收到管道 EOF 后导出并移除实例，该运行标为中断并通过失败记录校验。保留在 `runs/r1-20261211/`，这些短跑仅用于联调。

复跑：从实验配置启用 `capture.scheduler=true`，在已准备的客体上沿用 E1 的 X11 启动条件，执行 `python -m runner --config "$CONFIG" --output-root runs/r1-repeat --collector-sudo`。此入口在采集完成时只声明 `unverified`，时钟核验由 K2 单独完成。采集器可在准备好的客体上用 `python tests/test_collector.py --live` 独立复核。两种命令均须使用客体独占锁。
