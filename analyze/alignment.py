"""离线核验同一轮采集的跨 CPU 时钟标记。"""

import argparse
import json
import sys
import tempfile
from pathlib import Path

from collector.markers import MARKER_NAME
from tools.validate_run import _read_json, validate_run

MAX_NS = (1 << 63) - 1
MAX_UNCERTAINTY_NS = 100_000


def checked_int(value, label, minimum=0):
    if type(value) is not int or not minimum <= value <= MAX_NS:
        raise ValueError(f"{label} 必须是有效的整数")
    return value


def marker_intervals(markers, cpus, pid):
    if not isinstance(markers, list):
        raise ValueError("sidecar 的 markers 必须是数组")
    observed = {}
    tokens = set()
    for marker in markers:
        if not isinstance(marker, dict):
            raise ValueError("marker 必须是对象")
        token = marker.get("token")
        if not isinstance(token, str) or not token or token in tokens:
            raise ValueError("marker token 为空或重复")
        tokens.add(token)
        cpu = checked_int(marker.get("requested_cpu"), "marker CPU")
        phase = marker.get("phase")
        if cpu not in cpus or phase not in ("start", "stop"):
            raise ValueError(f"{token} 的 CPU 或阶段不符合配置")
        key = (cpu, phase)
        if key in observed:
            raise ValueError(f"CPU {cpu} 有重复的 {phase} marker")
        before = checked_int(marker.get("mono_before_ns"), f"{token} 写入前时刻")
        after = checked_int(marker.get("mono_after_ns"), f"{token} 写入后时刻")
        if after < before:
            raise ValueError(f"{token} 写入时刻倒序")
        entries = marker.get("observations")
        if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
            raise ValueError(f"{token} 必须恰有一条内核观测")
        entry = entries[0]
        if (checked_int(entry.get("cpu"), "观测 CPU") != cpu or
                checked_int(entry.get("pid"), "观测 PID", 1) != pid):
            raise ValueError(f"{token} 的观测 CPU 或 PID 与采集器标记不符")
        trace_ns = checked_int(entry.get("trace_ns"), f"{token} 内核时间")
        observed[key] = (before, after, trace_ns)
    for cpu in sorted(cpus):
        for phase in ("start", "stop"):
            if (cpu, phase) not in observed:
                raise ValueError(f"CPU {cpu} 缺少 {phase} marker")
    return observed


def check_collector(lifecycle, pid, clock):
    collector = [row for row in lifecycle if row["module"] == "collector"]
    if not collector:
        # S0 允许没有 lifecycle.jsonl，此时 PID 取自采集器自己的 sidecar。
        return
    done = [row for row in collector if row["event"] == "done"]
    if (len(done) != 1 or any(row["pid"] != pid or row["event"] == "error" for row in collector)):
        raise ValueError("collector lifecycle 的 PID 或结束状态与 sidecar 不一致")
    details = done[0]["details"]
    if type(details.get("lost_events")) is not int or details["lost_events"] != 0:
        raise ValueError("collector done 未确认零调度丢失")
    if details.get("clock_marker_path") != MARKER_NAME or details.get("issues") != []:
        raise ValueError("collector done 未确认无问题的时钟证据")
    reported_clock = details.get("clock")
    if not isinstance(reported_clock, dict) or reported_clock.get("trace_clock") != clock:
        raise ValueError("collector done 的 trace_clock 与 sidecar 不一致")


