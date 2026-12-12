"""在固定竞争负载下成对比较默认调度与迁移机制控制。"""

import argparse
import json
import os
from pathlib import Path
import signal
import shutil
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from analyze.main import analyze_parsed
from analyze.revisions import audit_parsed
from experiments.protocol import (BACKGROUNDS, FOREGROUNDS, PHASES, SETUPS,
                                  policy_for_condition, scene_id)
from tools.validate_run import validate_run


def percentile(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[(pct * len(ordered) + 99) // 100 - 1]


def analyze_run(run_dir):
    parsed = {}
    errors = validate_run(run_dir, parsed=parsed, include_summary=False)
    if errors:
        raise RuntimeError("运行目录校验失败：" + "；".join(errors[:10]))
    audit_parsed(run_dir, parsed, record=True)
    return analyze_parsed(run_dir, parsed)


def write_config(base, path, run_id, args, condition):
    value = dict(base)
    value["run_id"] = run_id
    value["measurement"] = {
        "start_at_ns": None,
        "warmup_ns": args.warmup_ms * 1_000_000,
        "duration_ns": args.duration_ms * 1_000_000,
    }
    value["competition"] = {
        "workers": args.workers,
        "task_iterations": args.task_iterations,
        "mode": args.background_mode,
        "burst_work_ns": args.burst_work_ms * 1_000_000,
        "burst_idle_ns": args.burst_idle_ms * 1_000_000,
        "phase_stride_ns": args.phase_stride_ms * 1_000_000,
    }
    value["capture"]["scheduler"] = False
    value["frozen"] = {"workload": True, "targets": True, "protocol": True}
    value["experiment"] = {
        "protocol_version": "frame-tune-v2",
        "phase_id": args.phase_id,
        "setup_id": args.setup_id,
        "policy_id": policy_for_condition(condition),
        "foreground_id": args.foreground_id,
        "background_id": args.background_id,
        "scene_id": scene_id(args.foreground_id, args.background_id),
    }
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return value


def run_one(args, base, output, display, condition, repetition):
    run_id = f"mechanism-{condition}-r{repetition}"
    config_path = output / f"{run_id}.json"
    write_config(base, config_path, run_id, args, condition)
    command = [
        sys.executable, "-m", "runner",
        "--config", str(config_path),
        "--output-root", str(output / "runs"),
        "--demo-bin", str(args.demo_bin),
    ]
    if condition == "controlled":
        command.append("--demo-arg=--rtg")
    environment = dict(os.environ, DISPLAY=display, QT_QPA_PLATFORM="xcb")
    result = subprocess.run(
        command, cwd=ROOT, env=environment, timeout=90,
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    run_dir = Path(result.stdout.strip().splitlines()[-1])
    summary = analyze_run(run_dir)
    metrics = summary["metrics"]
    return {
        "condition": condition,
        "repetition": repetition,
        "run_dir": str(run_dir),
        "metrics": {
            key: metrics.get(key)
            for key in (
                "stage_p95_ns", "stage_p99_ns",
                "request_to_submit_p95_ns", "request_to_submit_p99_ns",
                "submit_interval_p95_ns", "submit_interval_p99_ns",
                "update_late_count", "update_skipped_count",
                "background_tasks_per_s",
                "frame_requested_count", "frame_submitted_count",
                "frame_on_time_count", "frame_on_time_ratio", "frame_deadline_miss_count",
                "frame_deadline_miss_rate", "frame_unsubmitted_rate", "frame_late_2plus_rate",
                "frame_late_1_period_count", "frame_late_2_period_count",
                "frame_late_3plus_period_count", "frame_unsubmitted_count",
                "frame_lateness_p95_ns", "frame_lateness_p99_ns",
                "frame_max_consecutive_miss",
            )
        },
        "eligibility": summary["eligibility"],
    }


def aggregate(records, key):
    values = {
        condition: [row["metrics"][key] for row in records
                    if row["condition"] == condition and row["metrics"][key] is not None]
        for condition in ("default", "controlled")
    }
    paired = []
    by_rep = {
        condition: {row["repetition"]: row["metrics"][key] for row in records
                    if row["condition"] == condition and row["metrics"][key] is not None}
        for condition in ("default", "controlled")
    }
    for repetition in sorted(set(by_rep["default"]) & set(by_rep["controlled"])):
        paired.append(by_rep["controlled"][repetition] - by_rep["default"][repetition])
    return {
        "default_median": statistics.median(values["default"]) if values["default"] else None,
        "controlled_median": statistics.median(values["controlled"]) if values["controlled"] else None,
        "paired_deltas": paired,
        "median_paired_delta": statistics.median(paired) if paired else None,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--demo-bin", type=Path, required=True)
    parser.add_argument("--display", default=":99")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--task-iterations", type=int, default=1000)
    parser.add_argument("--background-mode", choices=("continuous", "periodic"),
                        default="continuous", help="后台持续 CPU 负载或周期 burst")
    parser.add_argument("--burst-work-ms", type=int, default=20)
    parser.add_argument("--burst-idle-ms", type=int, default=80)
    parser.add_argument("--phase-stride-ms", type=int, default=0,
                        help="相邻 worker 的 burst 起始错峰，0 表示同步")
    parser.add_argument("--warmup-ms", type=int, default=500)
    parser.add_argument("--duration-ms", type=int, default=3000)
    parser.add_argument("--setup-id", choices=tuple(SETUPS), default="S4-frame-rtg-limit")
    parser.add_argument("--phase-id", choices=tuple(PHASES), default="phase-a")
    parser.add_argument("--foreground-id", choices=tuple(FOREGROUNDS),
                        default="F2-steady-heavy")
    parser.add_argument("--background-id", choices=tuple(BACKGROUNDS), default="B0-none")
    parser.add_argument("--conditions", nargs="+", choices=("default", "controlled"),
                        default=("default", "controlled"),
                        help="只运行指定条件；默认两种条件都运行")
    args = parser.parse_args(argv)
    if sys.platform != "linux":
        print("实验 runner 只支持 Linux；当前平台无法运行 RTG/Qt 测试", file=sys.stderr)
        return 3
    if not args.demo_bin.is_file():
        print(f"找不到 demo 可执行文件：{args.demo_bin}", file=sys.stderr)
        return 3
    display_path = Path("/tmp/.X11-unix") / f"X{args.display.lstrip(':')}"
    if not display_path.exists() and shutil.which("Xvfb") is None:
        print("找不到 Xvfb，且目标 DISPLAY 不存在；请在 Linux 图形测试环境运行", file=sys.stderr)
        return 3
    if args.foreground_id not in ("F1-steady-light", "F2-steady-heavy"):
        print(f"前台场景 {args.foreground_id} 尚未接入 demo，当前只支持 F1/F2", file=sys.stderr)
        return 2
    if "controlled" in args.conditions and not SETUPS[args.setup_id]["frame_rtg"]:
        print(f"setup {args.setup_id} 不支持 Frame RTG controlled 条件", file=sys.stderr)
        return 2
    if (args.repetitions < 1 or args.workers < 0 or args.duration_ms < 1 or
            args.burst_work_ms < 1 or args.burst_idle_ms < 0 or args.phase_stride_ms < 0):
        print("重复次数、worker、采样时长和 burst 参数无效", file=sys.stderr)
        return 2
    if args.output.exists():
        print(f"输出目录已存在：{args.output}", file=sys.stderr)
        return 2
    args.output.mkdir(parents=True)
    base = json.loads(args.config.read_text(encoding="utf-8"))
    expected_profile = FOREGROUNDS[args.foreground_id]["profile"]
    if base["workload"]["profile"] != expected_profile:
        print(
            f"前台场景 {args.foreground_id} 需要 {expected_profile} workload，"
            f"当前配置是 {base['workload']['profile']}",
            file=sys.stderr,
        )
        return 2

    xvfb = None
    if not display_path.exists():
        xvfb = subprocess.Popen(
            ["Xvfb", args.display, "-screen", "0", "1024x768x24", "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        deadline = time.monotonic() + 5
        while not display_path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        if not display_path.exists():
            print("无法启动 Xvfb", file=sys.stderr)
            return 3

    records = []
    try:
        for repetition in range(1, args.repetitions + 1):
            order = args.conditions
            if len(order) == 2 and repetition % 2 == 0:
                order = tuple(reversed(order))
            for condition in order:
                print(f"运行 {condition}，第 {repetition} 轮", file=sys.stderr, flush=True)
                records.append(run_one(args, base, args.output, args.display,
                                       condition, repetition))
    finally:
        if xvfb is not None:
            try:
                os.killpg(xvfb.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                xvfb.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    comparisons = {
        key: aggregate(records, key)
        for key in (
            "stage_p95_ns", "stage_p99_ns",
            "request_to_submit_p95_ns", "request_to_submit_p99_ns",
            "submit_interval_p95_ns", "submit_interval_p99_ns",
            "update_late_count", "update_skipped_count",
            "background_tasks_per_s",
            "frame_requested_count", "frame_submitted_count",
            "frame_on_time_count", "frame_on_time_ratio", "frame_deadline_miss_count",
            "frame_late_1_period_count", "frame_late_2_period_count",
            "frame_late_3plus_period_count", "frame_unsubmitted_count",
            "frame_lateness_p95_ns", "frame_lateness_p99_ns",
            "frame_max_consecutive_miss",
        )
    }
    report = {
        "comparison": comparisons,
        "records": records,
    }
    output = args.output / "comparison.json"
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
