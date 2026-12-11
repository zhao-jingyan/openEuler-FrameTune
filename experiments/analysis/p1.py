"""按预设阈值汇总 K3 追踪开销与关口 A 的竞争归因。"""

import argparse
import csv
import json
from pathlib import Path
from statistics import median
import sys

from experiments.batches.run_p1 import build_plan
from tools.validate_run import _read_json, validate_run

from analyze.alignment import verify_parsed_alignment
from analyze.main import analyze_parsed
from analyze.phases import COLUMNS, phases_parsed
from analyze.revisions import audit_parsed


FLAGS = {
    "stage_p95_ns": (0.10, 250_000),
    "stage_p99_ns": (0.10, 250_000),
    "submit_interval_p99_ns": (0.10, 0),
    "stage_over_budget_ratio": (0, 0.005),
    "skip_ratio": (0, 0.005),
}


def compare_k3(profiles):
    comparison = []
    for profile in ("light", "heavy"):
        pairs = [(profiles[profile, rep, False], profiles[profile, rep, True]) for rep in range(1, 4)]
        for metric, (fraction, floor) in FLAGS.items():
            baselines = [a[metric] for a, _ in pairs]
            deltas = [b[metric] - a[metric] for a, b in pairs]
            ceiling = max(median(baselines) * fraction, floor)
            comparison.append(dict(profile=profile, metric=metric, off_values=baselines,
                                   on_values=[b[metric] for _, b in pairs], paired_deltas=deltas,
                                   median_delta=median(deltas), ceiling=ceiling, passed=median(deltas) <= ceiling))
    return comparison


def compare_k4(profiles):
    comparison = []
    for workers in (4, 8):
        pairs = [(profiles["heavy", rep, 0], profiles["heavy", rep, workers]) for rep in range(1, 4)]
        baseline = [a["stage_p99_ns"] for a, _ in pairs]
        delta = [b["stage_p99_ns"] - a["stage_p99_ns"] for a, b in pairs]
        wait_delta = [b["tail_runnable_ns"] - a["tail_runnable_ns"] for a, b in pairs]
        minimum = max(0.10 * median(baseline), 500_000)
        comparison.append(dict(workers=workers, paired_stage_p99_delta_ns=delta, paired_tail_wait_delta_ns=wait_delta,
                               minimum_stage_delta_ns=minimum, minimum_wait_delta_ns=0.25 * median(delta),
                               passed=all(d > 0 for d in delta) and median(delta) >= minimum
                               and all(d > 0 for d in wait_delta) and median(wait_delta) >= 0.25 * median(delta)))
    return comparison


def prepare(run, entry, phase):
    data = {}
    if errors := validate_run(run, parsed=data, include_summary=False):
        raise ValueError("；".join(errors[:10]))
    if entry["scheduler"]:
        verify_parsed_alignment(run, data, write=True)
    audit_parsed(run, data, record=True)
    analyze_parsed(run, data)
    if phase == "k4":
        output = run / "phases.csv"
        temp = output.with_suffix(".tmp")
        rows = phases_parsed(data)
        with temp.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(COLUMNS)
            writer.writerows(rows)
        temp.replace(output)


