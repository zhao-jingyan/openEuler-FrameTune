#!/usr/bin/env python3
"""对 Phase A 的 setup 和 policy 对照执行无依赖的精确置换检验。"""

import argparse
import hashlib
import itertools
import json
import statistics
from pathlib import Path


METRICS = (
    ("frame_on_time_ratio", "on-time", 100.0),
    ("frame_late_2plus_rate", "late >=2 period rate", 100.0),
    ("frame_unsubmitted_rate", "unsubmitted rate", 100.0),
    ("request_to_submit_p99_ns", "request→submit p99", 1_000_000.0),
    ("frame_lateness_p99_ns", "frame lateness p99", 1_000_000.0),
    ("frame_max_consecutive_miss", "max consecutive miss", 1.0),
    ("background_tasks_per_s", "background task/s", 1.0),
)
SCENES = ("no-background", "continuous-4", "burst-sync")
SETUPS = {
    "S0": "S0-matched",
    "S1": "S1-walt",
    "S2": "S2-rtg-core",
    "S3": "S3-frame-rtg",
    "S4": "S4-frame-rtg-limit",
}
LADDER = (("S0→S1", "S0", "S1"), ("S1→S2", "S1", "S2"),
          ("S2→S3", "S2", "S3"), ("S3→S4", "S3", "S4"))
POLICY = (("S3 P0→P1", "S3"), ("S4 P0→P1", "S4"))


def load_matrices(root):
    """只加载本批次中身份和启动证据完整的五档 setup。"""
    matrices = {}
    identity = None
    environment_identity = None
    for setup, directory in SETUPS.items():
        run_dir = root / directory
        run_manifest = json.loads((run_dir / "run-manifest.json").read_text(encoding="utf-8"))
        boot = json.loads((run_dir / "boot-verification.json").read_text(encoding="utf-8"))
        matrix_manifest = json.loads((run_dir / "matrix/manifest.json").read_text(encoding="utf-8"))
        if run_manifest.get("status") != "completed" or boot.get("passed") is not True:
            raise ValueError(f"{setup} 未完成或启动验收失败")
        if run_manifest.get("setup_id") != _setup_id(setup):
            raise ValueError(f"{setup} 的 setup_id 不匹配")
        if matrix_manifest.get("status") != "completed":
            raise ValueError(f"{setup} 的矩阵未完成")
        if inputs_setup := matrix_manifest.get("inputs", {}).get("setup_id"):
            if inputs_setup != _setup_id(setup):
                raise ValueError(f"{setup} 的矩阵 setup_id 不匹配")
        else:
            raise ValueError(f"{setup} 的矩阵缺少 setup_id")
        expected_conditions = ["default", "controlled"] if setup in ("S3", "S4") else ["default"]
        inputs = matrix_manifest.get("inputs", {})
        if inputs.get("conditions") != expected_conditions:
            raise ValueError(f"{setup} 的 policy 条件不符合 Phase A v1")
        if inputs.get("scenarios") != list(SCENES):
            raise ValueError(f"{setup} 的场景不符合 Phase A v1")
        if inputs.get("repetitions") != run_manifest.get("repetitions_per_cell"):
            raise ValueError(f"{setup} 的重复次数与 run manifest 不匹配")
        if inputs.get("config_sha256") != run_manifest.get("experiment_config_sha256"):
            raise ValueError(f"{setup} 的 bench 配置摘要与 run manifest 不匹配")
        if boot.get("actual", {}).get("boot_id") != run_manifest.get("boot_id"):
            raise ValueError(f"{setup} 的启动 ID 与 run manifest 不匹配")
        if boot.get("actual", {}).get("config_sha256") != run_manifest.get("config_sha256"):
            raise ValueError(f"{setup} 的 kernel config 摘要与启动证据不匹配")
        matrix_path = run_dir / "matrix/matrix.json"
        digest = hashlib.sha256(matrix_path.read_bytes()).hexdigest()
        if digest != run_manifest.get("matrix_sha256"):
            raise ValueError(f"{setup} 的 matrix 摘要校验失败")
        environment_path = run_dir / "environment.json"
        environment_digest = hashlib.sha256(environment_path.read_bytes()).hexdigest()
        if environment_digest != run_manifest.get("environment_sha256"):
            raise ValueError(f"{setup} 的环境探针摘要校验失败")
        environment = json.loads(environment_path.read_text(encoding="utf-8"))
        cgroup_membership = {}
        for line in (environment.get("cgroup") or "").splitlines():
            fields = line.split(":", 2)
            if len(fields) == 3:
                controllers = tuple(sorted(fields[1].split(",")))
                cgroup_membership[controllers] = fields[2]
        current_environment = (
            tuple(environment.get("effective_cpus") or ()),
            tuple(environment.get("loaded_modules") or ()),
            tuple(sorted(cgroup_membership.items())),
        )
        if environment_identity is None:
            environment_identity = current_environment
        elif current_environment != environment_identity:
            raise ValueError(f"{setup} 与其他 setup 的 CPU/cgroup/已加载模块环境不一致")
        source_bundle = Path(run_manifest["source_bundle"])
        if not source_bundle.is_file():
            # 实验 VM 的绝对路径在宿主机不可用时，从随批次归档的同名文件读取。
            source_bundle = root / source_bundle.name
        source_digest = hashlib.sha256(source_bundle.read_bytes()).hexdigest()
        if source_digest != run_manifest.get("source_bundle_sha256"):
            raise ValueError(f"{setup} 的源码包摘要校验失败")
        current_identity = (
            run_manifest.get("vm_baseline_id"),
            run_manifest.get("vm_uuid"),
            run_manifest.get("source_bundle_sha256"),
            run_manifest.get("experiment_config_sha256"),
            run_manifest.get("repetitions_per_cell"),
        )
        if identity is None:
            identity = current_identity
        elif current_identity != identity:
            raise ValueError(f"{setup} 与其他 setup 的 VM/source/bench/repetition 身份不一致")
        matrix = json.loads(matrix_path.read_text(encoding="utf-8"))
        repetitions = run_manifest.get("repetitions_per_cell")
        if repetitions != 9:
            raise ValueError(f"{setup} 的重复次数不是冻结的 9 轮")
        for scene in SCENES:
            if scene not in matrix:
                raise ValueError(f"{setup} 缺少场景 {scene}")
            records = matrix[scene].get("records", [])
            for condition in expected_conditions:
                selected = [row for row in records if row.get("condition") == condition]
                indexes = [row.get("repetition") for row in selected]
                if len(selected) != repetitions or sorted(indexes) != list(range(1, repetitions + 1)):
                    raise ValueError(
                        f"{setup}/{scene}/{condition} 必须恰有 repetition 1..{repetitions}"
                    )
                for row in selected:
                    if row.get("eligibility", {}).get("performance_comparison") is not True:
                        raise ValueError(
                            f"{setup}/{scene}/{condition}/r{row.get('repetition')} "
                            "未通过 performance_comparison eligibility"
                        )
                    if not isinstance(row.get("metrics"), dict):
                        raise ValueError(f"{setup}/{scene}/{condition} 缺少 metrics")
            unexpected = sorted({row.get("condition") for row in records} - set(expected_conditions))
            if unexpected:
                raise ValueError(f"{setup}/{scene} 出现意外 policy 条件：{unexpected}")
        matrices[setup] = matrix
    return matrices


