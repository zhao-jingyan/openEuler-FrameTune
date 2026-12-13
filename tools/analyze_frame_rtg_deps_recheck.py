"""在宿主机审核独立启动 trial，复算三套实验组的结果。"""

import argparse
from collections import defaultdict
import json
import re
from pathlib import Path
from statistics import median

from analyze.main import analyze
from analyze.revisions import audit
from experiments.ui_bench import scene_config
from tools.lib.runtime import 摘要
from tools.lib.ui_run import helper_values, planned_submit_metrics
from tools.run_frame_rtg_deps_experiment import ALL_ARMS, ARMS, SCENE, verify_membership
from tools.validate_run import validate_run


METRICS = ("frame_deadline_miss_rate", "plan_to_submit_p50_ns", "plan_to_submit_p95_ns", "update_skipped_count",
           "frame_unsubmitted_count", "frame_on_time_count", "background_tasks_per_s")
SETUP_BY_ARM = {
    "vanilla": "vanilla-kernel",
    "frame-rtg": "frame-rtg-kernel",
    "frame-rtg-deps": "frame-rtg-kernel",
}
ORDER_CYCLE = (
    ("vanilla", "frame-rtg", "frame-rtg-deps"),
    ("vanilla", "frame-rtg-deps", "frame-rtg"),
    ("frame-rtg", "vanilla", "frame-rtg-deps"),
    ("frame-rtg", "frame-rtg-deps", "vanilla"),
    ("frame-rtg-deps", "vanilla", "frame-rtg"),
    ("frame-rtg-deps", "frame-rtg", "vanilla"),
)
TRIAL = re.compile(r"^trial-(\d{2})-(vanilla|frame-rtg|frame-rtg-deps)$")


def expected_order(repetition):
    return ORDER_CYCLE[(repetition - 1) % len(ORDER_CYCLE)]


def pairs_summary(runs, pairs):
    paired = []
    for pair in range(1, pairs + 1):
        rows = {row["arm"]: row["metrics"] for row in runs if row["pair"] == pair}
        a, b = (rows[arm] for arm in ARMS)
        paired.append(dict(pair=pair, delta={key: b[key] - a[key] for key in METRICS
                                            if a[key] is not None and b[key] is not None}))
    return dict(pairs=paired, metrics={key: dict(frame_rtg=median([r["metrics"][key] for r in runs
                                    if r["arm"] == "frame-rtg" and r["metrics"][key] is not None]),
                                 frame_rtg_deps=median([r["metrics"][key] for r in runs
                                    if r["arm"] == "frame-rtg-deps" and r["metrics"][key] is not None]),
                                 paired_delta=median(deltas), lower=sum(d < 0 for d in deltas),
                                 higher=sum(d > 0 for d in deltas), ties=sum(d == 0 for d in deltas))
                            for key in METRICS if (deltas := [p["delta"][key] for p in paired if key in p["delta"]])})


