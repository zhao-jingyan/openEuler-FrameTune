"""采集 T6/U2 的晚交路径；诊断结果不并入正式矩阵。"""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import shlex
import sys

from analyze.alignment import verify_parsed_alignment
from analyze.revisions import audit_parsed
from analyze.scheduler import scheduler_metrics
from experiments.ui_bench import scene_config
from tools.analyze_phase_b_probe import split
from tools.run_phase_a_setup import ROOT, 停止显示, 启动显示, 摘要, 运行
from tools.run_ui_rtg_matrix import validate_hints
from tools.validate_run import validate_run


SCENE = "T6-helper-detached"
REPETITIONS = 5
DEMO_SHA = "a2abf690a7fa6410a3cdc7b9197a65b05757e90dbe25a40f1348b7682f3cc0e2"


def swap_wrapper(output, demo, probe):
    # 只插桩 demo；调度采集器、Xvfb 和后台任务不继承这些变量。
    wrapper = output / "demo-swap-wrapper"
    wrapper.write_text("#!/bin/sh\n"
                       "run_dir= previous=\n"
                       "for arg do\n"
                       "  if [ \"$previous\" = --run-dir ]; then run_dir=$arg; fi\n"
                       "  previous=$arg\n"
                       "done\n"
                       "[ -n \"$run_dir\" ] || exit 2\n"
                       f"export LD_PRELOAD={shlex.quote(str(probe.resolve()))}\n"
                       "export FRAMETUNE_SWAP_TRACE=\"$run_dir/swap-api.csv\"\n"
                       f"exec {shlex.quote(str(demo.resolve()))} \"$@\"\n")
    wrapper.chmod(0o700)
    return wrapper