def _setup_id(short_id):
    return SETUPS[short_id]


def values(matrix, scene, condition, key):
    """按 repetition 顺序返回已经通过完整性门槛的逐轮值。"""
    rows = sorted(
        (row for row in matrix[scene]["records"] if row["condition"] == condition),
        key=lambda row: row["repetition"],
    )
    return [row["metrics"].get(key) for row in rows]


def paired_permutation_pvalue(left, right):
    """对逐轮差值的均值执行双侧精确符号置换检验。"""
    if len(left) != len(right):
        raise ValueError("配对置换检验的两组 repetition 数量不一致")
    differences = [
        right_value - left_value
        for left_value, right_value in zip(left, right)
        if left_value is not None and right_value is not None
    ]
    if not differences:
        return None
    observed = abs(statistics.mean(differences))
    extreme = 0
    for signs in itertools.product((-1, 1), repeat=len(differences)):
        candidate = abs(statistics.mean(
            sign * difference for sign, difference in zip(signs, differences)
        ))
        if candidate >= observed - 1e-12:
            extreme += 1
    return extreme / (2 ** len(differences))


def unpaired_permutation_pvalue(left, right):
    """对两组重复运行的均值差执行双侧精确标签置换检验。"""
    left = [value for value in left if value is not None]
    right = [value for value in right if value is not None]
    if not left or not right:
        return None
    combined = left + right
    left_size = len(left)
    observed = abs(statistics.mean(right) - statistics.mean(left))
    extreme = 0
    total = 0
    for indexes in itertools.combinations(range(len(combined)), left_size):
        selected = set(indexes)
        candidate_left = [combined[index] for index in indexes]
        candidate_right = [
            combined[index]
            for index in range(len(combined))
            if index not in selected
        ]
        candidate = abs(
            statistics.mean(candidate_right) - statistics.mean(candidate_left)
        )
        if candidate >= observed - 1e-12:
            extreme += 1
        total += 1
    return extreme / total


def holm_adjust(pvalues):
    """在一个 setup×scene 的指标族内执行 Holm 校正。"""
    adjusted = [None] * len(pvalues)
    order = sorted(
        range(len(pvalues)),
        key=lambda index: pvalues[index] if pvalues[index] is not None else 1.0,
    )
    previous = 0.0
    for rank, index in enumerate(order):
        if pvalues[index] is None:
            continue
        value = min(1.0, (len(pvalues) - rank) * pvalues[index])
        previous = max(previous, value)
        adjusted[index] = previous
    return adjusted


