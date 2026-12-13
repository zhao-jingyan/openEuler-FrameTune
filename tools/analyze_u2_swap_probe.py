"""把 T6/U2 逐帧交换调用与原生纳秒的调度、唤醒上下文关联。"""

import argparse
from collections import Counter, defaultdict
import csv
from itertools import zip_longest
import json
from pathlib import Path
import re

from analyze.alignment import verify_parsed_alignment
from analyze.revisions import audit_parsed
from analyze.scheduler import scheduler_metrics, segments
from collector.normalize import NATIVE, PRINTED, WAKE, records
from collector.tracefs import NS_NAME, RAW_NAME
from tools.analyze_phase_b_probe import split
from tools.run_phase_a_setup import 摘要
from tools.run_u2_render_probe import DEMO_SHA, REPETITIONS, SCENE
from tools.run_ui_rtg_matrix import validate_hints
from tools.validate_run import validate_run


APIS = {"glXSwapBuffers", "eglSwapBuffers"}
RAW_CONTEXT = re.compile(PRINTED.pattern.replace(".*-", "(.*)-", 1).replace(r"(?:\S+\s+)?", r"(?:(\S+)\s+)?", 1))


def swap_calls(path):
    calls = []
    with path.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != ["begin_ns", "end_ns", "tid", "api"]:
            raise ValueError(f"{path}: swap 记录表头无效")
        for row in reader:
            if None in row or row["api"] not in APIS or any(
                    not (row[key] or "").isascii() or not row[key].isdigit()
                    for key in ("begin_ns", "end_ns", "tid")):
                raise ValueError(f"{path}: swap 记录丢失或无效（第 {reader.line_num} 行）")
            a, b, tid = (int(row[key]) for key in ("begin_ns", "end_ns", "tid"))
            if not 0 < a < b or tid <= 0:
                raise ValueError(f"{path}: swap 时间或 TID 无效")
            calls.append((a, b, tid, row["api"]))
    if len(calls) != len(set(calls)):
        raise ValueError(f"{path}: swap 调用重复")
    return calls


def wake_contexts(run_dir, scheduler, render_tids, waking=None):
    """按采集器的双视图规则核对上下文，再与已验证 CSV 的目标事件核对。"""
    actual = []
    by_end = defaultdict(list)
    markers = defaultdict(list)
    with (run_dir / RAW_NAME).open(encoding="utf-8", errors="replace") as text, \
            (run_dir / NS_NAME).open(encoding="utf-8", errors="replace") as native:
        pairs = zip_longest(records(text, RAW_CONTEXT, markers), records(native, NATIVE, markers))
        for left, right in pairs:
            if left is None or right is None:
                raise ValueError("两份原始轨迹的事件行数不同")
            _, (comm, pid, cpu, flags, sec, usec, name, payload) = left
            _, (native_pid, native_cpu, timestamp, native_event) = right
            pid, cpu, timestamp = int(pid), int(cpu), int(timestamp)
            if (pid != int(native_pid) or cpu != int(native_cpu) or
                    abs(int(sec) * 10**9 + int(usec) * 1000 - timestamp) >= 1000):
                raise ValueError("原始轨迹上下文的 PID、CPU 或时间不一致")
            if name not in ("sched_wakeup", "sched_waking"):
                continue
            target = WAKE.fullmatch(payload)
            if target is None or not re.fullmatch(r"type: [0-9]+", native_event):
                raise ValueError("无法核对原始唤醒事件")
            tid, target_cpu = map(int, target.groups())
            if tid not in render_tids:
                continue
            # sched_wakeup 只保证任务已经被唤醒；IRQ 行首的线程可能只是被打断者。
            kind = ("unknown" if flags is None or len(flags) < 5 else
                    "irq" if flags[2] != "." else "idle" if pid == 0 else "task")
            context = dict(kind=kind, comm=comm.strip(), tid=pid, cpu=cpu, flags=flags)
            if name == "sched_wakeup":
                actual.append((tid, timestamp, cpu, target_cpu))
                by_end[tid, timestamp].append(context)
            elif waking is not None:
                waking[tid].append((timestamp, context))
    expected = [(row["tid"], row["timestamp_ns"], row["cpu"], row["target_cpu"])
                for row in scheduler if row["event"] == "wakeup" and row["tid"] in render_tids]
    if markers or actual != expected:
        raise ValueError("原始唤醒事件与已验证的零丢失调度 CSV 不一致")
    return by_end