def summarize(batch):
    demo, overlay = (摘要(batch / name) for name in ("frametune-demo", "overlay.tar.gz"))
    trials = {}
    repetitions = set()
    for path in batch.iterdir():
        match = TRIAL.fullmatch(path.name) if path.is_dir() else None
        if match:
            repetition, arm = int(match.group(1)), match.group(2)
            trials[repetition, arm] = path
            repetitions.add(repetition)
    if not repetitions or repetitions != set(range(1, max(repetitions) + 1)):
        raise ValueError("trial 编号不连续")
    if max(repetitions) > 10:
        raise ValueError("trial 编号超过冻结上限")
    for repetition in sorted(repetitions):
        for arm in expected_order(repetition):
            if (repetition, arm) not in trials:
                raise ValueError(f"缺少 trial {repetition:02}/{arm}")

    arms = defaultdict(list)
    paired, boots, runs, helper, renderers = [], [], set(), {}, set()
    for repetition in sorted(repetitions):
        for arm in expected_order(repetition):
            root = trials[repetition, arm]
            report, boot = (json.loads((root / name).read_text()) for name in
                            ("experiment.json", "verify_boot_setup.json"))
            setup = SETUP_BY_ARM[arm]
            boot_id = boot["actual"]["boot_id"]
            if (report["status"], report["scene"], report["setup"], report["arm"],
                    report["repetition"], report["variant"]) != (
                    "completed", SCENE, setup, arm, repetition, "independent-boot"):
                raise ValueError(f"trial {repetition:02}/{arm} 身份不符")
            if (report["demo_sha256"], report["source_bundle_sha256"]) != (demo, overlay):
                raise ValueError(f"trial {repetition:02}/{arm} 输入摘要不符")
            if not boot["passed"] or boot["setup_id"] != setup:
                raise ValueError(f"trial {repetition:02}/{arm} 启动验收失败")
            if boot_id in boots:
                raise ValueError(f"trial {repetition:02}/{arm} 复用了 boot ID")
            boots.append(boot_id)
            if len(report["runs"]) != 1:
                raise ValueError(f"trial {repetition:02}/{arm} 必须只有一个 run")
            row = report["runs"][0]
            if (row["repetition"], row["arm"]) != (repetition, arm):
                raise ValueError(f"trial {repetition:02}/{arm} run 标识不符")

            label = f"{SCENE}-{arm}-{repetition:02}"
            expected = scene_config(SCENE)
            expected["run_id"] = label
            config_path = root / f"{label}.json"
            if 摘要(config_path) != row["config_sha256"] or json.loads(config_path.read_text()) != expected:
                raise ValueError(f"{label} 预设场景不一致")
            path = (root / row["path"]).resolve()
            if not path.is_relative_to(root / "runs") or path in runs:
                raise ValueError(f"{label} 运行路径无效或重复")
            runs.add(path)
            parsed = {}
            if errors := validate_run(path, parsed=parsed):
                raise ValueError(f"{label} 原始运行不合格：{errors[0]}")
            data = parsed["documents"]
            env = data["metadata"]["environment"]
            if (env["boot_id"] != boot_id or env["kernel_release"] != boot["actual"]["kernel_release"] or
                    env["effective_cpus"] != [0, 1, 2, 3]):
                raise ValueError(f"{label} 实际运行环境不符")
            runtime = data["config"]
            expected["run_id"] = runtime["run_id"]
            expected["measurement"]["start_at_ns"] = runtime["measurement"]["start_at_ns"]
            if runtime != expected or not runtime["run_id"].startswith(label + "-"):
                raise ValueError(f"{label} 实际运行配置不符")
            rtg = verify_membership(path, arm)
            if row["rtg"] != rtg:
                raise ValueError(f"{label} 分组证据不一致")
            renderers.add((rtg["renderer"], env["qt_version"], env["graphics_backend"], env["render_loop"]))
            for slot, value in helper_values(path).items():
                if helper.setdefault(slot, value) != value:
                    raise ValueError(f"{label} 固定辅助计算结果变更")
            k1 = audit(path, record=True)
            summary = analyze(path)
            if not summary["eligibility"]["performance_comparison"]:
                raise ValueError(f"{label} 未通过性能比较资格")
            metrics = dict(summary["metrics"])
            metrics.update(planned_submit_metrics(path, runtime))
            planned, requested, skipped = (metrics[f"update_{key}_count"] for key in
                                           ("planned", "requested", "skipped"))
            if planned != 30 or planned != requested + skipped:
                raise ValueError(f"{label} 计划槽数不符")
            arms[arm].append(dict(repetition=repetition, metrics=metrics, k1=k1))
            if arm in ARMS:
                paired.append(dict(pair=repetition, arm=arm, metrics=metrics))

    if len(renderers) != 1:
        raise ValueError("三组图形路径不一致")
    for arm in ALL_ARMS:
        if len(arms[arm]) != len(repetitions):
            raise ValueError(f"{arm} trial 数量不完整")

    result = {}
    for arm in ALL_ARMS:
        rows = arms[arm]
        measures = [row["metrics"] for row in rows]
        counts = dict(planned=sum(m["update_planned_count"] for m in measures),
                      requested=sum(m["update_requested_count"] for m in measures),
                      skipped=sum(m["update_skipped_count"] for m in measures),
                      missed=sum(m["frame_deadline_miss_count"] for m in measures),
                      unsubmitted=sum(m["frame_unsubmitted_count"] for m in measures))
        scheduled = [(m["frame_deadline_miss_count"] + m["update_skipped_count"]) /
                     m["update_planned_count"] for m in measures]
        result[arm] = dict(
            counts=counts,
            medians={key: median(m[key] for m in measures if m[key] is not None) for key in METRICS},
            planned_not_on_time_median=median(scheduled),
            repetition_miss_rate={str(row["repetition"]): row["metrics"]["frame_deadline_miss_rate"]
                                  for row in rows},
            runs=rows,
        )
    comparison = pairs_summary(paired, len(repetitions))
    comparison["pairing"] = "matched_repetition_separate_boot"
    return dict(
        design="independent-boot",
        repetitions=len(repetitions),
        demo_sha256=demo,
        overlay_sha256=overlay,
        boots=boots,
        renderer=next(iter(renderers)),
        arms=result,
        frame_rtg_vs_deps=comparison,
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("batch", type=Path)
    args = cli.parse_args()
    print(json.dumps(summarize(args.batch.resolve()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
