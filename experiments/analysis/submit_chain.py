"""核对 Qt 提交间隔和渲染等待，离线判定关口 A-R。"""

import argparse
from bisect import bisect_right
from collections import defaultdict
from fractions import Fraction
import json
from pathlib import Path
from statistics import mean, median
import sys

from experiments.batches.run_p1 import build_plan, remaining_entries
from tools.validate_run import _read_json, validate_run

from analyze.alignment import verify_parsed_alignment
from analyze.main import calculate, quantile
from analyze.revisions import FRAME_ORDER, audit_parsed
from experiments.analysis.p1 import groups


VERSION = 1
MIN_INTERVALS = 1_000
STATES = ("running", "runnable", "blocked")
WINDOWS = ("stage_end_to_frame_begin", "render_end_to_submit")


def measure_window(spans, ends, start, end):
    times = dict.fromkeys(STATES, 0)
    if start >= end:
        return times
    cursor = start
    for index in range(bisect_right(ends, start), len(spans)):
        a, b, state = spans[index]
        if a >= end:
            break
        if max(a, start) != cursor or state not in times:
            raise ValueError(f"渲染等待窗口在 {cursor} ns 缺少明确的调度状态")
        until = min(end, b)
        times[state] += until - cursor
        cursor = until
    if cursor != end:
        raise ValueError(f"渲染等待窗口在 {cursor} ns 缺少尾部覆盖")
    return times


