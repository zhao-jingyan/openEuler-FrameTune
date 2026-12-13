"""只比较冻结 T6/U2 上三个软件渲染线程是否加入同一个 RTG。"""

import argparse
import json
from pathlib import Path
from statistics import median
import sys

from analyze.main import analyze
from analyze.revisions import audit
from experiments.ui_bench import scene_config
from tools.run_phase_a_setup import ROOT, 停止显示, 启动显示, 摘要, 运行
from tools.run_ui_dependency_smoke import helper_values
from tools.run_ui_rtg_matrix import planned_submit_metrics, validate_hints


SCENE = "T6-helper-detached"
ARMS = ("control", "treatment")
NAMES = {f"llvmpipe-{i}" for i in range(4)}
JOIN = NAMES - {"llvmpipe-0"}
PAIRS = 10
# 宿主复核的是来宾记录，策略编号和标志位均取 Linux ABI。
RESET_ON_FORK = 0x40000000
LINUX_RT_POLICIES = (1, 2)  # SCHED_FIFO、SCHED_RR
METRICS = ("frame_deadline_miss_rate", "plan_to_submit_p50_ns", "plan_to_submit_p95_ns", "update_skipped_count",
           "frame_unsubmitted_count", "frame_on_time_count", "background_tasks_per_s")


def verify_membership(run, arm):
    messages = [json.loads(line) for line in (run / "lifecycle.jsonl").read_text().splitlines()]
    ready, done = (next(row for row in messages if row["module"] == "demo" and row["event"] == event)
                   for event in ("ready", "done"))
    details = ready["details"]
    before, after = details["mesa_members"], done["details"]["mesa_released"]
    targets = JOIN if arm == "treatment" else set()
    if (details["render_loop"] != "threaded" or details["graphics_backend"] != "opengl" or
            "llvmpipe" not in details["mesa_renderer"].lower() or set(before) != NAMES or set(after) != NAMES):
        raise ValueError("软件渲染器或 worker 集合不符合实验约定")
    used = {row["tid"] for row in ready["threads"]}
    group = details["rtg_group"]
    for name in sorted(NAMES):
        a, b = before[name], after[name]
        identity = (ready["pid"], a["tid"], a["starttime_ticks"])
        # sched_getscheduler 也返回 RESET_ON_FORK 标志；实际策略需去掉该位。
        policy = a["policy"] & ~RESET_ON_FORK
        priority_ok = (policy in LINUX_RT_POLICIES and a["priority"] > 0
                       if name in targets else a["priority"] == 0)
        if (a["tid"] <= 0 or a["tid"] in used or a["starttime_ticks"] <= 0 or
                any((row["pid"], row["tid"], row["starttime_ticks"]) != identity for row in (a, b)) or
                a["group"] != (group if name in targets else 0) or b["group"] != 0 or b["priority"] != 0 or
                not priority_ok):
            raise ValueError(f"{name} 的身份、入组、实际提权或退出证据不符：{a} → {b}")
        used.add(a["tid"])
    evidence = validate_hints(run, "u0" if arm == "vanilla" else "u2", extra_joined=len(targets))
    if arm == "vanilla" and group is not None:
        raise ValueError("vanilla 不应有 RTG 组")
    return dict(renderer=details["mesa_renderer"], before=before, after=after, **evidence)


