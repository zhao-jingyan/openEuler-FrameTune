#!/usr/bin/env python3
"""把已提交 revision 的墙钟路径与零丢失、已对时的调度区间相交。"""

import argparse
from collections import Counter, defaultdict
import csv
import json
import re
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from analyze.alignment import verify_parsed_alignment
from analyze.scheduler import scheduler_metrics
from collector.normalize import PRINTED
from tools.analyze_phase_a import holm_adjust, paired_permutation_pvalue
from tools.validate_run import validate_run

STATES = ("running", "runnable", "blocked", "unknown")
PHASES = ("planned_request", "request_stage_end", "stage_sync", "sync_render_end", "render_end_submit")


def split(intervals, begin, end):
    """没有证据覆盖的时间归为 unknown，不能默认为睡眠。"""
    times = Counter({state: 0 for state in STATES})
    for left, right, state in intervals:
        if left >= end:
            break
        if right <= begin:
            continue
        times[state] += max(0, min(right, end) - max(left, begin))
    remaining = end - begin - sum(times.values())
    if remaining < 0:
        raise ValueError("调度区间重叠，不能归因")
    times["unknown"] += remaining
    return dict(times)


def frames(rows, lower, upper, period, intervals=None, swaps=None):
    """一帧只在预定时间、各应用边界及提交均有序时纳入。"""
    revisions, render_end = defaultdict(dict), {}
    requested = Counter()
    counts = Counter()
    for row in rows:
        kind = row["event"]
        if kind == "RENDER_END":
            render_end[row["frame_id"]] = row
        elif kind in ("UPDATE_REQUEST", "STAGE_END", "SYNC_CONSUME", "FRAME_SUBMIT"):
            rev = row["revision"]
            if kind == "UPDATE_REQUEST" and lower <= row["planned_ns"] < upper:
                requested[rev] += 1
            revisions[rev][kind] = row
        elif kind == "UPDATE_SKIPPED" and lower <= row["planned_ns"] < upper:
            counts["skipped"] += 1
    items = []
    counts["requested"] = sum(requested.values())
    for rev, total in requested.items():
        events = revisions[rev]
        submit = events.get("FRAME_SUBMIT")
        if not submit:
            counts["unsubmitted"] += 1
            continue
        stop = submit["timestamp_ns"]
        if stop > upper:
            counts["submit_after_window"] += 1
            continue
        request, stage, sync = (events.get(key) for key in ("UPDATE_REQUEST", "STAGE_END", "SYNC_CONSUME"))
        render = render_end.get(submit["frame_id"])
        if (total != 1 or not all((request, stage, sync, render))
                or sync["frame_id"] != submit["frame_id"]
                or not (sync["thread_key"] == render["thread_key"] == submit["thread_key"])
                or request["thread_key"] != stage["thread_key"]):
            counts["invalid_path"] += 1
            continue
        planned = request["planned_ns"]
        boundaries = (planned, request["timestamp_ns"], stage["timestamp_ns"], sync["timestamp_ns"],
                      render["timestamp_ns"], stop)
        if list(boundaries) != sorted(boundaries):
            counts["invalid_path"] += 1
            continue
        row = {key: b-a for key, a, b in zip(PHASES, boundaries, boundaries[1:])}
        row.update(total=stop-planned, late=stop>planned+period)
        if row["late"]:
            counts["deadline_crossed_after_render_end"] += render["timestamp_ns"] <= planned + period
        if intervals is not None:
            gui, render_tid = request["thread_key"], submit["thread_key"]
            for key, tid, a, b in zip(PHASES, (gui, gui, render_tid, render_tid, render_tid),
                                      boundaries, boundaries[1:]):
                for state, duration in split(intervals[tid], a, b).items():
                    row[f"{key}.{state}"] = duration
                    row[state] = row.get(state, 0) + duration
            # 仅作量级反事实：删除全部观测等待并非生产策略可达收益。
            if row["unknown"] == 0 and row["late"]:
                row["queue_removal_crosses_deadline"] = row["total"] - row["runnable"] <= period
                row["post_render_block_removal_crosses_deadline"] = (
                    row["total"] - row["render_end_submit.blocked"] <= period)
        if swaps is not None:
            key = submit["thread_key"]
            candidates = [(a, b, api) for a, b, api in swaps[key] if boundaries[-2] <= a < b <= stop]
            if len(candidates) == 1:
                start, finish, api = candidates[0]
                counts["swap_matched"] += 1
                row["swap_call"] = finish - start
                row["swap_api"] = api
                if intervals is not None:
                    for state, span in split(intervals[key], start, finish).items():
                        row[f"swap_call.{state}"] = span
            elif candidates:
                counts["swap_ambiguous"] += 1
        items.append(row)
    counts["complete"] = len(items)
    counts["complete_late"] = sum(row["late"] for row in items)
    counts["complete_precise"] = sum(row.get("unknown") == 0 for row in items)
    return items, counts


