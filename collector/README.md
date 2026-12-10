# C0 调度采集器

Linux 上运行 `bin/frametune-collector --run-dir DIR`。采集器使用共享 schema 与开发依赖 `jsonschema`。如果仅采集器需要提权，runner 可用 `sudo -n -- /绝对路径/.venv/bin/python /绝对路径/bin/frametune-collector --run-dir DIR`，继续通过管道握手。运行目录由 runner 创建并持有。每份采集产物按 `0600` 原子落盘，提权时在替换前交给运行目录的所有者。

选择实例内的 `mono` 并回读确认，启用五个调度 tracepoint。覆盖全部在线 CPU，因为唤醒和迁移可能发生在 `execution.cpus` 以外。每 CPU 使用 4 MiB 可覆盖的缓冲区，停采后读取，采样期间没有读循环。顶层 `buffer_size_kb` 只读检查。Linux 6.6 在首次配置实例事件时可能触发顶层缓冲区的延迟扩容，因此读到 `… (expanded: …)` 时退出 3。系统的 tracefs 和顶层缓冲区须已由操作者初始化。采集器的所有 tracefs 写操作都在本轮创建的实例内，完成导出后移除实例。

1. `ready.details.clock` 给出所选时钟，`ready.details.capture` 给出实例名、CPU、事件 ID 和缓冲区大小。此时 `tracing_on=0`。
2. runner 原子更新 `config.json` 的 `measurement.start_at_ns`，再广播 `start`。预留时间供采集器读回配置、开启实例并在实验 CPU 上写入开始标记。采集器检查这些操作在共同起点前完成。共同暖身和采样窗口以配置为准。
3. runner 在 demo 排空并退出后向采集器发送 `stop`，其 `start_at_ns` 为 `null`。采集器写结束标记、停止采集、导出并移除实例，再输出 `done`。stdin 提前关闭或收到 SIGINT/SIGTERM 时也尝试导出与清理，返回非零码并输出 `error`。采集器没有独立的 `drained` 阶段。
4. runner 把最终消息的 `details.clock`、`details.scheduler_trace` 转入 metadata，把 `details.lost_events` 与 `details.issues` 转入 status。没有最终消息时将数量写为 `null`。同时保留 lifecycle JSONL，其中 `capture` 提供实际启停时间与逐 CPU ring buffer 计数。如果调度禁用，runner 写表头及禁用元数据。

`sched_trace.txt` 保留实例 `trace` 的逐字节文本，包含状态、线程名和标记。`sched_trace.ns.txt` 保留同一冻结缓冲区以 `options/raw=1` 读取的原生纳秒、CPU、PID 和事件 ID。文本视图的微秒字段只用于核对；CSV 使用 raw 视图的纳秒值。合并采用内核的导出顺序，同时间戳保留该顺序。双视图不一致时保留原始文件、已核实的 CSV 前缀并返回非零码。

丢失总数以停采后的每 CPU 计数为准，计入 `overrun` 和 `dropped events`。`LOST` 文本不会再计一次。已知丢失且该 CPU 尚有记录时，LOSS 行以首个尚存事件为锚点。缺少锚点的数量仍在最终总量和原始计数中。计数缺失、`commit overrun`、无法解释的 `LOST`、导出不完整或覆盖范围有疑问时返回 `null`，保留能确定的记录。

`sched_trace.clock.json` 保存每个实验 CPU 的开始和结束写入，包含唯一 token、写入前后 `CLOCK_MONOTONIC` 的整数纳秒和 raw 轨迹中的实际 CPU、PID、trace 纳秒。缺失或重复匹配在 `observations` 中原样可见。K2 可先核对每个 CPU 及两端都各有一次匹配，再计算每条标记的 `app_ns - trace_ns` 区间 `[mono_before_ns - trace_ns, mono_after_ns - trace_ns]`。应检查不同 CPU、采样两端及重复运行的区间是否相容，并用跨 CPU 唤醒、切换和迁移的受控事件确认顺序。只在有证据覆盖分析窗口时确定偏移、不确定度和有效区间。C0 输出始终为 `unverified` 或 `unavailable`。

独立客体验收可运行 `flock -n /tmp/frametune-guest-experiment.lock .venv/bin/python tests/test_collector.py --live`（需要免交互 sudo，以及前述 tracefs 状态）。该用例打印运行目录，校验真实采集、采集器输出的所有权、标记和顶层 tracefs 配置是否保持一致。用 `.venv/bin/python -m unittest discover -s tests -p test_collector.py -v` 运行合成测试。