def pairs_summary(runs, pairs):
    paired = []
    for i in range(1, pairs + 1):
        rows = {row["arm"]: row["metrics"] for row in runs if row["pair"] == i}
        a, b = (rows[arm] for arm in ARMS)
        paired.append(dict(pair=i, delta={key: b[key] - a[key] for key in METRICS
                                          if a[key] is not None and b[key] is not None}))
    return dict(pairs=paired, metrics={key: dict(control=median([r["metrics"][key] for r in runs
                                    if r["arm"] == "control" and r["metrics"][key] is not None]),
                                 treatment=median([r["metrics"][key] for r in runs
                                    if r["arm"] == "treatment" and r["metrics"][key] is not None]),
                                 paired_delta=median(deltas), lower=sum(d < 0 for d in deltas),
                                 higher=sum(d > 0 for d in deltas), ties=sum(d == 0 for d in deltas))
                            for key in METRICS if (deltas := [p["delta"][key] for p in paired if key in p["delta"]])})


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--demo-bin", type=Path, required=True)
    cli.add_argument("--source-bundle", type=Path, required=True)
    cli.add_argument("--smoke", action="store_true", help="仅验收一对，不算作性能实验")
    cli.add_argument("--block", type=int, choices=range(1, 5), help="跨内核复验的启动块编号")
    args = cli.parse_args()
    if args.smoke and args.block:
        cli.error("复验启动块和预检不能混用")
    output = args.output.resolve()
    output.mkdir(parents=True)
    pairs = 5 if args.block else 1 if args.smoke else PAIRS
    vanilla = args.block in (1, 4)
    setup = "S0-matched" if vanilla else "S3-frame-rtg"
    record = dict(scene=SCENE, setup=setup, variant="U2-LP3", status="running", smoke=args.smoke, block=args.block,
                  pairs=pairs, demo_sha256=摘要(args.demo_bin), source_bundle_sha256=摘要(args.source_bundle), runs=[])
    display, reference, renderer = None, {}, None

    def save():
        tmp = output / ".experiment.json.tmp"
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
        tmp.replace(output / "experiment.json")

    save()
    try:
        display = 启动显示(output)
        for tool, extra in (("verify_boot_setup", ["--manifest", str(ROOT / "configs/boot-setup-manifest.json"),
                                                  "--setup-id", setup]), ("probe_environment", [])):
            运行([sys.executable, "-m", f"tools.{tool}", *extra, "--output", str(output / f"{tool}.json")])
        for i in range(1, pairs + 1):
            for arm in (("vanilla",) if vanilla else ARMS if (i + (args.block == 3)) % 2 else ARMS[::-1]):
                label = f"{SCENE}-{arm}-{i:02}"
                config = scene_config(SCENE)
                config["run_id"] = label
                path = output / f"{label}.json"
                path.write_text(json.dumps(config, indent=2) + "\n")
                rtg_args = [] if vanilla else ["--demo-arg=--rtg-profile", "--demo-arg=u2"]
                run = Path(运行([sys.executable, "-m", "runner", "--config", str(path), "--output-root",
                               str(output / "runs"), "--demo-bin", str(args.demo_bin.resolve()),
                               *rtg_args, "--demo-arg=--mesa-worker-experiment",
                               f"--demo-arg={arm}"]).splitlines()[-1])
                evidence = verify_membership(run, arm)
                renderer = renderer or evidence["renderer"]
                if evidence["renderer"] != renderer:
                    raise ValueError("配对内渲染器发生变化")
                k1 = audit(run, record=True)
                summary = analyze(run)
                metrics = summary["metrics"]
                planned, requested, skipped = (metrics[f"update_{k}_count"] for k in ("planned", "requested", "skipped"))
                if not summary["eligibility"]["performance_comparison"] or not requested or planned != 30 or planned != requested + skipped:
                    raise ValueError(f"{label}：采样口径或性能资格无效")
                for slot, value in helper_values(run).items():
                    if reference.setdefault(slot, value) != value:
                        raise ValueError(f"{label}：固定辅助计算结果变更")
                metrics.update(planned_submit_metrics(run, json.loads((run / "config.json").read_text())))
                for key in METRICS:
                    if key not in metrics:
                        raise ValueError(f"缺少冻结指标：{key}")
                record["runs"].append(dict(pair=i, arm=arm, path=str(run.relative_to(output)), metrics=metrics,
                                           config_sha256=摘要(path), k1=k1, rtg=evidence))
                save()
                print(f"{label}: {metrics['frame_deadline_miss_count']}/{requested} miss；{skipped} 跳过", flush=True)
        if not vanilla:
            record["summary"] = pairs_summary(record["runs"], pairs)
        record["status"] = "completed"
    except Exception as error:
        record.update(status="failed", error=str(error))
        raise
    finally:
        停止显示(display)
        save()


if __name__ == "__main__":
    main()
