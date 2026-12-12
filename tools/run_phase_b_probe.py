#!/usr/bin/env python3
"""在冻结 F2 上做独立瓶颈探针；不写入正式 Phase A 矩阵。"""

import argparse
import itertools
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

from run_phase_a_setup import CONFIG, DEMO, MANIFEST, ROOT, 停止显示, 启动显示, 摘要

sys.path.insert(0, str(ROOT))
from analyze.alignment import verify_alignment
from experiments.mechanism.compare import analyze_run, write_config

CASES = ("default", "controlled", "background-weight1", "no-vsync")
WORKER_CODE = """
import os, sys
from pathlib import Path
expected = int(os.environ["FRAMETUNE_BG_WEIGHT_NICE"])
value = os.nice(expected)
if value != expected:
    raise SystemExit(f"background nice={value}, expected {expected}")
knob = Path("/proc/sys/kernel/sched_autogroup_enabled")
if knob.is_file() and knob.read_text().strip() == "1":
    # runner 为后台启动独立 session；只降低这一个 autogroup 的 CPU 权重。
    if os.getsid(0) != os.getpid():
        raise SystemExit("未创建独立后台 session")
    group = Path("/proc/self/autogroup")
    if expected:
        group.write_text(f"{expected}\\n")
    reported = group.read_text().strip()
    if not reported.endswith(f" nice {expected}"):
        raise SystemExit(f"autogroup readback: {reported}")
else:
    reported = "disabled"
print(f"background nice={value}; autogroup={reported}", file=sys.stderr)
os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
"""
BACKGROUNDS = {"no-background": ("B0-none", 0), "continuous-4": ("B3-continuous-4", 4),
               "burst-sync": ("B4-burst-sync-2", 2)}
BENCH_SHA = "bd75286efc2cd968aede04c108c7b3735cadba0d2187cf7e5b48f25bf17ce824"
DEMO_SHA = "2e0d478a8c7952115734c876f40fb6a215af830c50c5ec447218367f9b0e0a6b"