def alignment_from_evidence(parsed, evidence):
    documents = parsed["documents"]
    config, status, metadata = (documents[name] for name in ("config", "status", "metadata"))
    clock = metadata["clock"]
    if not isinstance(evidence, dict) or any(evidence.get(key) != config[key] for key in ("schema_version", "run_id")):
        raise ValueError("时钟 sidecar 的 schema_version 或 run_id 与本轮不一致")
    if (clock["trace_clock"] is None or evidence.get("trace_clock") != clock["trace_clock"] or
            evidence.get("app_clock") != clock["app_clock"] or evidence.get("state") != "unverified"):
        raise ValueError("时钟 sidecar 与 metadata 的时钟或证据状态不一致")
    if evidence.get("issues") != []:
        raise ValueError(f"时钟 sidecar 未确认标记无问题：{evidence.get('issues')!r}")
    pid = checked_int(evidence.get("collector_pid"), "collector PID", 1)
    check_collector(parsed["lifecycle"], pid, clock["trace_clock"])

    cpus = set(config["execution"]["cpus"])
    markers = marker_intervals(evidence.get("markers"), cpus, pid)
    measurement = config["measurement"]
    sample_start = measurement["start_at_ns"] + measurement["warmup_ns"]
    sample_end = checked_int(sample_start + measurement["duration_ns"], "采样窗口终点")
    starts, stops = [], []
    for cpu in sorted(cpus):
        _, start_after, start_trace = markers[cpu, "start"]
        stop_before, _, stop_trace = markers[cpu, "stop"]
        if not (start_after <= sample_start < sample_end <= stop_before and start_trace < stop_trace):
            raise ValueError(f"CPU {cpu} 的 start/stop marker 未包围采样窗口")
        starts.append(start_trace)
        stops.append(stop_trace)

    offset_min = max(before - trace_ns for before, _, trace_ns in markers.values())
    offset_max = min(after - trace_ns for _, after, trace_ns in markers.values())
    if offset_min > offset_max:
        raise ValueError("所有 marker 的共同偏移区间为空")
    offset = (offset_min + offset_max) // 2
    uncertainty = offset_max - offset
    if uncertainty > MAX_UNCERTAINTY_NS:
        raise ValueError(f"最大时钟不确定性 {uncertainty} ns 超过 {MAX_UNCERTAINTY_NS} ns")

    # 按元数据中对称的不确定度检查窗口，区间外事件仍保留。
    lower, upper = max(starts), min(stops)
    if lower + offset + uncertainty > sample_start or upper + offset - uncertainty < sample_end:
        raise ValueError("共同 trace 区间无法在完整偏移范围内包围采样窗口")
    return dict(state="verified", offset_ns=offset, uncertainty_ns=uncertainty,
                valid_from_trace_ns=lower, valid_to_trace_ns=upper, evidence=MARKER_NAME), [offset_min, offset_max]


def verify_alignment(run_dir, *, write=False):
    """返回本轮核验报告。明确要求写入时才原子替换 metadata.json。"""
    run_dir = Path(run_dir)
    parsed = {}
    errors = validate_run(run_dir, parsed=parsed)
    if errors:
        raise ValueError("运行目录不符合契约：\n" + "\n".join(errors[:25]))
    return verify_parsed_alignment(run_dir, parsed, write=write)


def verify_parsed_alignment(run_dir, parsed, *, write=False):
    """核对通过契约校验的同一份解析数据。"""
    config, status = (parsed["documents"][name] for name in ("config", "status"))
    if status["state"] != "completed" or not config["capture"]["scheduler"]:
        raise ValueError("时钟核验需要完成且开启调度采集的运行")
    rows = parsed["records"]["sched_events.csv"]
    if any(value != 0 for value in status["lost_events"].values()) or any(row["event"] == "loss" for row in rows):
        raise ValueError("时钟核验需要全局已确认零丢失")
    evidence_path = run_dir / MARKER_NAME
    if not evidence_path.resolve().is_relative_to(run_dir.resolve()):
        raise ValueError("时钟 sidecar 必须位于该运行目录内")
    alignment, offsets = alignment_from_evidence(parsed, _read_json(evidence_path))
    report = dict(run_id=config["run_id"], alignment=alignment, offset_interval_ns=offsets,
                  can_write=True, issues=[], written=False)
    if write:
        metadata = parsed["documents"]["metadata"]
        metadata["clock"]["alignment"] = alignment
        with tempfile.NamedTemporaryFile(mode="w", dir=run_dir, encoding="utf-8", delete=False) as stream:
            temporary = Path(stream.name)
            try:
                json.dump(metadata, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.close()
                temporary.replace(run_dir / "metadata.json")
            finally:
                temporary.unlink(missing_ok=True)
        report["written"] = True
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--write", action="store_true", help="核验通过后写入 metadata.json")
    args = parser.parse_args(argv)
    try:
        report = verify_alignment(args.run_dir, write=args.write)
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
