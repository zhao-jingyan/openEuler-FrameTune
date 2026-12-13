"""运行固定的帧依赖对照；先通过入组与提示时序验收，再汇总指标。"""

import argparse
import csv
import json
import sys
from pathlib import Path

from analyze.main import analyze, quantile
from analyze.revisions import audit
from experiments.ui_bench import PAIR_BASES, PAIRED_SCENES, scene_config
from tools.run_phase_a_setup import ROOT, 停止显示, 启动显示, 摘要, 运行
from tools.run_ui_dependency_smoke import helper_values


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def validate_hints(run, profile, *, extra_joined=0):
    with (run / "lifecycle.jsonl").open(encoding="utf-8") as stream:
        messages = [json.loads(line) for line in stream]
    ready = next(m for m in messages if m["module"] == "demo" and m["event"] == "ready")
    done = next(m["details"] for m in messages if m["module"] == "demo" and m["event"] == "done")
    member = ready["details"]["rtg_membership"]
    hint_file = run / "rtg_hints.csv"
    if profile in ("u0", "u1"):
        if member or done["rtg_joined_threads"] or done["rtg_begun_frames"] or hint_file.exists():
            raise ValueError("无提示组出现 RTG 操作")
        return {}
    group = ready["details"]["rtg_group"]
    roles = {role: thread["tid"] for thread in ready["threads"] for role in thread["roles"]}
    if not group or member.keys() != roles.keys() or done["rtg_error"]:
        raise ValueError("缺少实际 RTG 分组证据")
    expected = {role for role in roles if role != "frame_helper" or profile == "u5"}
    for role, tid in roles.items():
        if (member[role]["tid"], member[role]["group"]) != (tid, group if role in expected else 0):
            raise ValueError(f"RTG 成员不符：{role}")
    if done["rtg_joined_threads"] != len({roles[role] for role in expected}) + extra_joined:
        raise ValueError("RTG 成员数不符")
    events = read_csv(run / "app_events.csv")
    requests = {int(e["revision"]): int(e["timestamp_ns"]) for e in events if e["event"] == "UPDATE_REQUEST"}
    commits = {}
    build_end = {int(e["revision"]): int(e["timestamp_ns"]) for e in events if e["event"] == "STAGE_END"}
    for e in events:
        if e["event"] == "FRAME_SUBMIT":
            commits.setdefault(int(e["revision"]), int(e["timestamp_ns"]))
    hints = read_csv(hint_file)
    expected_count = 0 if profile == "u2" else len(requests)
    if not len(hints) == done["rtg_begun_frames"] == done["rtg_ended_frames"] == expected_count:
        raise ValueError("Begin/End 数与实际请求不符")
    previous_end, reason_counts = 0, {}
    for row in hints:
        revision, begin, build, render, submit, end = (int(row[key]) for key in
            ("revision", "begin_ns", "build_ns", "render_ns", "pre_submit_ns", "end_ns"))
        reason = row["end_reason"]
        reason_counts[reason] = reason_counts.get(reason, 0) + 1
        stages = [stamp for stamp in (begin, build, render, submit, end) if stamp]
        if (reason not in ("submit", "superseded", "drain") or revision not in requests or
                not max(previous_end, requests[revision]) <= begin <= build_end[revision] or
                end < begin or stages != sorted(stages)):
            raise ValueError(f"修订 {revision} 的 RTG 生命周期无效")
        if (profile == "u3" and (build or render or submit) or
                profile in ("u4", "u5") and (not begin <= build <= build_end[revision] or
                                               (submit and not render))):
            raise ValueError(f"修订 {revision} 的阶段提示不符")
        if reason == "submit" and (revision not in commits or not begin <= commits[revision] <= end or
                                   profile in ("u4", "u5") and not 0 < submit <= commits[revision]):
            raise ValueError(f"修订 {revision} 未在同帧提交前收到 -13 裕量")
        previous_end = end
    if hints and [int(row["revision"]) for row in hints] != list(requests):
        raise ValueError("RTG 记录的修订与实际请求不一一对应")
    return {"membership": member, "end_reasons": reason_counts}


