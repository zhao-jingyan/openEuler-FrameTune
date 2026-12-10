"""用线程生命周期与已验证时钟重建逐线程调度区间。"""

from collections import defaultdict


PREV_STATE = {"runnable": "runnable", "blocked": "blocked", "exited": "unknown", "unknown": "unknown"}


def segments(rows, thread, lower, upper, offset, trace_lower):
    tid = thread["tid"]
    cursor = max(thread["registered_ns"], trace_lower + offset)
    state, cpu = "unknown", None
    key = thread["thread_key"]
    output = []

    def emit(until, known):
        start = max(cursor, lower)
        if start < until:
            output.append((key, start, until, state if known else "unknown", cpu if known else None))

    for row in rows:
        ts = row["timestamp_ns"] + offset
        if ts < cursor or ts >= upper:
            continue
        event = row["event"]
        if event == "switch" and row["tid"] == tid:
            # 无切入证据或 CPU 不一致时，不把此前区间记为精确运行。
            known = state == "running" and cpu == row["cpu"]
            next_state = PREV_STATE[row["prev_state"]]
            next_cpu = row["cpu"] if next_state == "runnable" else None
        elif event == "switch" and row["other_tid"] == tid:
            known = state not in ("blocked", "running")
            next_state, next_cpu = "running", row["cpu"]
        elif event in ("wakeup", "wakeup_new") and row["tid"] == tid:
            # 重复唤醒不应重置已开始的可运行等待；运行中的唤醒也不切换状态。
            if state in ("running", "runnable"):
                continue
            known, next_state, next_cpu = True, "runnable", row["target_cpu"]
        elif event == "migrate" and row["tid"] == tid and state == "runnable":
            known, next_state, next_cpu = True, state, row["target_cpu"]
        elif event == "exit" and row["tid"] == tid and state != "running":
            known, next_state, next_cpu = False, "unknown", None
        else:
            continue
        emit(ts, known)
        cursor, state, cpu = ts, next_state, next_cpu
    emit(upper, True)
    return output


def scheduler_metrics(rows, metadata, lower, upper, config, loss):
    if not config["capture"]["scheduler"]:
        return [], [], "scheduler_disabled"
    alignment = metadata["clock"]["alignment"]
    if alignment["state"] != "verified":
        return [], [], "trace_clock_unverified"
    if loss["app"] != 0 or loss["scheduler"] != 0:
        return [], [], "scheduler_or_app_events_lost_or_unknown"
    if not rows:
        return [], [], "no_scheduler_events"
    offset = alignment["offset_ns"]
    trace_lower, trace_upper = alignment["valid_from_trace_ns"], alignment["valid_to_trace_ns"]
    uncertainty = alignment["uncertainty_ns"]
    if lower < trace_lower + offset + uncertainty or upper > trace_upper + offset - uncertainty:
        return [], [], "sample_outside_verified_clock_window"

    by_tid = defaultdict(list)
    tids = {thread["tid"] for thread in metadata["threads"]}
    for row in sorted(rows, key=lambda event: (event["timestamp_ns"], event["seq"])):
        for tid in {row["tid"], row["other_tid"]} & tids:
            by_tid[tid].append(row)

    metrics, timeline = [], []
    for thread in metadata["threads"]:
        start = max(lower, thread["registered_ns"])
        end = min(upper, thread["exited_ns"] if thread["exited_ns"] is not None else upper)
        if start >= end:
            continue
        portions = segments(by_tid[thread["tid"]], thread, start, end, offset, trace_lower)
        times = defaultdict(int)
        for _, a, b, state, _ in portions:
            times[state] += b - a
        precise = bool(portions) and times["unknown"] == 0
        metrics.append(dict(thread_key=thread["thread_key"], coverage_start_ns=start, coverage_end_ns=end,
                            running_ns=times["running"] if precise else None,
                            runnable_wait_ns=times["runnable"] if precise else None,
                            blocked_or_unknown_ns=times["blocked"] if precise else None, precise=precise))
        timeline.extend(portions)
    issue = None if metrics and all(row["precise"] for row in metrics) else "scheduler_thread_intervals_incomplete"
    return metrics, timeline, issue
