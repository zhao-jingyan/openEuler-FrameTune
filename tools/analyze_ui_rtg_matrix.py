"""审核两份完整矩阵，生成按场景、setup 和配对差异组织的结果。"""

import argparse
import json
from pathlib import Path
from statistics import median

from tools.run_ui_rtg_matrix import order


METRICS = ("frame_deadline_miss_rate", "plan_to_submit_p50_ns", "plan_to_submit_p95_ns",
           "update_skipped_count", "background_tasks_per_s")


def load_matrix(path, suite, setup):
    document = json.loads(path.read_text(encoding="utf-8"))
    if (document["suite"], document["setup"], document["status"], document["repetitions"]) != (
            suite, setup, "completed", 9):
        raise ValueError(f"矩阵未完成或条件错误：{path}")
    expected = [(scene, profile, index + 1) for index in range(9) for scene, profile in order(suite, index)]
    actual = [(r["scene"], r["profile"], r["repetition"]) for r in document["runs"]]
    if actual != expected:
        raise ValueError(f"矩阵轮次重复、缺失或执行顺序错误：{path}")
    for row in document["runs"]:
        metrics = row["metrics"]
        if (metrics["update_planned_count"] != metrics["update_requested_count"] + metrics["update_skipped_count"] or
                metrics["update_requested_count"] <= 0 or any(metrics[name] is None for name in METRICS)):
            raise ValueError(f"指标不完整：{row['path']}")
    return document


def summarize(documents):
    first, second = documents
    for key in ("source_revision", "source_bundle_sha256", "demo_sha256"):
        if not first[key] or first[key] != second[key]:
            raise ValueError(f"两份矩阵的 {key} 不一致")
    cells = {}
    for doc in documents:
        for row in doc["runs"]:
            cells.setdefault((row["scene"], row["profile"]), []).append(row["metrics"])
    return cells


def report(cells, source_revision):
    result = ["# 帧依赖与分级 RTG 实验", "",
              f"代码：`{source_revision}`。每格 9 轮，筛选轮不计入。", "",
              "提交指 Qt 软件提交；时延按有提交的修订计算。miss 分母为实际请求；跳过槽单列。",
              "表内为逐轮指标的中位数，miss 方括号内为九轮最小值至最大值。", "",
              "| 场景 | Setup | miss % [范围] | 计划→提交 p50 / p95 ms | 跳过槽 | 后台任务/s |",
              "| --- | --- | ---: | ---: | ---: | ---: |"]
    for (scene, profile), runs in sorted(cells.items()):
        miss = [100 * run[METRICS[0]] for run in runs]
        p50, p95, skipped, throughput = (median(run[key] for run in runs) for key in METRICS[1:])
        result.append(f"| {scene} | {profile.upper()} | {median(miss):.2f} [{min(miss):.2f}, {max(miss):.2f}] | "
                      f"{p50 / 1e6:.2f} / {p95 / 1e6:.2f} | {skipped:g} | {throughput:.0f} |")
    result.extend(["", "## 同轮策略增量", "",
                   "负值表示后一策略的 miss 或 p95 更低。正／负／零方向按逐轮 miss 差值统计；"
                   "U0→U1 跨内核分块，只比较各自九轮中位数，不视作交替配对。", "",
                   "| 场景 | 增量 | miss 差（百分点） | p95 差（ms） | 跳过槽差 | 后台吞吐差（任务/s） | miss 降/升/平 |",
                   "| --- | --- | ---: | ---: | ---: | ---: | ---: |"])
    for scene in sorted({scene for scene, _ in cells}):
        for index in range(5 if scene.endswith("required") else 4):
            before, after = f"u{index}", f"u{index + 1}"
            a, b = cells[scene, before], cells[scene, after]
            metrics = (METRICS[0], *METRICS[2:])
            if index:
                pairs = [[right[key] - left[key] for left, right in zip(a, b)] for key in metrics]
                miss, p95, skip, throughput = map(median, pairs)
                signs = [sum(compare(diff) for diff in pairs[0]) for compare in
                         (lambda x: x < 0, lambda x: x > 0, lambda x: x == 0)]
                directions = "/".join(map(str, signs))
            else:
                miss, p95, skip, throughput = (median(run[key] for run in b) - median(run[key] for run in a)
                                                for key in metrics)
                directions = "不配对"
            result.append(f"| {scene} | {before.upper()}→{after.upper()} | {miss * 100:+.2f} | {p95 / 1e6:+.2f} | "
                          f"{skip:+g} | {throughput:+.0f} | {directions} |")
    return "\n".join(result) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vanilla", type=Path, required=True)
    parser.add_argument("--rtg", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    vanilla = load_matrix(args.vanilla, "vanilla", "S0-matched")
    rtg = load_matrix(args.rtg, "full", "S3-frame-rtg")
    cells = summarize((vanilla, rtg))
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(report(cells, rtg["source_revision"]))
    print(args.output)


if __name__ == "__main__":
    main()