def submit_metrics(app, timeline, render_key, lower, upper):
    # 调用方已通过 K1 核对整条帧链。槽位取同步回调实际消费的修订。
    requests, stage_ends, frames = {}, defaultdict(list), defaultdict(dict)
    for row in app:
        kind, revision = row["event"], row["revision"]
        if kind == "UPDATE_REQUEST":
            requests[revision] = row["update_id"]
        elif kind == "STAGE_END":
            stage_ends[revision].append(row["timestamp_ns"])
        elif kind in FRAME_ORDER:
            frames[row["frame_id"]][kind] = row

    swaps = []
    for frame_id, frame in frames.items():
        submit = frame.get("FRAME_SUBMIT")
        if submit is None or not lower <= submit["timestamp_ns"] < upper:
            continue
        if submit["thread_key"] != render_key:
            raise ValueError(f"帧 {frame_id} 的提交线程与登记不符")
        swaps.append(submit)
    swaps.sort(key=lambda row: (row["timestamp_ns"], row["seq"]))
    intervals = []
    for previous, current in zip(swaps, swaps[1:]):
        start, end = previous["timestamp_ns"], current["timestamp_ns"]
        prior_revision = frames[previous["frame_id"]]["SYNC_CONSUME"]["revision"]
        revision = frames[current["frame_id"]]["SYNC_CONSUME"]["revision"]
        intervals.append((start, end, current["frame_id"], revision, requests[revision] - requests[prior_revision]))

    all_lengths = [end - start for start, end, *_ in intervals]
    adjacent = [end - start for start, end, _, _, slots in intervals if slots == 1]
    span = [(a, b, state) for key, a, b, state, _ in timeline if key == render_key]
    ends = [b for _, b, _ in span]
    # 稳定排序，等长时保留原先较早提交的次序。
    longest = sorted(intervals, key=lambda row: row[0] - row[1])[:(len(intervals) + 99) // 100]
    tail = []
    for start, end, frame_id, revision, slots in longest:
        frame = frames[frame_id]
        sync = frame["SYNC_CONSUME"]["timestamp_ns"]
        finished = [t for t in stage_ends[revision] if t <= sync]
        if len(finished) != 1:
            raise ValueError(f"帧 {frame_id} 的修订 {revision} 缺少唯一的计算完成时间")
        boundaries = ((finished[0], frame["FRAME_BEGIN"]["timestamp_ns"]),
                      (frame["RENDER_END"]["timestamp_ns"], end))
        windows = {key: measure_window(span, ends, max(start, a), min(end, b))
                   for key, (a, b) in zip(WINDOWS, boundaries)}
        tail.append(dict(frame_id=frame_id, revision=revision, update_id=requests[revision], slot_delta=slots,
                         previous_submit_ns=start, submit_ns=end, interval_ns=end - start, windows=windows,
                         runnable_ns=sum(window["runnable"] for window in windows.values())))

    return dict(submit_interval_count=len(intervals), submit_interval_p99_ns=quantile(all_lengths, 99),
                adjacent_interval_count=len(adjacent), adjacent_interval_p99_ns=quantile(adjacent, 99),
                tail_interval_mean_ns=mean(row["interval_ns"] for row in tail) if tail else None,
                tail_runnable_mean_ns=mean(row["runnable_ns"] for row in tail) if tail else None,
                tail_window_means_ns={key: {state: mean(row["windows"][key][state] for row in tail)
                                             for state in STATES} for key in WINDOWS} if tail else {},
                tail=tail)


def inspect_run(run, *, expected=None):
    data = {}
    if errors := validate_run(run, parsed=data, include_summary=False):
        raise ValueError("；".join(errors[:10]))
    config, status, meta = (data["documents"][key] for key in ("config", "status", "metadata"))
    if config["run_id"] != run.name:
        raise ValueError("配置的运行编号与目录不一致")
    if expected is not None:
        plan, config_id = expected
        actual = dict(config, run_id=config_id, measurement=dict(config["measurement"], start_at_ns=None))
        if actual != plan or not run.name.startswith(config_id + "-"):
            raise ValueError("实测配置与冻结预设不同")
    if (config["data_origin"] != "measurement" or status["state"] != "completed" or status["issues"]
            or any(value != 0 for value in status["lost_events"].values())
            or any(code not in (0, None) for code in status["exit_codes"].values())):
        raise ValueError("需要无丢失、无异常退出的实测数据")
    roles = {role: [t for t in meta["threads"] if role in t["roles"]] for role in ("gui", "render")}
    if (any(len(threads) != 1 for threads in roles.values())
            or roles["gui"][0]["tid"] == roles["render"][0]["tid"]):
        raise ValueError("需要登记不同 TID 的 GUI 与渲染线程")
    environment = meta["environment"]
    if (environment["effective_cpus"] != config["execution"]["cpus"]
            or environment["graphics_backend"] != "opengl" or environment["render_loop"] != "threaded"
            or environment["os_name"] != "openEuler"
            or any(roles[role][0]["original_nice"] != 0 for role in roles)):
        raise ValueError("实际环境与 CPU、Qt 或默认 nice 预设不符")

    control = verify_control(data, roles)
    alignment = verify_parsed_alignment(run, data)["alignment"]
    meta["clock"]["alignment"] = alignment
    revision_audit = audit_parsed(run, data)
    meta["revision_submission"]["state"] = "verified"
    summary, timeline = calculate(data)
    reasons = set(summary["eligibility"]["reasons"]) - {"experiment_not_frozen"}
    if reasons or not summary["eligibility"]["scheduler_attribution"]:
        raise ValueError(f"运行证据不完整：{', '.join(sorted(reasons))}")
    measure = config["measurement"]
    lower = measure["start_at_ns"] + measure["warmup_ns"]
    upper = lower + measure["duration_ns"]
    app = data["records"]["app_events.csv"]
    result = submit_metrics(app, timeline, roles["render"][0]["thread_key"], lower, upper)
    issues = []
    if min(result["submit_interval_count"], result["adjacent_interval_count"]) < MIN_INTERVALS:
        issues.append(f"全量及相邻槽位各需至少 {MIN_INTERVALS} 个间隔")
    metrics = summary["metrics"]
    missing = sum(metrics[key] for key in ("update_skipped_count", "update_coalesced_count", "update_unsubmitted_count"))
    planned = metrics["update_planned_count"]
    delays = [r["timestamp_ns"] - r["planned_ns"] for r in app
              if r["event"] == "UPDATE_REQUEST" and lower <= r["planned_ns"] < upper]
    return dict(metrics=dict(metrics, **result, update_unindependent_count=missing,
                             update_unindependent_ratio=missing / planned,
                             update_lateness_p95_ns=quantile(delays, 95), update_lateness_p99_ns=quantile(delays, 99)),
                issues=issues, alignment=alignment, revision_audit=revision_audit, threads=roles, control=control,
                scheduling=groups(run, config["competition"]["workers"]), environment=environment,
                provenance=meta["provenance"])


def verify_control(data, roles):
    config = data["documents"]["config"]
    strategy = config["strategy"]
    events = data["records"]["control_events.csv"]
    if strategy["kind"] == "default":
        if events:
            raise ValueError("默认组出现控制调用")
        return []
    expected = {roles[role][0]["thread_key"] for role in strategy["target_roles"]}
    if {row["thread_key"] for row in events} != expected:
        raise ValueError("控制线程与预设目标不一致")
    start = config["measurement"]["start_at_ns"]
    drained = [row["timestamp_ns"] for row in data["lifecycle"]
               if row["module"] == "demo" and row["event"] == "drained"]
    if len(drained) != 1:
        raise ValueError("需要唯一的 demo 排空证据")
    exits = {threads[0]["thread_key"]: threads[0]["exited_ns"] for threads in roles.values()}
    for key in expected:
        calls = [row for row in events if row["thread_key"] == key]
        if ([row["operation"] for row in calls] != ["read", "set", "restore"]
                or any(row["outcome"] != "ok" for row in calls)):
            raise ValueError(f"{key} 缺少成功的读取、设置和恢复记录")
        read, set_value, restore = calls
        if (read["observed_nice"] != 0 or set_value["observed_nice"] != strategy["target_nice"]
                or restore["observed_nice"] != 0 or exits[key] is None
                or not (read["call_end_ns"] <= set_value["call_start_ns"] <= set_value["call_end_ns"] < start
                        < drained[0] <= restore["call_start_ns"] <= restore["call_end_ns"] < exits[key])):
            raise ValueError(f"{key} 缺少采样前生效或排空后、退出前恢复的证据")
    return events


def compare(measurements):
    results = []
    submit_p99 = "submit_interval_p99_ns"
    for workers in (4, 8):
        pairs = [(measurements[block, 0], measurements[block, workers]) for block in (1, 2, 3)]
        keys = (submit_p99, "tail_runnable_mean_ns", "tail_interval_mean_ns", "adjacent_interval_p99_ns")
        deltas = {key: [b[key] - a[key] for a, b in pairs] for key in keys}
        median_deltas = {key: median(values) for key, values in deltas.items()}
        minimum_submit = max(0.10 * median(a[submit_p99] for a, _ in pairs), 1_000_000)
        minimum_wait = max(1_000_000, 0.50 * median_deltas["tail_interval_mean_ns"])
        passed = (all(delta > 0 for values in deltas.values() for delta in values)
                  and median_deltas[submit_p99] >= minimum_submit
                  and median_deltas["tail_runnable_mean_ns"] >= minimum_wait)
        results.append(dict(workers=workers, passed=passed, paired_deltas_ns=deltas, median_deltas_ns=median_deltas,
                            min_submit_p99_delta_ns=minimum_submit, min_tail_runnable_mean_delta_ns=minimum_wait))
    return results


def report(batch, *, phase="k5"):
    saved = _read_json(batch / "plan.json")
    if saved["phase"] != phase:
        raise ValueError("关口 A-R 只接受独立 K5 批次" if phase == "k5" else f"需要独立 {phase.upper()} 批次")
    plan, configs = build_plan(phase)
    if saved != plan or any(_read_json(batch / path) != value for path, value in configs.items()):
        raise ValueError(f"{phase.upper()} 批次计划或配置与预设不符")
    journal = batch / "runs.jsonl"
    remaining, _ = remaining_entries(journal, plan)
    rows = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    runs, measurements = {}, {}
    issues = [f"尚有 {len(remaining)} 轮未完成"] if remaining else []
    for row in rows:
        if row["state"] != "completed":
            continue
        run_id = row["run_id"]
        if not run_id or Path(run_id).name != run_id or run_id in runs:
            raise ValueError("批次日志中的运行编号无效或重复")
        print(f"核对 {run_id}", file=sys.stderr, flush=True)
        try:
            inspection = inspect_run(batch / "runs" / run_id, expected=(configs[row["config"]], row["config_id"]))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            inspection = {"issues": [str(exc)]}
        runs[run_id] = dict(block=row["block"], workers=row["workers"], condition=row.get("condition"), **inspection)
        if inspection["issues"]:
            issues.extend(f"{run_id}：{reason}" for reason in inspection["issues"])
        else:
            condition = row["workers"] if phase == "k5" else row["condition"]
            measurements[row["block"], condition] = inspection["metrics"]
    if phase == "f0a":
        return dict(analysis_version=VERSION, phase=phase, issues=issues, runs=runs,
                    comparison=compare_positions(measurements) if not issues else [])
    if phase == "f0b":
        comparison = compare_fixed(measurements, plan) if not issues else []
        return dict(analysis_version=VERSION, phase=phase, issues=issues, runs=runs, comparison=comparison,
                    passed=None if issues else any(row["passed"] for row in comparison))
    comparison = compare(measurements) if not issues else []
    selected = max((row["workers"] for row in comparison if row["passed"]), default=None)
    return dict(analysis_version=VERSION, phase="k5", passed=None if issues else selected is not None,
                selected_workers=selected, issues=issues, comparison=comparison, runs=runs)


def compare_positions(measurements):
    keys = ("submit_interval_p99_ns", "adjacent_interval_p99_ns", "tail_runnable_mean_ns",
            "update_unindependent_ratio", "background_tasks_per_s")
    return [dict(condition=role, paired_deltas={
        key: [measurements[block, role][key] - measurements[block, "default"][key] for block in (1, 2, 3)]
        for key in keys}) for role in ("gui", "render")]


def compare_fixed(measurements, plan):
    blocks = sorted({entry["block"] for entry in plan["order"]})
    conditions = {entry["target_nice"]: entry["condition"] for entry in plan["order"]
                  if entry["target_roles"] == ["render"] and entry["target_nice"] is not None}
    results = []
    for nice, condition in sorted(conditions.items(), reverse=True):
        pairs = [(measurements[block, "default"], measurements[block, condition]) for block in blocks]
        effects = defaultdict(list)
        for baseline, fixed in pairs:
            p99 = baseline["submit_interval_p99_ns"]
            tasks = baseline["background_tasks"]
            if not p99 or not tasks:
                raise ValueError("固定策略配对缺少有效的 p99 或后台吞吐基线")
            effects["submit_p99_reduction_ratio"].append(Fraction(p99 - fixed["submit_interval_p99_ns"], p99))
            effects["adjacent_p99_reduction_ns"].append(baseline["adjacent_interval_p99_ns"]
                                                       - fixed["adjacent_interval_p99_ns"])
            effects["tail_runnable_reduction_ns"].append(baseline["tail_runnable_mean_ns"]
                                                        - fixed["tail_runnable_mean_ns"])
            effects["throughput_loss_ratio"].append(Fraction(tasks - fixed["background_tasks"], tasks))
            effects["unindependent_increase_ratio"].append(
                Fraction(fixed["update_unindependent_count"], fixed["update_planned_count"])
                - Fraction(baseline["update_unindependent_count"], baseline["update_planned_count"]))
        medians = {key: median(values) for key, values in effects.items()}
        criteria = dict(
            submit_p99=all(value > 0 for value in effects["submit_p99_reduction_ratio"])
            and medians["submit_p99_reduction_ratio"] >= Fraction(1, 10),
            adjacent_p99=all(value > 0 for value in effects["adjacent_p99_reduction_ns"]),
            render_wait=all(value > 0 for value in effects["tail_runnable_reduction_ns"])
            and medians["tail_runnable_reduction_ns"] >= 1_000_000,
            throughput=all(value <= Fraction(1, 20) for value in effects["throughput_loss_ratio"]),
            independent_submissions=all(value <= Fraction(1, 200) for value in effects["unindependent_increase_ratio"]),
        )
        results.append(dict(condition=condition, target_nice=nice,
                            paired_effects={key: list(map(float, values)) for key, values in effects.items()},
                            median_effects={key: float(value) for key, value in medians.items()},
                            criteria=criteria, passed=all(criteria.values())))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--batch", type=Path, help="独立 K5 批次，输出关口 A-R 判定")
    source.add_argument("--position-batch", type=Path, help="F0a 位置对照，输出各区组配对差值")
    source.add_argument("--fixed-batch", type=Path, help="独立 F0b 批次，输出关口 B 判定")
    source.add_argument("--run-dir", type=Path, help="仅诊断单轮，允许历史数据")
    args = parser.parse_args(argv)
    try:
        if args.batch:
            value = report(args.batch)
        elif args.position_batch:
            value = report(args.position_batch, phase="f0a")
        elif args.fixed_batch:
            value = report(args.fixed_batch, phase="f0b")
        else:
            value = inspect_run(args.run_dir)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2
    print(json.dumps(value, ensure_ascii=False, indent=2))
    if value["issues"]:
        return 2
    return 1 if (args.batch or args.fixed_batch) and not value["passed"] else 0


if __name__ == "__main__":
    sys.exit(main())