def order(cases, repetitions):
    """用全部排列作确定性区组：两臂交替；三臂每六轮位置平衡。"""
    cycle = tuple(itertools.permutations(cases))
    for rep in range(1, repetitions + 1):
        for case in cycle[(rep - 1) % len(cycle)]:
            yield rep, case


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup-id", choices=("S2-rtg-core", "S3-frame-rtg"), required=True)
    parser.add_argument("--scene", choices=BACKGROUNDS, required=True)
    parser.add_argument("--cases", choices=CASES, nargs="+", required=True)
    parser.add_argument("--repetitions", type=int, required=True)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--swap-probe", type=Path, help="仅诊断轮加载的 Linux swap API 观察器")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if sys.platform != "linux" or args.repetitions < 1 or len(set(args.cases)) != len(args.cases):
        parser.error("需要 Linux、正数轮次和不重复的条件")
    if "controlled" in args.cases and args.setup_id != "S3-frame-rtg":
        parser.error("只有 S3 可启用 Frame RTG 控制")
    if "background-weight1" in args.cases and args.scene == "no-background":
        parser.error("无后台的对照不存在后台 nice 干预")
    if 摘要(CONFIG) != BENCH_SHA or 摘要(DEMO) != DEMO_SHA:
        parser.error("bench 或 demo 与 Phase A v2 指纹不符")
    if args.swap_probe:
        args.swap_probe = args.swap_probe.resolve(strict=True)
    args.output = args.output.resolve()
    args.output.mkdir(parents=True)
    subprocess.run([sys.executable, str(ROOT / "tools/verify_boot_setup.py"), "--manifest", str(MANIFEST),
                    "--setup-id", args.setup_id, "--output", str(args.output / "boot-verification.json")],
                   cwd=ROOT, check=True)
    subprocess.run([sys.executable, str(ROOT / "tools/probe_environment.py"), "--output",
                    str(args.output / "environment.json")], cwd=ROOT, check=True)
    args.background_id, args.workers = BACKGROUNDS[args.scene]
    args.phase_id, args.foreground_id = "phase-c", "F2-steady-heavy"
    args.warmup_ms, args.duration_ms, args.task_iterations = 500, 3000, 1000
    args.background_mode = "periodic" if args.scene == "burst-sync" else "continuous"
    args.burst_work_ms, args.burst_idle_ms, args.phase_stride_ms = 20, 80, 0
    base = json.loads(CONFIG.read_text())
    steps = list(order(args.cases, args.repetitions))
    record = dict(setup=args.setup_id, scene=args.scene, trace=args.trace, cases=args.cases, order=steps,
                  bench_sha256=BENCH_SHA, demo_sha256=DEMO_SHA, probe_sha256=摘要(Path(__file__)), rows=[],
                  swap_probe_sha256=摘要(args.swap_probe) if args.swap_probe else None,
                  status="running")
    report = args.output / "probe.json"

    def save():
        report.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")

    save()
    display = None
    try:
        display = 启动显示(args.output)
        # 同一路径启动两组后台；仅探针将后台 nice（含其独立 autogroup）提高一级。
        worker = args.output / "background-wrapper"
        worker.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -c "
                          f"{shlex.quote(WORKER_CODE)} "
                          f"{shlex.quote(str(ROOT / 'bin/frametune-background'))} \"$@\"\n")
        worker.chmod(0o700)
        demo = DEMO
        if args.swap_probe:
            demo = args.output / "demo-swap-wrapper"
            demo.write_text("#!/bin/sh\n"
                            "run_dir=\n"
                            "for arg do\n"
                            "  if [ \"$previous\" = --run-dir ]; then run_dir=$arg; fi\n"
                            "  previous=$arg\n"
                            "done\n"
                            "[ -n \"$run_dir\" ] || exit 2\n"
                            f"export LD_PRELOAD={shlex.quote(str(args.swap_probe))}\n"
                            "export FRAMETUNE_SWAP_TRACE=\"$run_dir/swap-api.csv\"\n"
                            f"exec {shlex.quote(str(DEMO))} \"$@\"\n")
            demo.chmod(0o700)
        for rep, case in steps:
            run_id = f"probe-{case}-r{rep}"
            config_path = args.output / f"{run_id}.json"
            config = write_config(base, config_path, run_id, args, "controlled" if case == "controlled" else "default")
            config["capture"] = {"scheduler": args.trace}
            config_path.write_text(json.dumps(config, indent=2) + "\n")
            command = [sys.executable, "-m", "runner", "--config", str(config_path), "--output-root",
                       str(args.output / "runs"), "--demo-bin", str(demo), "--background-bin", str(worker)]
            if case == "controlled":
                command.append("--demo-arg=--rtg")
            if args.trace:
                command.append("--collector-sudo")
            env = dict(os.environ, DISPLAY=":99", QT_QPA_PLATFORM="xcb",
                       FRAMETUNE_BG_WEIGHT_NICE="1" if case == "background-weight1" else "0")
            env.pop("QSG_NO_VSYNC", None)
            if "no-vsync" in args.cases:
                # 同一对照组均打印 Qt 启动信息，以核对 swap 请求和图形后端。
                env["QSG_INFO"] = "1"
            if case == "no-vsync":
                env["QSG_NO_VSYNC"] = "1"
            run = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=110)
            (args.output / f"{run_id}.log").write_text(run.stdout + run.stderr)
            if run.returncode:
                raise RuntimeError(f"{run_id} 失败：{run.stdout}{run.stderr}")
            run_dir = Path(run.stdout.strip().splitlines()[-1])
            if args.trace:
                verify_alignment(run_dir, write=True)
            summary = analyze_run(run_dir)
            background_weight_evidence = None
            if args.workers:
                nice = 1 if case == "background-weight1" else 0
                background_log = (run_dir / "logs/background.log").read_text().splitlines()
                if not background_log or not background_log[0].startswith(f"background nice={nice};"):
                    raise RuntimeError(f"{run_id} 缺少后台优先级回执")
                background_weight_evidence = background_log[0]
            if case == "controlled":
                lifecycle = [json.loads(line) for line in (run_dir / "lifecycle.jsonl").read_text().splitlines()]
                final, = [row["details"] for row in lifecycle if row["module"] == "demo" and row["event"] == "done"]
                if (final.get("rtg_error") or final.get("rtg_joined_threads") != 2
                        or not final.get("rtg_begun_frames") or final["rtg_begun_frames"] != final.get("rtg_ended_frames")):
                    raise RuntimeError(f"{run_id} 的 RTG 执行不完整：{final}")
            if not summary["eligibility"]["performance_comparison"]:
                raise RuntimeError(f"{run_id} 未通过完整性检查：{summary['eligibility']}")
            demo_log = (run_dir / "logs/demo.log").read_text()
            swap_interval_zero_requested = "Swap interval is 0, attempting to disable vsync" in demo_log
            if "no-vsync" in args.cases and swap_interval_zero_requested != (case == "no-vsync"):
                print(f"{run_id} 的 Qt 日志未证实预期的 swap interval 请求", file=sys.stderr)
            record["rows"].append(dict(rep=rep, case=case, path=str(run_dir.relative_to(args.output)),
                                       background_weight_evidence=background_weight_evidence,
                                       swap_interval_zero_requested=swap_interval_zero_requested,
                                       metrics=summary["metrics"]))
            save()
            print(f"{run_id}: {summary['metrics']['frame_on_time_ratio']:.1%}", flush=True)
        record["status"] = "completed"
    except Exception as exc:
        record.update(status="failed", error=str(exc))
        raise
    finally:
        停止显示(display)
        save()


if __name__ == "__main__":
    main()
