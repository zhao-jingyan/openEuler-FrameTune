"""在匹配 vanilla 内核上验收三组帧依赖配对和两个原场景。"""

import argparse
import csv
import json
import sys
from pathlib import Path

from analyze.main import analyze
from analyze.revisions import audit
from experiments.ui_bench import PAIR_BASES, PAIRED_SCENES, scene_config
from tools.run_phase_a_setup import ROOT, 停止显示, 启动显示, 摘要, 运行


def helper_values(run):
    with (run / "frame_helper.csv").open(encoding="utf-8", newline="") as stream:
        return {int(row["update_id"]): int(row["value"]) for row in csv.DictReader(stream)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--demo-bin", type=Path, required=True)
    parser.add_argument("--source-bundle", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    record = {"source_revision": args.source_revision, "source_bundle_sha256": 摘要(args.source_bundle),
              "demo_sha256": 摘要(args.demo_bin), "status": "running", "scenes": {}, "pairs": {}}
    report = output / "smoke.json"

    def save():
        report.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    display = None
    save()
    try:
        display = 启动显示(output)
        运行([sys.executable, str(ROOT / "tools/verify_boot_setup.py"),
             "--manifest", str(ROOT / "configs/boot-setup-manifest.json"), "--setup-id", "S0-matched",
             "--output", str(output / "boot-verification.json")])
        运行([sys.executable, str(ROOT / "tools/probe_environment.py"),
             "--output", str(output / "environment.json")])
        for scene in ("T2-heavy-idle", "T5-ui-burst-idle", *PAIRED_SCENES):
            config = output / f"{scene}.json"
            config.write_text(json.dumps(scene_config(scene), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            stdout = 运行([sys.executable, "-m", "runner", "--config", str(config), "--output-root",
                           str(output / "runs"), "--demo-bin", str(args.demo_bin.resolve())])
            run = Path(stdout.splitlines()[-1])
            revision = audit(run, record=True)
            summary = analyze(run)
            metrics = summary["metrics"]
            planned, requested, skipped = (metrics[f"update_{key}_count"] for key in ("planned", "requested", "skipped"))
            expected = 30 if scene.startswith(("T5-", "T6-")) else 180
            if (not summary["eligibility"]["performance_comparison"] or
                    planned != expected or planned != requested + skipped or requested == 0):
                raise ValueError(f"{scene}：采样未满足可比性或槽位计数契约")
            record["scenes"][scene] = {"run": str(run.relative_to(output)), "config_sha256": 摘要(config),
                                       "revision_audit": revision, "metrics": metrics}
            save()
            print(f"{scene}：计划 {planned}，派发 {requested}，跳过 {skipped}", flush=True)
        for key in PAIR_BASES:
            detached, required = (helper_values(output / record["scenes"][f"{key}-helper-{mode}"]["run"])
                                  for mode in ("detached", "required"))
            shared = detached.keys() & required.keys()
            if not shared or any(detached[slot] != required[slot] for slot in shared):
                raise ValueError(f"{key}：共同派发槽的辅助计算结果不一致")
            record["pairs"][key] = {"common_slots_with_equal_helper_output": len(shared)}
        record["status"] = "completed"
    except Exception as error:
        record.update(status="failed", failure=str(error))
        raise
    finally:
        停止显示(display)
        save()
    print(report)


if __name__ == "__main__":
    main()
