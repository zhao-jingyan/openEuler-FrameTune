"""K1：核对应用采样中每次回报提交的修订与实际绘制回调。"""

import argparse
from collections import defaultdict
import json
import os
from pathlib import Path
import sys
import tempfile

from tools.validate_run import validate_run


FRAME_ORDER = ("FRAME_BEGIN", "SYNC_CONSUME", "RENDER_BEGIN", "RENDER_END", "FRAME_SUBMIT")


def audit(run_dir, *, record=False):
    data = {}
    errors = validate_run(run_dir, parsed=data, include_summary=False)
    if errors:
        raise ValueError("；".join(errors[:10]))
    return audit_parsed(run_dir, data, record=record)


def audit_parsed(run_dir, data, *, record=False):
    """逐帧核对通过契约校验的同一份解析数据。"""
    config, status = (data["documents"][name] for name in ("config", "status"))
    if status["state"] != "completed" or status["lost_events"]["app"] != 0:
        raise ValueError("K1 需要已完成且无应用事件丢失的运行")

    frames, finished, requests = defaultdict(list), defaultdict(list), {}
    for row in data["records"]["app_events.csv"]:
        kind = row["event"]
        if kind in FRAME_ORDER:
            frames[row["frame_id"]].append(row)
        elif kind == "STAGE_END":
            finished[row["revision"]].append(row["timestamp_ns"])
        elif kind == "UPDATE_REQUEST":
            requests[row["revision"]] = row

    accepted, consumed = set(), set()
    submissions = 0
    by_thread = {t["thread_key"]: t["roles"] for t in data["documents"]["metadata"]["threads"]}
    for frame_id, rows in frames.items():
        consumed.update(row["revision"] for row in rows if row["event"] == "SYNC_CONSUME")
        if not any(row["event"] == "FRAME_SUBMIT" for row in rows):
            continue
        if tuple(row["event"] for row in rows) != FRAME_ORDER:
            raise ValueError(f"帧 {frame_id}：提交缺少唯一的同帧绘制与渲染证据，或事件次序不符")
        frame, paint, _, _, submit = rows
        key = frame["thread_key"]
        if "render" not in by_thread[key] or any(row["thread_key"] != key for row in rows):
            raise ValueError(f"帧 {frame_id}：帧回调不属于同一个已登记的渲染线程")
        revision = paint["revision"]
        if submit["revision"] != revision:
            raise ValueError(f"帧 {frame_id}：提交修订 {submit['revision']} 与绘制修订 {revision} 不一致")
        if revision not in requests or not any(requests[revision]["timestamp_ns"] <= t <= paint["timestamp_ns"]
                                               for t in finished[revision]):
            raise ValueError(f"帧 {frame_id}：找不到绘制前已经完成的场景修订 {revision}")
        submissions += 1
        accepted.add(revision)
    if not submissions:
        raise ValueError("没有可核对的帧提交")
    pending = requests.keys() - accepted
    coalesced = {revision for revision in pending - consumed if revision < max(consumed, default=0)}
    if record:
        record_verification(run_dir, data["documents"]["metadata"], submissions)
    return {"run_id": config["run_id"], "data_origin": config["data_origin"],
            "scope": "qt_paint_to_frame_swapped", "frames_checked": submissions,
            "revisions_submitted": len(accepted), "revisions_requested": len(requests),
            "revisions_coalesced": len(coalesced), "revisions_unsubmitted": len(pending - coalesced)}


def record_verification(run_dir, metadata, submissions):
    metadata["revision_submission"] = {
        "state": "verified",
        "evidence": f"app_events.csv: K1 逐帧核对 Qt paint 与 frameSwapped，共 {submissions} 次提交",
    }
    with tempfile.NamedTemporaryFile(mode="w", dir=run_dir, encoding="utf-8", delete=False) as handle:
        try:
            json.dump(metadata, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.replace(handle.name, run_dir / "metadata.json")
        finally:
            Path(handle.name).unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--record", action="store_true", help="核对通过后写入 metadata 的修订验证状态")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(audit(args.run_dir, record=args.record), ensure_ascii=False, indent=2))
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main())
