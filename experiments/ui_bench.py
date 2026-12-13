"""生成冻结的 UI bench 配置：python -m experiments.ui_bench <场景 ID>。"""

import argparse
import json
from pathlib import Path

from .protocol import BACKGROUNDS, FOREGROUNDS
from tools.ui_schedule import BURST_SCENE, HELPER_MODES


ROOT = Path(__file__).resolve().parents[1]
SCENES = {
    "T1-light-idle": ("F1-steady-light", "B0-none"),
    "T2-heavy-idle": ("F2-steady-heavy", "B0-none"),
    "T3-heavy-medium": ("F2-steady-heavy", "B2-continuous-2"),
    "T4-heavy-saturated": ("F2-steady-heavy", "B3-continuous-4"),
    "T5-ui-burst-idle": ("F3-burst-ui", "B0-none"),
    "T6-ui-burst-saturated": ("F3-burst-ui", "B3-continuous-4"),
}
PAIR_BASES = {name.split("-", 1)[0]: name for name in
              ("T3-heavy-medium", "T4-heavy-saturated", "T6-ui-burst-saturated")}
PAIRED_SCENES = {f"{key}-helper-{mode}": (base, mode)
                 for key, base in PAIR_BASES.items() for mode in HELPER_MODES}


def scene_config(scene):
    base, helper = PAIRED_SCENES.get(scene, (scene, None))
    foreground, background = SCENES[base]
    ui, load = FOREGROUNDS[foreground], BACKGROUNDS[background]
    path = ROOT / "configs" / f"e1-{ui['profile']}.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    config["run_id"] = scene
    if helper:
        shape = "burst-" if ui["ui_burst"] else ""
        config["workload"]["scene_id"] = f"waveform-{shape}helper-{helper}-v1"
    elif ui["ui_burst"]:
        config["workload"]["scene_id"] = BURST_SCENE
    config["competition"].update(workers=load["workers"], mode=load["mode"])
    config["frozen"] = dict(workload=True, targets=True, protocol=True)
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene", choices=(*SCENES, *PAIRED_SCENES))
    args = parser.parse_args()
    print(json.dumps(scene_config(args.scene), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
