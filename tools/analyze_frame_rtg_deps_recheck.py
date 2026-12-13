"""在宿主机审核四个启动块，复算三套实验组的结果。"""

import argparse
from collections import defaultdict
import json
from pathlib import Path
from statistics import median

from analyze.main import analyze
from analyze.revisions import audit
from experiments.ui_bench import scene_config
from tools.lib.runtime import 摘要
from tools.lib.ui_run import helper_values, planned_submit_metrics
from tools.run_frame_rtg_deps_experiment import ARMS, SCENE, verify_membership
from tools.validate_run import validate_run


METRICS = ("frame_deadline_miss_rate", "plan_to_submit_p50_ns", "plan_to_submit_p95_ns", "update_skipped_count",
           "frame_unsubmitted_count", "frame_on_time_count", "background_tasks_per_s")
SETUPS = ("vanilla-kernel", "frame-rtg-kernel", "frame-rtg-kernel", "vanilla-kernel")
# 只用于读取已归档原始批次；新批次使用上面的语义名称。
ARCHIVED_SETUPS = ("S0-matched", "S3-frame-rtg", "S3-frame-rtg", "S0-matched")
ARCHIVED_ARM_NAMES = ("control", "treatment")
ARCHIVED_ARMS = dict(zip(ARCHIVED_ARM_NAMES, ARMS))


def expected_order(block, arms=ARMS):
    order = []
    for pair in range(1, 6):
        current = ("vanilla",) if block in (1, 4) else arms if (pair + (block == 3)) % 2 else arms[::-1]
        order.extend((pair, arm) for arm in current)
    return order


def pairs_summary(runs, pairs):
    paired = []
    for i in range(1, pairs + 1):
        rows = {row["arm"]: row["metrics"] for row in runs if row["pair"] == i}
        a, b = (rows[arm] for arm in ARMS)
        paired.append(dict(pair=i, delta={key: b[key] - a[key] for key in METRICS
                                          if a[key] is not None and b[key] is not None}))
    return dict(pairs=paired, metrics={key: dict(frame_rtg=median([r["metrics"][key] for r in runs
                                    if r["arm"] == "frame-rtg" and r["metrics"][key] is not None]),
                                 frame_rtg_deps=median([r["metrics"][key] for r in runs
                                    if r["arm"] == "frame-rtg-deps" and r["metrics"][key] is not None]),
                                 paired_delta=median(deltas), lower=sum(d < 0 for d in deltas),
                                 higher=sum(d > 0 for d in deltas), ties=sum(d == 0 for d in deltas))
                            for key in METRICS if (deltas := [p["delta"][key] for p in paired if key in p["delta"]])})


def summarize(batch):
    arms = defaultdict(list)
    paired, boots, runs, helper, renderers = [], [], set(), {}, set()
    demo, overlay = (摘要(batch / name) for name in ("frametune-demo", "overlay.tar.gz"))
    for block, setup in enumerate(SETUPS, 1):
        archived_setup = ARCHIVED_SETUPS[block - 1]
        root = batch / f"block-{block}"
        report, boot = (json.loads((root / name).read_text()) for name in ("experiment.json", "verify_boot_setup.json"))
        boot_id = boot["actual"]["boot_id"]
        if (report["status"], report["scene"], report["block"], report["smoke"],
                report["pairs"], report["demo_sha256"], report["source_bundle_sha256"]) != (
                    "completed", SCENE, block, False, 5, demo, overlay) or report["setup"] not in (setup, archived_setup):
            raise ValueError(f"启动块 {block} 身份不符")
        if not boot["passed"] or boot["setup_id"] not in (setup, archived_setup) or not boot_id or boot_id in boots:
            raise ValueError(f"启动块 {block} 未通过独立启动验收")
        boots.append(boot_id)
        actual_order = [(row["pair"], row["arm"]) for row in report["runs"]]
        if actual_order not in (expected_order(block), expected_order(block, ARCHIVED_ARM_NAMES)):
            raise ValueError(f"启动块 {block} 缺轮次或顺序不符")
        for row in report["runs"]:
            raw_arm, arm, i = row["arm"], ARCHIVED_ARMS.get(row["arm"], row["arm"]), row["pair"]
            label = f"{SCENE}-{raw_arm}-{i:02}"
            config = scene_config(SCENE)
            config["run_id"] = label
            config_path = root / f"{label}.json"
            if 摘要(config_path) != row["config_sha256"] or json.loads(config_path.read_text()) != config:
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
                raise ValueError(f"{label} 实际运行环境或资格不符")
            runtime = data["config"]
            config["run_id"] = runtime["run_id"]
            config["measurement"]["start_at_ns"] = runtime["measurement"]["start_at_ns"]
            if runtime != config or not runtime["run_id"].startswith(label + "-"):
                raise ValueError(f"{label} 实际运行配置不符")
            rtg = verify_membership(path, arm)
            if row["rtg"] != rtg:
                raise ValueError(f"{label} 分组证据不一致")
            renderers.add((rtg["renderer"], env["qt_version"], env["graphics_backend"], env["render_loop"]))
            for slot, value in helper_values(path).items():
                if helper.setdefault(slot, value) != value:
                    raise ValueError(f"{label} 同槽辅助计算结果变化")
            k1 = audit(path, record=True)
            if "k1" in row and row["k1"] != k1:
                raise ValueError(f"{label} 修订关联复核结果不一致")
            summary = analyze(path)
            if not summary["eligibility"]["performance_comparison"]:
                raise ValueError(f"{label} 未通过性能比较资格")
            metrics = dict(summary["metrics"])
            metrics.update(planned_submit_metrics(path, runtime))
            planned, requested, skipped = (metrics[f"update_{k}_count"] for k in ("planned", "requested", "skipped"))
            if planned != 30 or planned != requested + skipped:
                raise ValueError(f"{label} 计划槽数不符")
            arms[arm].append(dict(block=block, run=i, metrics=metrics))
            if block in (2, 3):
                paired.append(dict(row, arm=arm, pair=i + 5 * (block == 3)))
    if len(renderers) != 1:
        raise ValueError("三组的图形路径不一致")
    result = {}
    for arm, rows in arms.items():
        measures = [row["metrics"] for row in rows]
        counts = dict(planned=sum(m["update_planned_count"] for m in measures),
                      requested=sum(m["update_requested_count"] for m in measures),
                      skipped=sum(m["update_skipped_count"] for m in measures),
                      missed=sum(m["frame_deadline_miss_count"] for m in measures),
                      unsubmitted=sum(m["frame_unsubmitted_count"] for m in measures))
        scheduled = [(m["frame_deadline_miss_count"] + m["update_skipped_count"]) / m["update_planned_count"] for m in measures]
        result[arm] = dict(counts=counts, medians={key: median(m[key] for m in measures if m[key] is not None)
                                                  for key in METRICS}, planned_not_on_time_median=median(scheduled),
                           block_miss_rate={str(block): median(r["metrics"]["frame_deadline_miss_rate"] for r in rows
                                                               if r["block"] == block) for block in {r["block"] for r in rows}},
                           runs=rows)
    return dict(demo_sha256=demo, overlay_sha256=overlay, boots=boots, renderer=next(iter(renderers)), arms=result,
                rtg_paired=pairs_summary(paired, 10))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("batch", type=Path)
    args = cli.parse_args()
    print(json.dumps(summarize(args.batch.resolve()), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
