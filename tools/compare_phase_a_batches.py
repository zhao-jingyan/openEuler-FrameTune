#!/usr/bin/env python3
"""比较两个独立 Phase A v2 批次；只并列，不混合两批样本。"""

import argparse
import hashlib
import json
from pathlib import Path
from statistics import median

from analyze_phase_a import SCENES, SETUPS, load_matrices, values

FIELDS = ("vm_baseline_id", "vm_uuid", "source_bundle_sha256", "experiment_config_sha256",
          "demo_sha256", "repetitions_per_cell")
METRICS = ("frame_on_time_ratio", "frame_unsubmitted_rate", "frame_lateness_p99_ns",
           "frame_max_consecutive_miss", "background_tasks_per_s", "update_skipped_count",
           "request_to_submit_p99_ns", "frame_on_time_count", "frame_requested_count")


def batch(root):
    matrices = load_matrices(root)
    starts, kernel, fingerprints, cells = {}, {}, set(), {}
    for key, setup in SETUPS.items():
        path = root / setup
        manifest = json.loads((path / "run-manifest.json").read_text())
        boot = (path / "boot-verification.json").read_bytes()
        if hashlib.sha256(boot).hexdigest() != manifest["boot_verification_sha256"]:
            raise ValueError(f"{path} 的启动证据摘要不符")
        matrix = json.loads((path / "matrix/manifest.json").read_text())
        if matrix["inputs"]["demo_bin_sha256"] != manifest["demo_sha256"]:
            raise ValueError(f"{path} 的 demo 证据摘要不符")
        starts[setup] = dict(boot_id=manifest["boot_id"], created_at_utc=manifest["created_at_utc"])
        kernel[setup] = [manifest["kernel_release"], manifest["config_sha256"]]
        fingerprints.add(tuple(manifest[k] for k in FIELDS))
        for scene in SCENES:
            for policy in manifest["policy_conditions"]:
                metrics = {}
                for field in METRICS:
                    observed = [value for value in values(matrices[key], scene, policy, field) if value is not None]
                    if observed:
                        metrics[field] = dict(median=median(observed), low=min(observed), high=max(observed))
                series = matrices[key][scene]["records"]
                rounds = [r for r in series if r["condition"] == policy]
                cells[f"{setup}/{scene}/{policy}"] = dict(rounds=len(rounds), metrics=metrics)
    boot_ids = {record["boot_id"] for record in starts.values()}
    if len(fingerprints) != 1 or len(boot_ids) != len(SETUPS):
        raise ValueError(f"{root} 的冻结指纹不一致或复用了 boot ID")
    return dict(name=root.name, boot=starts, kernel=kernel, fingerprints=dict(zip(FIELDS, fingerprints.pop())),
                cells=cells, total_runs=sum(cell["rounds"] for cell in cells.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("reproduction", type=Path)
    args = parser.parse_args()
    one, two = batch(args.baseline), batch(args.reproduction)
    if any(one[k] != two[k] for k in ("fingerprints", "kernel")) or one["cells"].keys() != two["cells"].keys():
        parser.error("两批内核、VM、源码、demo、bench 或实验矩阵不一致")
    if {r["boot_id"] for r in one["boot"].values()} & {r["boot_id"] for r in two["boot"].values()}:
        parser.error("不接受同一启动作为跨批复现")
    print(json.dumps(dict(baseline=one, reproduction=two), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
