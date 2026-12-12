"""运行 UI 帧级 RTG 测试矩阵。"""

import argparse
import json
from pathlib import Path
import subprocess
import sys

from experiments.protocol import BACKGROUNDS, FOREGROUNDS, PHASES, SETUPS

ROOT = Path(__file__).resolve().parents[2]

SCENARIOS = {
    "no-background": BACKGROUNDS["B0-none"],
    "continuous-1": BACKGROUNDS["B1-continuous-1"],
    "continuous-2": BACKGROUNDS["B2-continuous-2"],
    "continuous-4": BACKGROUNDS["B3-continuous-4"],
    "burst-sync": BACKGROUNDS["B4-burst-sync-2"],
    "burst-stagger": BACKGROUNDS["B5-burst-stagger-2"],
}

SCENARIO_IDS = {
    "no-background": "B0-none",
    "continuous-1": "B1-continuous-1",
    "continuous-2": "B2-continuous-2",
    "continuous-4": "B3-continuous-4",
    "burst-sync": "B4-burst-sync-2",
    "burst-stagger": "B5-burst-stagger-2",
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--demo-bin", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--duration-ms", type=int, default=3000)
    parser.add_argument("--scenario", action="append", choices=tuple(SCENARIOS))
    parser.add_argument("--setup-id", choices=tuple(SETUPS), default="S4-frame-rtg-limit")
    parser.add_argument("--phase-id", choices=tuple(PHASES), default="phase-a")
    parser.add_argument("--foreground-id", choices=tuple(FOREGROUNDS),
                        default="F2-steady-heavy")
    parser.add_argument("--conditions", nargs="+", choices=("default", "controlled"),
                        default=("default", "controlled"))
    args = parser.parse_args(argv)
    if args.output.exists():
        print(f"输出目录已存在：{args.output}", file=sys.stderr)
        return 2
    args.output.mkdir(parents=True)
    selected = args.scenario or list(SCENARIOS)
    reports = {}
    for name in selected:
        scenario = SCENARIOS[name]
        scenario_output = args.output / name
        command = [
            sys.executable, "-m", "experiments.mechanism.compare",
            "--config", str(args.config),
            "--output", str(scenario_output),
            "--demo-bin", str(args.demo_bin),
            "--repetitions", str(args.repetitions),
            "--workers", str(scenario["workers"]),
            "--background-mode", scenario["mode"],
            "--burst-work-ms", str(scenario["burst_work_ms"]),
            "--burst-idle-ms", str(scenario["burst_idle_ms"]),
            "--phase-stride-ms", str(scenario["phase_stride_ms"]),
            "--duration-ms", str(args.duration_ms),
            "--setup-id", args.setup_id,
            "--phase-id", args.phase_id,
            "--foreground-id", args.foreground_id,
            "--background-id", SCENARIO_IDS[name],
            "--conditions", *args.conditions,
        ]
        print(f"运行场景 {name}", file=sys.stderr, flush=True)
        result = subprocess.run(command, cwd=ROOT)
        if result.returncode:
            return result.returncode
        reports[name] = json.loads((scenario_output / "comparison.json").read_text(
            encoding="utf-8"))
    path = args.output / "matrix.json"
    path.write_text(json.dumps(reports, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