def render_paths(events, intervals, lower, upper, period):
    requests, published, submitted, frame_events = {}, {}, {}, defaultdict(dict)
    skipped = 0
    for event in events:
        kind = event["event"]
        if kind == "UPDATE_REQUEST" and lower <= event["planned_ns"] < upper:
            requests[event["revision"]] = event
        elif kind == "UPDATE_SKIPPED" and lower <= event["planned_ns"] < upper:
            skipped += 1
        elif kind == "STAGE_END":
            published[event["revision"]] = event["timestamp_ns"]
        elif kind in ("SYNC_CONSUME", "RENDER_END"):
            frame_events[event["frame_id"]][kind] = event
        elif kind == "FRAME_SUBMIT":
            submitted.setdefault(event["revision"], event)

    counts = dict(requested=len(requests), skipped=skipped, missed=0, unsubmitted=0,
                  outside_trace=0, incomplete=0, attributable=0, queue_could_cover_lateness=0,
                  deadline_crossed_after_render=0)
    paths = []
    for revision, request in requests.items():
        deadline = request["planned_ns"] + period
        submit = submitted.get(revision)
        if submit and submit["timestamp_ns"] <= deadline:
            continue
        counts["missed"] += 1
        if not submit:
            counts["unsubmitted"] += 1
            continue
        stop = submit["timestamp_ns"]
        if stop > upper:
            counts["outside_trace"] += 1
            continue
        key = submit["thread_key"]
        frame = frame_events[submit["frame_id"]]
        sync, render = frame.get("SYNC_CONSUME"), frame.get("RENDER_END")
        start = published.get(revision)
        if (start is None or not sync or not render or sync["revision"] != revision or
                not (sync["thread_key"] == render["thread_key"] == key) or
                not request["timestamp_ns"] <= start <= sync["timestamp_ns"] <= render["timestamp_ns"] <= stop):
            counts["incomplete"] += 1
            continue
        cut = render["timestamp_ns"]
        before, after = split(intervals.get(key, ()), start, cut), split(intervals.get(key, ()), cut, stop)
        if before["unknown"] or after["unknown"]:
            counts["incomplete"] += 1
            continue
        # 删除排队时间是假设的理想上界，不代表短时优先级真能消除这些区间。
        queue = before["runnable"] + after["runnable"]
        candidate = queue >= stop - deadline
        counts["attributable"] += 1
        counts["queue_could_cover_lateness"] += candidate
        counts["deadline_crossed_after_render"] += cut <= deadline
        paths.append(dict(revision=revision, late_ns=stop - deadline, before_render_end=before,
                          render_end_to_submit=after, queue_could_cover_lateness=candidate))
    return counts, paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--demo-bin", type=Path, required=True)
    parser.add_argument("--swap-probe", type=Path)
    parser.add_argument("--diagnostic-waking", action="store_true")
    args = parser.parse_args()
    if 摘要(args.demo_bin) != DEMO_SHA:
        parser.error("demo 与冻结 U2 矩阵不一致")
    output = args.output.resolve()
    output.mkdir(parents=True)
    record = dict(scene=SCENE, profile="u2", demo_sha256=DEMO_SHA, status="running", runs=[])
    if args.diagnostic_waking:
        record["diagnostic_waking"] = True
    demo = args.demo_bin.resolve()
    if args.swap_probe:
        record["swap_probe_sha256"] = 摘要(args.swap_probe)
        demo = swap_wrapper(output, demo, args.swap_probe)

    def save():
        (output / "probe.json").write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    display = None
    save()
    try:
        display = 启动显示(output)
        运行([sys.executable, "-m", "tools.verify_boot_setup", "--manifest", str(ROOT / "configs/boot-setup-manifest.json"),
             "--setup-id", "S3-frame-rtg", "--output", str(output / "boot.json")])
        for index in range(1, REPETITIONS + 1):
            config = scene_config(SCENE)
            config["run_id"] = f"{SCENE}-u2-trace-{index:02}"
            config["capture"]["scheduler"] = True
            config_file = output / (config["run_id"] + ".json")
            config_file.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
            run = Path(运行([sys.executable, "-m", "runner", "--config", str(config_file), "--output-root", str(output / "runs"),
                           "--demo-bin", str(demo), "--demo-arg=--rtg-profile", "--demo-arg=u2",
                           "--collector-sudo", *(["--diagnostic-waking"] if args.diagnostic_waking else [])]).splitlines()[-1])
            evidence = validate_hints(run, "u2")
            parsed = {}
            if errors := validate_run(run, parsed=parsed):
                raise ValueError("；".join(errors[:10]))
            audit_parsed(run, parsed)
            alignment = verify_parsed_alignment(run, parsed)["alignment"]
            doc, events = parsed["documents"], parsed["records"]
            meta, config = doc["metadata"], doc["config"]
            if meta["environment"]["render_loop"] != "threaded":
                raise ValueError("本探针要求 GUI 和 Render 独立线程")
            meta["clock"]["alignment"] = alignment
            measure = config["measurement"]
            lower = measure["start_at_ns"] + measure["warmup_ns"]
            upper = lower + measure["duration_ns"]
            _, timeline, issue = scheduler_metrics(events["sched_events.csv"], meta, lower, upper, config, doc["status"]["lost_events"])
            if not timeline:
                raise ValueError(f"没有可用的对时调度区间：{issue}")
            intervals = defaultdict(list)
            for key, a, b, state, _ in timeline:
                intervals[key].append((a, b, state))
            counts, paths = render_paths(events["app_events.csv"], intervals, lower, upper, config["workload"]["update_period_ns"])
            if counts["requested"] + counts["skipped"] != 30:
                raise ValueError("T6 采样槽未闭合")
            record["runs"].append(dict(path=str(run.relative_to(output)), rtg=evidence, alignment=alignment, counts=counts, paths=paths))
            save()
            print(f"{index}: {counts}", flush=True)
        record["status"] = "completed"
    except Exception as exc:
        record.update(status="failed", error=str(exc))
        raise
    finally:
        停止显示(display)
        save()


if __name__ == "__main__":
    main()