def attribute_swap(begin, end, tid, intervals, calls, wakes, alignment, dependency=None):
    overlapping = [call for call in calls if call[0] < end and begin < call[1]]
    if any(call[2] != tid for call in overlapping):
        return {"match": "cross_tid"}
    if not overlapping:
        return {"match": "missing"}
    if len(overlapping) != 1:
        return {"match": "ambiguous"}
    a, b, _, api = overlapping[0]
    if not begin <= a < b <= end:
        return {"match": "outside_frame"}
    timing = split(intervals, a, b)
    if timing["unknown"]:
        return {"match": "incomplete_schedule", "api": api, "begin_ns": a, "end_ns": b}
    offset, margin = alignment["offset_ns"], alignment["uncertainty_ns"]
    blocking = []
    for start, stop, state in intervals:
        if state != "blocked" or not (start < b and a < stop):
            continue
        sources = wakes.get((tid, stop - offset), ()) if a + margin < stop < b - margin else ()
        source = sources[0] if len(sources) == 1 else {"kind": "unknown"}
        episode = dict(overlap_ns=min(b, stop) - max(a, start), end_trace_ns=stop - offset, source=source)
        if dependency is not None:
            episode["dependency"] = dependency(tid, start, stop, a, b)
        blocking.append(episode)
    return dict(match="matched", api=api, begin_ns=a, end_ns=b, timing=timing, blocking=blocking)


def dependency_analysis(scheduler, waking, alignment, render_wakes):
    by_tid = defaultdict(list)
    for row in scheduler:
        for tid in {row["tid"], row["other_tid"]} - {None}:
            by_tid[tid].append(row)
    offset, margin = alignment["offset_ns"], alignment["uncertainty_ns"]
    trace_lower, trace_upper = alignment["valid_from_trace_ns"], alignment["valid_to_trace_ns"]
    timelines = {}

    def inspect(tid, start, stop, call_begin, call_end):
        begin = max(start, call_begin + margin)
        end = min(stop, call_end - margin)
        candidates = [(ts + offset, source) for ts, source in waking.get(tid, ()) if start < ts + offset <= stop]
        if len(candidates) != 1 or len(render_wakes.get((tid, stop - offset), ())) != 1:
            return dict(state="unpaired")
        initiated, source = candidates[0]
        result = dict(state="no_task_context", source=source, waking_trace_ns=initiated - offset,
                      activation_delay_ns=stop - initiated)
        source_tid = source["tid"]
        if source["kind"] != "task" or source_tid == tid:
            return result
        if not begin < initiated <= end:
            result["state"] = "outside_certain_call_window"
            return result
        rows = by_tid[source_tid]
        if any(row["event"] in {"exit", "wakeup_new"} and row["tid"] == source_tid and
               begin <= row["timestamp_ns"] + offset <= initiated for row in rows):
            result["state"] = "ambiguous_tid_lifetime"
            return result
        if source_tid not in timelines:
            # 未登记的 Mesa/Qt 线程从全 CPU 原始调度事件重建；未观察到切入的前缀保留未知。
            lower, upper = trace_lower + offset, trace_upper + offset
            thread = dict(tid=source_tid, thread_key=str(source_tid), registered_ns=lower)
            timelines[source_tid] = [(a, b, state) for _, a, b, state, _ in
                                    segments(rows, thread, lower, upper, offset, trace_lower)]
        timeline = timelines[source_tid]
        running_at_wake = any(a <= initiated < b and state == "running" for a, b, state in timeline)
        times = split(timeline, begin, initiated)
        result.update(state="verified" if running_at_wake and not times["unknown"] else "incomplete_schedule",
                      window_ns=initiated - begin, timing=times)
        return result

    return inspect


