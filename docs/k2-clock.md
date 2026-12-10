# K2 时钟与调度归因实测

openEuler ARM64 上用四个实验 CPU 的起止 marker 实测核验 `CLOCK_MONOTONIC` 与 tracefs `mono`。每轮将各 CPU 的内核 marker 时间与写入前后读取的应用时钟配对，取所有偏移区间的交集。选择交集中值，按偏移不确定度检查采样窗完全落在证据覆盖范围内。原始轨迹保留标记前后事件，分析只用有效区间；缺标记、跨 CPU 偏移不相容、采集丢失或窗口不受覆盖时不启用归因。

| 运行 | 有效偏移交集（ns，应用减内核） | 偏移不确定度（ns） | GUI、渲染覆盖 |
| --- | ---: | ---: | --- |
| `r1-light-efb83100d06e` | [-1000, 500] | 750 | 两线程均完整 |
| `r1-heavy-dc7334b64343` | [-1292, 625] | 959 | 两线程均完整 |
| `k2-challenge-f0981d38e059` | [-1750, 916] | 1333 | 两线程均完整 |

前两轮见 `runs/r1-20261211/`。重档采样的 GUI TID 12671 上，归一化事件 3139–3141 依次显示唤醒到 CPU 1、迁移到 CPU 3、CPU 3 切入，等待区间连续，约 4.002 ms。两线程均有正常阻塞与唤醒。这是事件顺序和归因方法的实测例子。

诊断轮位于 `runs/k2-20261211/`，重档、12 worker、预热 2 秒、采样 8 秒。阶段 275 总耗时 41.454 ms，其中 GUI 实际运行 11.618 ms、可运行等待 29.836 ms；序号 10966、11001 两次以 runnable 状态切出，随后分别在 10995、11013 切回。作为正常样例，R1 重档阶段 26 耗时 2.751 ms，全段处于运行状态。原始证据、逐线程 `timeline.csv` 和逐阶段 `phases.csv` 均已保留。诊断轮只用于验证归因；关口 A 仍依赖 K3 和 K4 的重复对照。

```bash
python -m analyze.alignment --run-dir "$RUN_DIR" --write
python -m analyze.revisions --run-dir "$RUN_DIR" --record
python -m analyze --run-dir "$RUN_DIR" --timeline "$RUN_DIR/timeline.csv"
python -m analyze.phases --run-dir "$RUN_DIR" --output "$RUN_DIR/phases.csv"
python -m tools.validate_run "$RUN_DIR"
```