def groups(run, workers):
    environment = _read_json(run / "metadata.json")["environment"]
    observed = {"app": {k: environment[k] for k in ("effective_cpus", "cgroup", "autogroup")}, "background": {}}
    if not workers:
        return observed
    for line in (run / "lifecycle.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["module"] != "background" or row["event"] not in ("ready", "done"):
            continue
        entries = row["details"]["workers"]
        if len(entries) != workers:
            raise ValueError(f"{run.name} 的后台组调度信息不全")
        observed["background"][row["event"]] = [
            {k: worker[k] for k in ("worker_id", "pid", "cpus", "cgroup", "autogroup")} for worker in entries]
    before, after = (observed["background"].get(key) for key in ("ready", "done"))
    if before is None or after is None or before != after:
        raise ValueError(f"{run.name} 缺后台组调度证据，或 worker 的组信息发生变化")
    if any(worker["cpus"] != environment["effective_cpus"] or not worker["cgroup"] for worker in before):
        raise ValueError(f"{run.name} 的后台 CPU 或 cgroup 未正确记录")
    return observed


def measurements(run, entry, phase):
    status = _read_json(run / "status.json")
    summary = _read_json(run / "summary.json")
    if (any(p["run_id"] != run.name for p in (status, summary)) or status["state"] != "completed"
            or status["issues"] or any(value != 0 for value in status["lost_events"].values())
            or summary["analysis_state"] != "completed" or not summary["eligibility"]["request_latency"]):
        raise ValueError(f"{run.name} 缺少完整且已核对修订的统计")
    if entry["scheduler"] and (not summary["eligibility"]["scheduler_attribution"]
                               or not all(row["precise"] for row in summary["thread_metrics"])):
        raise ValueError(f"{run.name} 缺少完整的线程归因")
    metrics = summary["metrics"]
    if not metrics["stage_count"] or not metrics["update_planned_count"]:
        raise ValueError(f"{run.name} 缺少阶段或槽位分母")
    metrics["skip_ratio"] = metrics["update_skipped_count"] / metrics["update_planned_count"]
    used_metrics = set(FLAGS) - {"skip_ratio"}
    if any(type(metrics[key]) not in (int, float) for key in used_metrics):
        raise ValueError(f"{run.name} 缺少开销对照指标")
    if phase == "k4":
        with (run / "phases.csv").open(newline="", encoding="utf-8") as stream:
            phases = sorted(csv.DictReader(stream), key=lambda row: (-int(row["wall_ns"]), int(row["stage_id"])))
        if len(phases) != metrics["stage_count"]:
            raise ValueError(f"{run.name} 阶段归因数量与应用记录不同")
        tail = phases[:(len(phases) + 99) // 100]
        if any(int(row["unknown_ns"]) for row in tail):
            raise ValueError(f"{run.name} 尾部阶段覆盖不完整")
        metrics.update({f"tail_{key}": median(int(row[key]) for row in tail)
                        for key in ("running_ns", "runnable_ns", "blocked_ns")})
        if entry["workers"] and not metrics["background_tasks"]:
            raise ValueError(f"{run.name} 缺完整后台吞吐")
    return metrics


def report(batch, *, run_analysis=False):
    saved = _read_json(batch / "plan.json")
    phase = saved["phase"]
    if phase not in ("k3", "k4"):
        raise ValueError(f"未知批次 {phase}")
    expected, configurations = build_plan(phase)
    if expected != saved:
        raise ValueError("批次与预设顺序不符")
    rows = [json.loads(line) for line in (batch / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    completed = [row for row in rows if row["state"] == "completed"]
    if len(completed) != len(saved["order"]):
        raise ValueError(f"{phase} 完成 {len(completed)}/{len(saved['order'])} 轮")
    profiles, by_run, group_facts = {}, {}, {}
    for row, entry in zip(completed, expected["order"]):
        if any(row[key] != value for key, value in entry.items()) or Path(row["run_id"]).name != row["run_id"]:
            raise ValueError("运行索引与预设顺序不符")
        run = batch / "runs" / row["run_id"]
        actual = _read_json(run / "config.json")
        actual["run_id"] = entry["config_id"]
        actual["measurement"]["start_at_ns"] = None
        if actual != configurations[entry["config"]]:
            raise ValueError(f"{row['run_id']} 的实测配置和预设不同")
        if run_analysis:
            print(f"核对 {row['run_id']}", file=sys.stderr, flush=True)
            prepare(run, entry, phase)
        metrics = measurements(run, entry, phase)
        profiles[entry["profile"], entry["block"], entry["scheduler"] if phase == "k3" else entry["workers"]] = metrics
        by_run[row["run_id"]] = metrics
        if phase == "k4":
            group_facts[row["run_id"]] = groups(run, entry["workers"])
    comparison = (compare_k3 if phase == "k3" else compare_k4)(profiles)
    passed = (all if phase == "k3" else any)(row["passed"] for row in comparison)
    return dict(phase=phase, passed=passed, comparison=comparison, runs=by_run, scheduling=group_facts)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=Path, required=True)
    parser.add_argument("--prepare", action="store_true", help="核对时钟和修订，并更新各轮统计")
    args = parser.parse_args(argv)
    try:
        value = report(args.batch, run_analysis=args.prepare)
    except (OSError, KeyError, TypeError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2
    print(json.dumps(value, ensure_ascii=False, indent=2))
    return 0 if value["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