def planned_submit_metrics(run, config):
    measure = config["measurement"]
    start = measure["start_at_ns"] + measure["warmup_ns"]
    end = start + measure["duration_ns"]
    requests, latencies = {}, []
    for event in read_csv(run / "app_events.csv"):
        if event["event"] == "UPDATE_REQUEST" and start <= int(event["planned_ns"]) < end:
            requests[event["revision"]] = int(event["planned_ns"])
        elif event["event"] == "FRAME_SUBMIT" and event["revision"] in requests:
            latencies.append(int(event["timestamp_ns"]) - requests.pop(event["revision"]))
    return {"plan_to_submit_p50_ns": quantile(latencies, 50), "plan_to_submit_p95_ns": quantile(latencies, 95)}


def order(suite, repetition):
    if suite == "screen":
        return [("T3-helper-required", profile) for profile in ("u1", "u2", "u3", "u4", "u5")]
    if suite == "vanilla":
        return [(scene, "u0") for scene in PAIRED_SCENES]
    cells = [(scene, profile) for key in PAIR_BASES
             for scene in (f"{key}-helper-detached", f"{key}-helper-required")
             for profile in (("u1", "u2", "u3", "u4", "u5") if scene.endswith("required") else ("u1", "u2", "u3", "u4"))]
    # 交替整块顺序，避免同一策略总在配对中先运行。
    return cells if repetition % 2 == 0 else list(reversed(cells))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("screen", "vanilla", "full"), default="screen")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--demo-bin", type=Path, required=True)
    parser.add_argument("--source-bundle", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    setup = "S0-matched" if args.suite == "vanilla" else "S3-frame-rtg"
    repetitions = 1 if args.suite == "screen" else 9
    record = {"suite": args.suite, "setup": setup, "repetitions": repetitions, "status": "running",
              "source_revision": args.source_revision, "source_bundle_sha256": 摘要(args.source_bundle),
              "demo_sha256": 摘要(args.demo_bin), "runs": []}

    def save():
        target = output / "matrix.json"
        tmp = output / ".matrix.json.tmp"
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(target)

    display, reference = None, {}
    save()
    try:
        display = 启动显示(output)
        for tool, extra in (("verify_boot_setup", ["--manifest", str(ROOT / "configs/boot-setup-manifest.json"),
                                                    "--setup-id", setup]), ("probe_environment", [])):
            运行([sys.executable, str(ROOT / f"tools/{tool}.py"), *extra, "--output", str(output / f"{tool}.json")])
        for repetition in range(repetitions):
            for scene, profile in order(args.suite, repetition):
                label = f"{scene}-{profile}-{repetition + 1:02}"
                config = scene_config(scene)
                config["run_id"] = label
                config_file = output / f"{label}.json"
                config_file.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                command = [sys.executable, "-m", "runner", "--config", str(config_file),
                           "--output-root", str(output / "runs"), "--demo-bin", str(args.demo_bin.resolve())]
                if profile not in ("u0", "u1"):
                    command.extend(("--demo-arg=--rtg-profile", f"--demo-arg={profile}"))
                run = Path(运行(command).splitlines()[-1])
                revision = audit(run, record=True)
                evidence = validate_hints(run, profile)
                summary = analyze(run)
                metrics = summary["metrics"]
                planned, requested, skipped = (metrics[f"update_{key}_count"] for key in ("planned", "requested", "skipped"))
                if (not summary["eligibility"]["performance_comparison"] or requested == 0 or
                        planned != (30 if scene.startswith("T6-") else 180) or planned != requested + skipped):
                    raise ValueError(f"{label}：指标或采样槽不符合冻结口径")
                values = reference.setdefault(scene.split("-", 1)[0], {})
                for slot, value in helper_values(run).items():
                    if values.setdefault(slot, value) != value:
                        raise ValueError(f"{label}：同一计划槽的辅助计算结果不同")
                metrics.update(planned_submit_metrics(run, json.loads((run / "config.json").read_text())))
                record["runs"].append({"scene": scene, "profile": profile, "repetition": repetition + 1,
                                       "path": str(run.relative_to(output)), "config_sha256": 摘要(config_file),
                                       "revision_audit": revision, "rtg": evidence, "metrics": metrics})
                save()
                print(f"{label}: {metrics['frame_deadline_miss_count']}/{requested} miss；{skipped} 跳过", flush=True)
        record["status"] = "completed"
    except Exception as error:
        record.update(status="failed", failure=str(error))
        raise
    finally:
        停止显示(display)
        save()
    print(output / "matrix.json")


if __name__ == "__main__":
    main()
