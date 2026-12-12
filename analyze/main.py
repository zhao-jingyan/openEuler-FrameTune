"""按 S0 契约生成统计与可选逐线程调度时间线。"""

import argparse
from collections import defaultdict
import csv
import json
import os
from pathlib import Path
import sys
import tempfile

from tools.validate_run import SCHEMA_PATH, _check_schema, _read_json, validate_run

from .scheduler import scheduler_metrics

VERSION = "1.0.0"


def quantile(values, percentile):
    if not values:
        return None
    return sorted(values)[(percentile * len(values) + 99) // 100 - 1]


def app_metrics(events, config, lower, upper, clean, verified):
    metrics = {}
    reasons = []
    begins, ends, submitted = {}, {}, {}
    requests, consumed, submits = [], set(), []
    skipped = 0
    for row in events:
        kind, time = row["event"], row["timestamp_ns"]
        if kind in ("UPDATE_REQUEST", "UPDATE_SKIPPED") and lower <= row["planned_ns"] < upper:
            if kind == "UPDATE_REQUEST":
                requests.append(row)
            else:
                skipped += 1
        elif kind == "STAGE_BEGIN" and lower <= time < upper:
            begins[row["stage_id"]] = row
        elif kind == "STAGE_END":
            ends[row["stage_id"]] = row
        elif kind == "SYNC_CONSUME":
            consumed.add(row["revision"])
        elif kind == "FRAME_SUBMIT":
            revision = row["revision"]
            submitted[revision] = min(time, submitted.get(revision, time))
            if lower <= time < upper:
                submits.append(time)

    stages = []
    for stage, begin in begins.items():
        end = ends.get(stage)
        if not end or any(begin[field] != end[field] for field in ("thread_key", "revision")):
            reasons.append("incomplete_stage_pairs")
            continue
        stages.append(end["timestamp_ns"] - begin["timestamp_ns"])

    # 更新分母按采样窗内的计划槽位计；匹配可延伸到排空期。
    first_slot = config["measurement"]["start_at_ns"]
    period = config["workload"]["update_period_ns"]
    no_submit = {r["revision"] for r in requests} - submitted.keys()
    latest_consume = max(consumed, default=0)
    coalesced = {r for r in no_submit - consumed if r < latest_consume}
    latencies = [submitted[r["revision"]] - r["timestamp_ns"] for r in requests if r["revision"] in submitted]
    ordered_submits = sorted(submits)
    intervals = [b - a for a, b in zip(ordered_submits, ordered_submits[1:])]
    over_budget = sum(duration > config["workload"]["stage_budget_ns"] for duration in stages)
    metrics.update(
        stage_count=len(stages), stage_over_budget_count=over_budget,
        stage_over_budget_ratio=over_budget / len(stages) if stages else None,
        update_planned_count=((upper - first_slot + period - 1) // period
                              - (lower - first_slot + period - 1) // period),
        update_requested_count=len(requests) if clean else None,
        update_skipped_count=skipped if clean else None,
        update_late_count=sum(row["timestamp_ns"] > row["planned_ns"] for row in requests) if clean else None,
        update_coalesced_count=len(coalesced) if clean else None,
        update_unsubmitted_count=len(no_submit - coalesced) if clean else None,
    )
    period = config["workload"]["update_period_ns"]
    frame_values = {
        "frame_period_ns": period,
        "frame_requested_count": None,
        "frame_submitted_count": None,
        "frame_on_time_count": None,
        "frame_deadline_miss_count": None,
        "frame_late_1_period_count": None,
        "frame_late_2_period_count": None,
        "frame_late_3plus_period_count": None,
        "frame_unsubmitted_count": None,
        "frame_on_time_ratio": None,
        "frame_deadline_miss_rate": None,
        "frame_unsubmitted_rate": None,
        "frame_late_2plus_rate": None,
        "frame_lateness_p95_ns": None,
        "frame_lateness_p99_ns": None,
        "frame_max_consecutive_miss": None,
    }
    if clean and verified:
        ordered_requests = sorted(
            requests, key=lambda row: (row["planned_ns"], row["revision"]))
        lateness = []
        on_time = late_1 = late_2 = late_3plus = unsubmitted = 0
        longest = current = 0
        for request in ordered_requests:
            submit = submitted.get(request["revision"])
            if submit is None:
                unsubmitted += 1
                current += 1
                longest = max(longest, current)
                continue
            deadline = request["planned_ns"] + period
            excess = max(0, submit - deadline)
            lateness.append(excess)
            if excess == 0:
                current = 0
                on_time += 1
                continue
            missed_periods = (excess - 1) // period + 1
            if missed_periods == 1:
                late_1 += 1
            elif missed_periods == 2:
                late_2 += 1
            else:
                late_3plus += 1
            current += 1
            longest = max(longest, current)
        requested = len(ordered_requests)
        frame_values.update(
            frame_requested_count=requested,
            frame_submitted_count=len(lateness),
            frame_on_time_count=on_time,
            frame_deadline_miss_count=requested - on_time,
            frame_late_1_period_count=late_1,
            frame_late_2_period_count=late_2,
            frame_late_3plus_period_count=late_3plus,
            frame_unsubmitted_count=unsubmitted,
            frame_on_time_ratio=on_time / requested if requested else None,
            frame_deadline_miss_rate=((requested - on_time) / requested
                                     if requested else None),
            frame_unsubmitted_rate=(unsubmitted / requested if requested else None),
            frame_late_2plus_rate=((late_2 + late_3plus) / requested
                                   if requested else None),
            frame_lateness_p95_ns=quantile(lateness, 95),
            frame_lateness_p99_ns=quantile(lateness, 99),
            frame_max_consecutive_miss=longest,
        )
    metrics.update(frame_values)
    for name, values in (("stage", stages), ("submit_interval", intervals if clean else []),
                         ("request_to_submit", latencies if clean and verified else [])):
        for pct in (95, 99):
            metrics[f"{name}_p{pct}_ns"] = quantile(values, pct)
    if not clean:
        reasons.append("app_events_lost_or_unknown")
    if not verified:
        reasons.append("revision_submission_unverified")
    return metrics, reasons


def background_metrics(rows, lower, upper, workers, loss):
    if not workers:
        return None, None, None
    if loss != 0:
        return None, None, "background_events_lost_or_unknown"
    intervals = defaultdict(list)
    for row in rows:
        start, end = row["interval_start_ns"], row["timestamp_ns"]
        if end > lower and start < upper:
            intervals[row["worker_id"]].append((start, end, row["completed_tasks"]))
    if len(intervals) != workers:
        return None, None, "background_window_incomplete"
    total = 0
    for worker in intervals.values():
        cursor = lower
        for start, end, count in sorted(worker):
            if start != cursor or end > upper:
                return None, None, "background_window_incomplete"
            cursor = end
            total += count
        if cursor != upper:
            return None, None, "background_window_incomplete"
    return total, total * 1_000_000_000 / (upper - lower), None


def calculate(data):
    documents, rows = data["documents"], data["records"]
    config, status = documents["config"], documents["status"]
    summary = {key: config[key] for key in ("schema_version", "run_id", "data_origin")}
    if "experiment" in config:
        summary["experiment"] = config["experiment"]
    summary.update(analysis_state="failed", metrics=None, thread_metrics=[], eligibility={
        "performance_comparison": False, "request_latency": False, "scheduler_attribution": False,
        "reasons": ["run_not_completed"],
    })
    if status["state"] != "completed":
        return summary, []
    meta = documents["metadata"]
    measurement = config["measurement"]
    lower = measurement["start_at_ns"] + measurement["warmup_ns"]
    upper = lower + measurement["duration_ns"]
    loss = status["lost_events"]
    clean = loss["app"] == 0
    verified = meta["revision_submission"]["state"] == "verified"
    metrics, reasons = app_metrics(rows["app_events.csv"], config, lower, upper, clean, verified)
    tasks, rate, bg_issue = background_metrics(rows["background.csv"], lower, upper,
                                               config["competition"]["workers"], loss["background"])
    metrics.update(background_tasks=tasks, background_tasks_per_s=rate)
    threads, timeline, sched_issue = scheduler_metrics(rows["sched_events.csv"], meta, lower, upper, config, loss)
    restrictions = []
    if config["data_origin"] == "synthetic":
        restrictions.append("synthetic_fixture")
    if not all(config["frozen"].values()):
        restrictions.append("experiment_not_frozen")
    if any(value != 0 for value in loss.values()):
        restrictions.append("stream_loss_or_unknown")
    if status["issues"] or any(code not in (0, None) for code in status["exit_codes"].values()):
        restrictions.append("run_has_issues")
    if bg_issue:
        restrictions.append(bg_issue)
    if "incomplete_stage_pairs" in reasons:
        restrictions.append("incomplete_stage_pairs")
    if not metrics["stage_count"]:
        restrictions.append("no_stage_samples")
    if config["capture"]["scheduler"] and sched_issue:
        restrictions.append(sched_issue)
    summary.update(analysis_state="completed", metrics=metrics, thread_metrics=threads, eligibility={
        "performance_comparison": not restrictions,
        "request_latency": clean and verified,
        "scheduler_attribution": any(t["precise"] for t in threads),
        "reasons": list(dict.fromkeys(restrictions + reasons + ([sched_issue] if sched_issue else []))),
    })
    return summary, timeline


def write_summary(path, summary):
    with tempfile.NamedTemporaryFile(mode="w", dir=path, encoding="utf-8", delete=False) as handle:
        try:
            json.dump(summary, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.close()
            os.replace(handle.name, path / "summary.json")
        finally:
            Path(handle.name).unlink(missing_ok=True)


def analyze(run_dir, timeline_path=None):
    parsed = {}
    errors = validate_run(run_dir, parsed=parsed, include_summary=False)
    if errors:
        raise ValueError("运行目录不符合契约：\n" + "\n".join(errors[:25]))
    return analyze_parsed(run_dir, parsed, timeline_path)


def analyze_parsed(run_dir, parsed, timeline_path=None):
    """分析并写入已通过契约校验的同一份解析数据。"""
    summary, timeline = calculate(parsed)
    errors = []
    _check_schema(summary, "summary", _read_json(SCHEMA_PATH), "summary.json", errors)
    if errors:
        raise ValueError("\n".join(errors))
    if timeline_path is not None:
        if not timeline:
            raise ValueError("没有可导出的时间线：需要有调度事件且具备时钟和数据完整性证据")
        with timeline_path.open("x", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(("thread_key", "start_ns", "end_ns", "state", "cpu"))
            writer.writerows(timeline)
    write_summary(run_dir, summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(prog="frametune-analyze", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION} (contract {VERSION})")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--timeline", type=Path, help="另存调度时间线 CSV；拒绝覆盖已有文件")
    args = parser.parse_args(argv)
    try:
        summary = analyze(args.run_dir, args.timeline)
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 5
    print(args.run_dir / "summary.json")
    return 0 if summary["analysis_state"] == "completed" else 5
