"""把 vanilla、无活动组 RTG 内核和 RTG policy 汇总成三张表。"""

import argparse
import json
from pathlib import Path
import statistics

METRICS = (
    ("frame_on_time_ratio", "on-time %", 100.0),
    ("frame_deadline_miss_count", "missed frames", 1.0),
    ("frame_late_1_period_count", "late 1 period", 1.0),
    ("frame_late_2_period_count", "late 2 periods", 1.0),
    ("frame_late_3plus_period_count", "late >=3 periods", 1.0),
    ("frame_lateness_p99_ns", "lateness p99 ms", 1_000_000.0),
    ("stage_p95_ns", "stage p95 ms", 1_000_000.0),
    ("stage_p99_ns", "stage p99 ms", 1_000_000.0),
    ("request_to_submit_p95_ns", "request p95 ms", 1_000_000.0),
    ("request_to_submit_p99_ns", "request p99 ms", 1_000_000.0),
    ("submit_interval_p99_ns", "submit p99 ms", 1_000_000.0),
    ("background_tasks_per_s", "background task/s", 1.0),
    ("frame_max_consecutive_miss", "max consecutive miss", 1.0),
)


def median_metric(records, key):
    values = [row["metrics"].get(key) for row in records
              if row["metrics"].get(key) is not None]
    return statistics.median(values) if values else None


def table(title, matrix, condition):
    scenarios = sorted(matrix)
    lines = [f"## {title}", ""]
    lines.append("| 场景 | " + " | ".join(label for _, label, _ in METRICS) + " |")
    lines.append("| --- | " + " | ".join("---:" for _ in METRICS) + " |")
    for scenario in scenarios:
        records = [row for row in matrix[scenario]["records"]
                   if row["condition"] == condition]
        if not records:
            continue
        values = []
        for key, _, scale in METRICS:
            value = median_metric(records, key)
            if value is None:
                values.append("-")
            elif key == "frame_on_time_ratio":
                values.append(f"{value * 100.0:.3f}")
            else:
                values.append(f"{value / scale:.3f}")
        lines.append(f"| {scenario} | " + " | ".join(values) + " |")
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vanilla", type=Path, required=True,
                        help="stock 内核 matrix.json")
    parser.add_argument("--modified", type=Path, required=True,
                        help="RTG 内核 default/controlled matrix.json")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    vanilla = json.loads(args.vanilla.read_text(encoding="utf-8"))
    modified = json.loads(args.modified.read_text(encoding="utf-8"))
    missing = sorted(set(vanilla) ^ set(modified))
    if missing:
        raise SystemExit("场景集合不一致：" + ", ".join(missing))
    text = "\n".join((
        "# FrameTune 三层结果",
        "",
        "每格为同场景重复运行的中位数。截止指标是软件 `FRAME_SUBMIT` 截止，不是实际显示掉帧。",
        "",
        table("Table 1. Vanilla stock openEuler", vanilla, "default"),
        table("Table 2. Modified WALT/RTG kernel, no active RTG group", modified, "default"),
        table("Table 3. RTG policy active", modified, "controlled"),
    ))
    args.output.write_text(text, encoding="utf-8")
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
