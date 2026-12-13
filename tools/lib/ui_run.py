"""三组 Frame RTG 实验共用的 UI 运行验收和计划到提交时延。"""

import csv
import json

from analyze.main import quantile


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def helper_values(run):
    with (run / "frame_helper.csv").open(encoding="utf-8", newline="") as stream:
        return {int(row["update_id"]): int(row["value"]) for row in csv.DictReader(stream)}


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


def validate_hints(run, arm, *, extra_joined=0):
    """核对 Vanilla 无 RTG 操作，以及 Frame RTG 组的实际成员关系。"""
    with (run / "lifecycle.jsonl").open(encoding="utf-8") as stream:
        messages = [json.loads(line) for line in stream]
    ready = next(m for m in messages if m["module"] == "demo" and m["event"] == "ready")
    done = next(m["details"] for m in messages if m["module"] == "demo" and m["event"] == "done")
    member = ready["details"]["rtg_membership"]
    hint_file = run / "rtg_hints.csv"
    if arm == "vanilla":
        if member or done["rtg_joined_threads"] or done["rtg_begun_frames"] or hint_file.exists():
            raise ValueError("无提示组出现 RTG 操作")
        return {}
    if arm not in ("frame-rtg", "frame-rtg-deps"):
        raise ValueError(f"不支持非 Frame RTG 实验组：{arm}")
    group = ready["details"]["rtg_group"]
    roles = {role: thread["tid"] for thread in ready["threads"] for role in thread["roles"]}
    if not group or member.keys() != roles.keys() or done["rtg_error"]:
        raise ValueError("缺少实际 RTG 分组证据")
    expected = {role for role in roles if role != "frame_helper"}
    for role, tid in roles.items():
        if (member[role]["tid"], member[role]["group"]) != (tid, group if role in expected else 0):
            raise ValueError(f"RTG 成员不符：{role}")
    if done["rtg_joined_threads"] != len({roles[role] for role in expected}) + extra_joined:
        raise ValueError("RTG 成员数不符")
    if hint_file.exists() and read_csv(hint_file):
        raise ValueError("Frame RTG 组不应产生逐帧提示")
    if done["rtg_begun_frames"] or done["rtg_ended_frames"]:
        raise ValueError("Frame RTG 组不应产生逐帧提示")
    return {"membership": member, "end_reasons": {}}
