"""将已验证的调度区间与采样窗口内的应用阶段求交。"""

import argparse
from bisect import bisect_right
from collections import defaultdict
import csv
from pathlib import Path
import sys

from tools.validate_run import validate_run

from .scheduler import scheduler_metrics


COLUMNS = ("stage_id", "revision", "thread_key", "start_ns", "end_ns", "wall_ns",
           "running_ns", "runnable_ns", "blocked_ns", "unknown_ns")


def stage_states(events, timeline, lower, upper):
    segments = defaultdict(list)
    for key, start, end, state, _ in timeline:
        segments[key].append((start, end, state))
    ends = {key: [row[1] for row in rows] for key, rows in segments.items()}
    finished = {row["stage_id"]: row["timestamp_ns"] for row in events if row["event"] == "STAGE_END"}
    for row in events:
        start, key, stage = row["timestamp_ns"], row["thread_key"], row["stage_id"]
        if row["event"] != "STAGE_BEGIN" or not lower <= start < upper or stage not in finished:
            continue
        end = finished[stage]
        spans = segments[key]
        values = dict.fromkeys(("running", "runnable", "blocked"), 0)
        for index in range(bisect_right(ends.get(key, []), start), len(spans)):
            a, b, state = spans[index]
            if a >= end:
                break
            if state in values:
                values[state] += max(0, min(end, b) - max(start, a))
        unknown = end - start - sum(values.values())
        yield stage, row["revision"], key, start, end, end - start, *values.values(), unknown


def phases(run_dir):
    data = {}
    if errors := validate_run(run_dir, parsed=data, include_summary=False):
        raise ValueError("；".join(errors[:10]))
    return phases_parsed(data)


def phases_parsed(data):
    """分解已通过契约校验的阶段和调度记录。"""
    config, status, meta = (data["documents"][name] for name in ("config", "status", "metadata"))
    if status["state"] != "completed":
        raise ValueError("阶段调度归因需要已完成的运行")
    m = config["measurement"]
    lower = m["start_at_ns"] + m["warmup_ns"]
    upper = lower + m["duration_ns"]
    records = data["records"]
    events = records["app_events.csv"]
    coverage_end = upper
    alignment = meta["clock"]["alignment"]
    if alignment["state"] == "verified":
        # 指标以阶段起点选样；收尾跨窗时仅延伸到同时钟证据仍覆盖的位置。
        max_stage_end = max((row["timestamp_ns"] for row in events if row["event"] == "STAGE_END"), default=upper)
        verified_end = alignment["valid_to_trace_ns"] + alignment["offset_ns"] - alignment["uncertainty_ns"]
        coverage_end = max(upper, min(max_stage_end, verified_end))
    _, timeline, reason = scheduler_metrics(records["sched_events.csv"], meta, lower, coverage_end,
                                            config, status["lost_events"])
    if not timeline:
        raise ValueError(f"无可归因调度时间线：{reason}")
    return list(stage_states(events, timeline, lower, upper))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        rows = phases(args.run_dir)
        with args.output.open("x", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(COLUMNS)
            writer.writerows(rows)
    except (OSError, ValueError, KeyError) as error:
        print(error, file=sys.stderr)
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main())
