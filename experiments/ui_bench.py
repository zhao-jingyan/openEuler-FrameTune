"""生成三组 Frame RTG 实验使用的冻结 T6 突发 UI 配置。"""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCENE = "T6-helper-detached"


def scene_config(scene):
    if scene != SCENE:
        raise ValueError(f"不支持的场景：{scene}")
    config = json.loads((ROOT / "configs/e1-heavy.json").read_text(encoding="utf-8"))
    config["run_id"] = scene
    config["workload"]["scene_id"] = "waveform-burst-helper-detached-v1"
    config["competition"].update(workers=4, mode="continuous")
    config["frozen"] = dict(workload=True, targets=True, protocol=True)
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene", choices=(SCENE,), default=SCENE, nargs="?")
    args = parser.parse_args()
    print(json.dumps(scene_config(args.scene), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