def switch_priorities(run_dir, meta, lower, upper, offset):
    """CSV 不带 prio；从已与 raw 核对的文本读切入时内核优先级范围。"""
    keys = {t["tid"]: t["thread_key"] for t in meta["threads"]}
    priorities = {key: Counter() for key in keys.values()}
    with (run_dir / "sched_trace.txt").open(encoding="utf-8", errors="replace") as trace:
        for line in trace:
            if "sched_switch:" not in line:
                continue
            event = PRINTED.fullmatch(line.rstrip("\n"))
            if not event or event[5] != "sched_switch":
                continue
            time = int(event[3]) * 10**9 + int(event[4]) * 10**3 + offset
            if not lower <= time < upper:
                continue
            target = re.search(r" ==> next_comm=.* next_pid=([0-9]+) next_prio=(-?[0-9]+)$", event[6])
            if target and (key := keys.get(int(target[1]))) is not None:
                priorities[key][int(target[2])] += 1
    return {key: dict(sorted(hist.items())) for key, hist in priorities.items()}


def analyze(run_dir):
    parsed = {}
    errors = validate_run(run_dir, parsed=parsed)
    if errors:
        raise ValueError(f"{run_dir}: {'；'.join(errors[:10])}")
    config, meta, status, summary = (parsed["documents"][key] for key in ("config", "metadata", "status", "summary"))
    if not summary["eligibility"]["performance_comparison"] or meta["revision_submission"]["state"] != "verified":
        raise ValueError(f"{run_dir} 未通过性能/逐帧验收")
    measurement = config["measurement"]
    lower = measurement["start_at_ns"] + measurement["warmup_ns"]
    upper = lower + measurement["duration_ns"]
    intervals, alignment, scheduler_issue = None, None, None
    if config["capture"]["scheduler"]:
        verification = verify_parsed_alignment(run_dir, parsed)
        alignment = verification["alignment"]
        verified = dict(meta, clock=dict(meta["clock"], alignment=alignment))
        _, timeline, scheduler_issue = scheduler_metrics(parsed["records"]["sched_events.csv"], verified, lower, upper,
                                                         config, status["lost_events"])
        if not timeline:
            raise ValueError(f"{run_dir}: 没有可用的调度时间线：{scheduler_issue}")
        intervals = defaultdict(list)
        for tid, begin, end, state, _ in timeline:
            intervals[tid].append((begin, end, state))
    swaps = None
    if (swap_path := run_dir / "swap-api.csv").is_file():
        swaps = defaultdict(list)
        keys = {t["tid"]: t["thread_key"] for t in meta["threads"]}
        with swap_path.open(newline="") as stream:
            for row in csv.DictReader(stream):
                if row["api"] not in ("glXSwapBuffers", "eglSwapBuffers"):
                    raise ValueError(f"{run_dir}: swap API 证据有丢失或未知格式")
                if (tid := int(row["tid"])) in keys:
                    swaps[keys[tid]].append((int(row["begin_ns"]), int(row["end_ns"]), row["api"]))
    rows, counts = frames(parsed["records"]["app_events.csv"], lower, upper,
                          config["workload"]["update_period_ns"], intervals, swaps)
    if counts["requested"] != summary["metrics"]["frame_requested_count"] or counts["invalid_path"]:
        raise ValueError(f"{run_dir} 的路径或请求数不一致：{counts}")
    output = dict(counts=dict(counts), alignment=alignment, scheduler_issue=scheduler_issue)
    if swaps is not None:
        output["swap_apis"] = dict(Counter(row["swap_api"] for row in rows if "swap_api" in row))
    if alignment:
        output["switch_in_priorities"] = switch_priorities(run_dir, meta, lower, upper, alignment["offset_ns"])
    for label, selected in (("late", [row for row in rows if row["late"]]), ("all", rows)):
        precise = [row for row in selected if row.get("unknown") == 0]
        series = {}
        for key in (*PHASES, "total"):
            if selected:
                series[key] = statistics.median(row[key] for row in selected) / 1e6
        if precise:
            for key in (*STATES, *(f"{phase}.{state}" for phase in PHASES for state in STATES)):
                series[key] = statistics.median(row[key] for row in precise) / 1e6
        for key in ("swap_call", *(f"swap_call.{state}" for state in STATES)):
            matched = [row[key] for row in selected if key in row]
            if matched:
                series[key] = statistics.median(matched) / 1e6
        if label == "late" and precise:
            series["queue_removal_share"] = statistics.mean(row["queue_removal_crosses_deadline"] for row in precise)
            series["post_render_block_removal_share"] = statistics.mean(
                row["post_render_block_removal_crosses_deadline"] for row in precise)
        output[label] = series
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("probe_dir", type=Path)
    args = parser.parse_args()
    manifest = json.loads((args.probe_dir / "probe.json").read_text())
    if manifest["status"] != "completed":
        parser.error("拒绝把未完成的探针当作正式证据")
    output = {key: manifest[key] for key in ("setup", "scene", "trace", "cases")}
    output["rows"] = [dict(row, attribution=analyze(args.probe_dir / row["path"])) for row in manifest["rows"]]
    summary = output["summary"] = {}
    for case in output["cases"]:
        runs = [row for row in output["rows"] if row["case"] == case]
        if not runs:
            continue
        metrics = ("frame_on_time_ratio", "background_tasks_per_s", "frame_lateness_p99_ns",
                   "frame_max_consecutive_miss", "frame_unsubmitted_rate", "update_skipped_count")
        values = summary[case] = {}
        for key in metrics:
            observed = [r["metrics"][key] for r in runs if r["metrics"][key] is not None]
            values[key] = statistics.median(observed) if observed else None
        values["on_time_per_planned"] = statistics.median(
            r["metrics"]["frame_on_time_count"] / r["metrics"]["update_planned_count"] for r in runs)
        for label in ("all", "late"):
            keys = set().union(*(r["attribution"][label].keys() for r in runs))
            values[label] = {key: statistics.median(r["attribution"][label][key] for r in runs
                                                    if key in r["attribution"][label]) for key in sorted(keys)}
        values["counts"] = dict(sum((Counter(r["attribution"]["counts"]) for r in runs), Counter()))
    pairs = output["paired_on_time"] = {}
    baseline = {r["rep"]: r["metrics"] for r in output["rows"] if r["case"] == "default"}
    if baseline:
        for case in output["cases"]:
            if case == "default":
                continue
            arm = {r["rep"]: r["metrics"] for r in output["rows"] if r["case"] == case}
            if arm.keys() != baseline.keys():
                raise ValueError(f"{case} 与 default 的成对轮次不一致")
            left, right = ([side[rep]["frame_on_time_ratio"] for rep in sorted(baseline)] for side in (baseline, arm))
            diffs = [b-a for a, b in zip(left, right)]
            throughput = [arm[rep]["background_tasks_per_s"] / baseline[rep]["background_tasks_per_s"] - 1
                          for rep in sorted(baseline) if baseline[rep]["background_tasks_per_s"]]
            pairs[case] = dict(median_delta=statistics.median(diffs), wins=sum(d > 0 for d in diffs),
                               ties=sum(d == 0 for d in diffs), n=len(diffs),
                               median_throughput_change=statistics.median(throughput) if throughput else None,
                               p_exact=paired_permutation_pvalue(left, right) if len(diffs) <= 16 else None)
        for pair, adjusted in zip(pairs.values(), holm_adjust([p["p_exact"] for p in pairs.values()])):
            pair["p_holm_within_scene"] = adjusted
    print(json.dumps(output, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