def effect_value(left, right, scale):
    left = [value for value in left if value is not None]
    right = [value for value in right if value is not None]
    if not left or not right:
        return None
    difference = statistics.median(right) - statistics.median(left)
    if scale == 100.0:
        return difference * 100.0
    return difference / scale


def format_effect(value, key):
    if value is None:
        return "—"
    if key.endswith("_ratio") or key.endswith("_rate"):
        return f"{value:+.1f} 个百分点"
    if key.endswith("_ns"):
        return f"{value:+.2f} ms"
    if key == "background_tasks_per_s":
        return f"{value:+,.0f}"
    return f"{value:+.1f}"


def analyze_family(matrices, scene, comparison):
    label, left_setup, right_setup, left_condition, right_condition, paired = comparison
    rows = []
    for key, metric_label, scale in METRICS:
        left = values(matrices[left_setup], scene, left_condition, key)
        right = values(matrices[right_setup], scene, right_condition, key)
        if not any(value is not None for value in left + right):
            continue
        pvalue = (
            paired_permutation_pvalue(left, right)
            if paired else unpaired_permutation_pvalue(left, right)
        )
        rows.append({
            "key": key,
            "label": metric_label,
            "effect": effect_value(left, right, scale),
            "pvalue": pvalue,
        })
    adjusted = holm_adjust([row["pvalue"] for row in rows])
    for row, value in zip(rows, adjusted):
        row["holm"] = value
    return label, rows


def render(root, matrices):
    lines = [
        "# Phase A 统计汇总",
        "",
        "本报告由 `tools/analyze_phase_a.py` 从同一 VM baseline、源码包和 bench 配置的五个验收 run 生成。",
        "S0–S2 比较 `default`；S3/S4 另比较 `default` 与 `controlled`。",
        "",
        "## 统计口径",
        "",
        "- setup ladder（S0→S1→S2→S3→S4）使用两组 9 轮数据的双侧精确标签置换检验。",
        "- 同一 setup 的 P0→P1 使用相同 repetition 的双侧精确符号置换检验。",
        "- p 值的检验统计量是均值差；表中 effect 是中位数差，更贴近主结果表的报告口径。",
        "- Holm 校正在每个“setup × scene”的 8 个指标族内进行；因此这是局部显著性，",
        "  不是把所有 setup、scene、metric 混成一个全局结论。",
        "- `p < 0.05` 且 `Holm < 0.05` 才标记为“局部显著”；其余只能称为方向性变化。",
        "",
        "## 局部显著结果",
        "",
        "| scene | contrast | metric | median effect | p | Holm |",
        "| --- | --- | --- | ---: | ---: | ---: |",
    ]
    all_families = []
    for scene in SCENES:
        for label, left, right in LADDER:
            all_families.append((scene, analyze_family(
                matrices, scene, (label, left, right, "default", "default", False)
            )))
        for label, setup in POLICY:
            all_families.append((scene, analyze_family(
                matrices, scene, (label, setup, setup, "default", "controlled", True)
            )))
    significant = []
    for scene, (label, rows) in all_families:
        for row in rows:
            if row["pvalue"] < 0.05 and row["holm"] < 0.05:
                significant.append((scene, label, row))
                lines.append(
                    f"| `{scene}` | {label} | {row['label']} | "
                    f"{format_effect(row['effect'], row['key'])} | "
                    f"{row['pvalue']:.4f} | {row['holm']:.4f} |"
                )
    if not significant:
        lines.append("| — | — | — | — | — | — |")
    lines += [
        "",
        "## 全部对照的方向性摘要",
        "",
        "下表列出每个 setup×scene 对照中，按中位数改善幅度最大的最多三个帧体验指标；",
        "它们不是显著性筛选结果，`Holm` 列仍需结合上面的局部显著规则解释。",
        "",
        "| scene | contrast | top directional metrics |",
        "| --- | --- | --- |",
    ]
    for scene, (label, rows) in all_families:
        candidates = [row for row in rows if row["effect"] is not None]
        candidates.sort(key=lambda row: abs(row["effect"]), reverse=True)
        summary = ", ".join(
            f"{row['label']} {format_effect(row['effect'], row['key'])} "
            f"(Holm {row['holm']:.3f})"
            for row in candidates[:3]
        )
        lines.append(f"| `{scene}` | {label} | {summary} |")
    lines += [
        "",
        "## 结论边界",
        "",
        "1. 本报告按单个 setup×scene 的指标族做 Holm 校正；如需跨全部比较宣称结论，",
        "   必须额外做全局多重比较校正。",
        "2. p 值只表示统计证据，不代表工程收益；同时核对尾延迟、连续 miss 与后台吞吐。",
        "3. 结论仅适用于该 VM baseline、冻结 bench 和本次源码包；跨天复跑后再作稳定性判断。",
        "",
    ]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    matrices = load_matrices(args.results_root)
    args.output.write_text(render(args.results_root, matrices), encoding="utf-8")
    print(args.output)


if __name__ == "__main__":
    main()