def analyze_run(run_dir, diagnostic_waking=False):
    parsed = {}
    if errors := validate_run(run_dir, parsed=parsed):
        raise ValueError("；".join(errors[:10]))
    audit = audit_parsed(run_dir, parsed)
    rtg = validate_hints(run_dir, "u2")
    alignment = verify_parsed_alignment(run_dir, parsed)["alignment"]
    doc, rows = parsed["documents"], parsed["records"]
    meta, cfg = doc["metadata"], doc["config"]
    if meta["environment"]["render_loop"] != "threaded":
        raise ValueError("本探针要求 GUI 和 Render 独立线程")
    meta["clock"]["alignment"] = alignment
    measure = cfg["measurement"]
    lower = measure["start_at_ns"] + measure["warmup_ns"]
    upper = lower + measure["duration_ns"]
    period = cfg["workload"]["update_period_ns"]
    scheduler = rows["sched_events.csv"]
    _, timeline, issue = scheduler_metrics(scheduler, meta, lower, upper, cfg, doc["status"]["lost_events"])
    if not timeline:
        raise ValueError(f"没有可用的对时调度区间：{issue}")
    intervals = defaultdict(list)
    for key, start, stop, state, _ in timeline:
        intervals[key].append((start, stop, state))
    tids = {thread["thread_key"]: thread["tid"] for thread in meta["threads"] if "render" in thread["roles"]}
    calls = swap_calls(run_dir / "swap-api.csv")
    waking = defaultdict(list) if diagnostic_waking else None
    wakes = wake_contexts(run_dir, scheduler, set(tids.values()), waking)
    if diagnostic_waking and not waking:
        raise ValueError("诊断批次缺少 Render 的 sched_waking 原始证据")
    dependency = dependency_analysis(scheduler, waking, alignment, wakes) if diagnostic_waking else None
    requests, submitted, render = {}, {}, {}
    skipped = 0
    for row in rows["app_events.csv"]:
        kind = row["event"]
        if kind == "UPDATE_REQUEST" and lower <= row["planned_ns"] < upper:
            if row["revision"] in requests:
                raise ValueError("采样请求修订重复")
            requests[row["revision"]] = row
        elif kind == "UPDATE_SKIPPED" and lower <= row["planned_ns"] < upper:
            skipped += 1
        elif kind == "RENDER_END":
            render[row["frame_id"]] = row
        elif kind == "FRAME_SUBMIT":
            submitted.setdefault(row["revision"], row)
    if len(requests) + skipped != 30:
        raise ValueError("T6 采样槽未闭合")
    counts = Counter(requested=len(requests), skipped=skipped)
    frames = []
    assigned = set()
    for revision, request in requests.items():
        deadline = request["planned_ns"] + period
        submit = submitted.get(revision)
        if not submit:
            counts["unsubmitted"] += 1
            frames.append(dict(revision=revision, match="unsubmitted"))
            continue
        key, frame_id, end = submit["thread_key"], submit["frame_id"], submit["timestamp_ns"]
        begin = render[frame_id]["timestamp_ns"]
        if deadline < end:
            counts["late_submitted"] += 1
        if not lower <= begin <= end <= upper:
            match = {"match": "outside_sample"}
        else:
            match = attribute_swap(begin, end, tids[key], intervals[key], calls, wakes, alignment, dependency)
            if match["match"] == "matched":
                call_key = (tids[key], match["begin_ns"], match["end_ns"])
                if call_key in assigned:
                    raise ValueError("一个 swap 调用匹配到多个采样帧")
                assigned.add(call_key)
            match["post_render"] = split(intervals[key], begin, end)
        counts[match["match"]] += 1
        frames.append(dict(revision=revision, frame_id=frame_id, tid=tids[key], deadline_ns=deadline,
                           render_end_ns=begin, submit_ns=end, **match))
    return dict(run=run_dir.name, boot_id=meta["environment"]["boot_id"], rtg=rtg, k1=audit,
                alignment=alignment, swap_csv_sha256=摘要(run_dir / "swap-api.csv"), counts=counts, frames=frames)


def summarize_dependencies(runs):
    sources = defaultdict(Counter)
    rounds = []
    for run in runs:
        counts = run["counts"]
        tally = Counter(missed_slots=sum(counts.get(k, 0) for k in ("late_submitted", "unsubmitted", "skipped")),
                        llvmpipe_could_cover=0, all_observed_could_cover=0)
        for frame in run["frames"]:
            if frame["match"] != "matched" or frame["submit_ns"] <= frame["deadline_ns"]:
                continue
            queue = Counter()
            for episode in frame["blocking"]:
                dep = episode["dependency"]
                comm = dep.get("source", {}).get("comm", "unknown")
                source = "llvmpipe" if re.fullmatch(r"llvmpipe-[0-9]+", comm) else comm
                stat = sources[source]
                stat.update(episodes=1, render_blocked_ns=episode["overlap_ns"])
                if dep["state"] == "verified":
                    stat.update(verified_episodes=1, **dep["timing"])
                    queue[source] += dep["timing"]["runnable"]
            late = frame["submit_ns"] - frame["deadline_ns"]
            # 只给同一阻塞窗口的已验证排队记分；理想消除不是收益预测。
            tally["llvmpipe_could_cover"] += queue["llvmpipe"] >= late
            tally["all_observed_could_cover"] += sum(queue.values()) >= late
        tally["lifts_llvmpipe_gate"] = tally["missed_slots"] > 0 and 4 * tally["llvmpipe_could_cover"] >= tally["missed_slots"]
        rounds.append(dict(run=run["run"], **tally))
    return dict(rounds=rounds, sources=sources,
                llvmpipe_rounds_over_gate=sum(row["lifts_llvmpipe_gate"] for row in rounds))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("batch", type=Path)
    args = cli.parse_args()
    batch = args.batch.resolve()
    record = json.loads((batch / "probe.json").read_text())
    if (record.get("status"), record.get("scene"), record.get("profile"), record.get("demo_sha256"),
            len(record["runs"])) != ("completed", SCENE, "u2", DEMO_SHA, REPETITIONS) or not record.get("swap_probe_sha256"):
        cli.error("需要完整的冻结 T6/U2 插桩批次")
    paths = [(batch / run["path"]).resolve() for run in record["runs"]]
    if len(set(paths)) != len(paths) or any(not path.is_relative_to(batch / "runs") for path in paths):
        cli.error("批次内存在重复或无效的运行路径")
    result = dict(probe_sha256=摘要(batch / "probe.json"), swap_probe_sha256=record["swap_probe_sha256"],
                  runs=[analyze_run(path, record.get("diagnostic_waking") is True) for path in paths])
    if len({run["boot_id"] for run in result["runs"]}) != 1:
        cli.error("批次运行的启动身份不一致")
    if record.get("diagnostic_waking") is True:
        result["dependencies"] = summarize_dependencies(result["runs"])
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
