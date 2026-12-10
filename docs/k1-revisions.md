# K1 修订到提交的实机核对

2026-12-11 在 openEuler 24.03 LTS SP3 ARM64 客体上使用 Qt 6.5.2、Xorg、OpenGL 和 threaded 渲染循环。检查 `QQuickPaintedItem::paint()` 实际绘制的修订，按 `frame_id` 将它与渲染阶段的起止和 `frameSwapped` 回调关联。每次回报的提交都应来自同一渲染线程上的同一帧，且绘制前应已完成该修订的计算。证据覆盖 Qt 应用提交，显示器呈现时间不在测量范围内。

| 本地运行目录 | 更新周期 | 请求修订数 | 提交帧数 | 合并 | 其余未提交 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `runs/k1-20261211/k1-overload-sync-ded2ff2575e3` | 8.333 ms | 1077 | 1076 | 1 | 0 |
| `runs/k1-20261211/k1-fast-sync-139944b2cf15` | 1 ms | 2168 | 515 | 1653 | 0 |

两轮均零应用事件丢失，所有回报的提交均通过核对。表中的统计覆盖整个记录，包括预热与收尾。合并指没有被绘制而被后续修订越过的请求，计划槽位跳过单独计数。错报修订的回归测试验证了核对失败时不会更新元数据。

原始事件在每轮目录的 `app_events.csv`。复核时可以直接读原始数据并输出计数。需要据此计算请求到提交的时延时，先用 `--record` 将该轮核对证据写入 `metadata.json`，再重新生成统计。

```bash
python -m analyze.revisions --run-dir "$RUN_DIR" --record
python -m analyze --run-dir "$RUN_DIR"
python -m tools.validate_run "$RUN_DIR"
```
