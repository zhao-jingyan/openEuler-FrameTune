# 测量数据契约 v1

本契约定义 FrameTune 当前 RTG 实验的运行目录、应用事件、调度事件和后台样本。实现以 [JSON Schema](../schemas/contract-v1.schema.json) 和 [validate_run.py](../tools/validate_run.py) 为准。

## 运行目录

```text
runs/<run_id>/
  config.json
  metadata.json
  status.json
  summary.json
  app_events.csv
  sched_events.csv
  background.csv
  lifecycle.jsonl
  logs/
```

采集关闭时仍保留 `sched_events.csv` 表头。失败运行至少保留 `config.json` 和 `status.json`。

## 时间与身份

- 应用与 runner 使用 `CLOCK_MONOTONIC` 纳秒。
- trace 事件保留原始 trace clock，并由 metadata 记录换算证据。
- 线程身份由 `boot_id + pid + tid + starttime_ticks` 确定。
- `frame_id` 是应用观察到的帧编号，不是显示器实际呈现编号。

## 实验条件

`strategy.kind` 固定为 `default`。同一次成对实验只通过 demo 的 `--rtg` 参数区分：

- 不传 `--rtg`：RTG 内核存在，但不建立活动 RTG 组。
- 传 `--rtg`：Qt GUI/Render 加入 RTG 组并执行 Begin/Margin/End。

运行窗口由 `measurement.start_at_ns + warmup_ns + duration_ns` 定义。runner 在启动后写入唯一共同起点，所有模块使用同一时间窗。

## 必须记录的结果

- 阶段 p95/p99 和超预算比例。
- request→submit p95/p99。
- 提交间隔 p95/p99。
- 更新迟到、跳过、合并和未提交数。
- 后台任务数与每秒吞吐。
- RTG 组号、加入线程数、Begin/End 次数和 RTG 错误。
- 调度采集的时钟证据、丢失数和时间线。

`summary.json` 的资格字段分别表示性能比较、请求延迟和调度归因是否可用；缺失值必须为 null，不能用 0 代替。

## 校验

```sh
python3 tools/validate_run.py runs/<run_id>
python3 -m unittest discover -s tests -v
```

原始轨迹、构建产物和本地运行数据不进入版本控制。
