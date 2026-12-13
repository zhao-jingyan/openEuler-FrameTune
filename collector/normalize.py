"""对照冻结轨迹的两种渲染，按内核合并顺序导出原生纳秒。"""

import csv
import re
from collections import Counter, defaultdict
from itertools import zip_longest

from .tracefs import CSV_NAME, DIAGNOSTIC_WAKING, EVENTS, NS_NAME, RAW_NAME, atomic_output

MAX_INT = (1 << 63) - 1
PRINTED = re.compile(r"^\s*.*-([0-9]+)\s+(?:\([^)]*\)\s+)?\[([0-9]+)\]\s+"
                     r"(?:\S+\s+)?([0-9]+)\.([0-9]{6}):\s+([^:\s]+):\s*(.*)$")
NATIVE = re.compile(r"^\s*([0-9]+)\s+([0-9]+)\s+([0-9]+)\s+(.*)$")
LOST = re.compile(r"^\s*CPU:([0-9]+)\s+\[LOST(?: ([0-9]+))? EVENTS\]\s*$")
WAKE = re.compile(r"comm=.* pid=([0-9]+) prio=-?[0-9]+ (?:success=1 )?target_cpu=([0-9]+)")
SWITCH = re.compile(r"prev_comm=.* prev_pid=([0-9]+) prev_prio=-?[0-9]+ prev_state=(\S+) "
                    r"==> next_comm=.* next_pid=([0-9]+) next_prio=-?[0-9]+")
MIGRATE = re.compile(r"comm=.* pid=([0-9]+) prio=-?[0-9]+ orig_cpu=[0-9]+ dest_cpu=([0-9]+)")
EXIT = re.compile(r"comm=.* pid=([0-9]+) prio=-?[0-9]+(?: .*)?")


class TraceFormatError(ValueError):
    pass


def integer(text):
    value = int(text)
    if not 0 <= value <= MAX_INT:
        raise TraceFormatError("整数超出契约范围")
    return value


def state(raw):
    if raw in {"R", "R+"}:
        return "runnable"
    if raw in {"S", "D", "T", "t", "P", "I"}:
        return "blocked"
    if raw in {"X", "Z"}:
        return "exited"
    return "unknown"


def payload(event, text):
    pattern = {"wakeup": WAKE, "wakeup_new": WAKE, "switch": SWITCH, "migrate": MIGRATE, "exit": EXIT}[event]
    match = pattern.fullmatch(text)
    if match is None:
        raise TraceFormatError(f"无法解析 {event} 的字段")
    fields = match.groups()
    if event == "switch":
        return {"tid": integer(fields[0]), "other_tid": integer(fields[2]), "prev_state": state(fields[1])}
    row = {"tid": integer(fields[0])}
    if len(fields) == 2:
        row["target_cpu"] = integer(fields[1])
    return row


def records(stream, pattern, markers):
    for index, text in enumerate(stream, 1):
        line = text.rstrip("\n")
        event = pattern.fullmatch(line)
        if event is not None and text.endswith("\n"):
            yield index, event.groups()
        elif (loss := LOST.fullmatch(line)) is not None and text.endswith("\n"):
            cpu = integer(loss[1])
            markers[cpu].append(None if loss[2] is None else integer(loss[2]))
        elif line.strip() and not line.lstrip().startswith("#"):
            raise TraceFormatError(f"{stream.name}:{index} 轨迹行无法识别或未写完整")


def export(run_dir, columns, base, event_ids, stats, issues, clock_markers=()):
    by_token = {marker["token"]: marker for marker in clock_markers}
    seen = Counter()
    # LOST 标记只用于双视图核对；已知覆盖量以下面的内核计数为准。
    printed_markers, native_markers = defaultdict(list), defaultdict(list)
    counts = {cpu: values["overrun"] + values["dropped events"] for cpu, values in stats.items()}
    remaining = {cpu: count for cpu, count in counts.items() if 0 < count <= MAX_INT}
    total = sum(counts.values())
    if total > MAX_INT:
        issues.append("ring buffer 丢失量超出契约整数范围")
    previous_ns = 0
    seq = 0
    malformed = None
    with atomic_output(run_dir / CSV_NAME, "w") as output:
        writer = csv.DictWriter(output, columns, lineterminator="\n")
        writer.writeheader()

        def emit(timestamp, cpu, event, **fields):
            nonlocal seq
            seq += 1
            writer.writerow(dict(base, seq=seq, timestamp_ns=timestamp, cpu=cpu, event=event, **fields))

        try:
            # 线程名允许非 UTF-8；原始文件按字节保留，归一化只读结构化字段。
            with (run_dir / RAW_NAME).open(encoding="utf-8", errors="replace") as pretty, \
                    (run_dir / NS_NAME).open(encoding="utf-8", errors="replace") as native:
                pairs = zip_longest(records(pretty, PRINTED, printed_markers), records(native, NATIVE, native_markers))
                for left, right in pairs:
                    if left is None or right is None:
                        raise TraceFormatError("两份冻结轨迹的事件行数不同")
                    line, (pid, cpu, sec, usec, name, text) = left
                    _, (native_pid, native_cpu, ns, raw) = right
                    cpu, timestamp = integer(cpu), integer(ns)
                    shown = int(sec) * 1_000_000_000 + int(usec) * 1_000
                    if int(pid) != int(native_pid) or cpu != integer(native_cpu) or abs(shown - timestamp) >= 1_000:
                        raise TraceFormatError(f"第 {line} 行的 CPU、PID 或时间戳未通过双视图核对")
                    if timestamp < previous_ns:
                        raise TraceFormatError(f"第 {line} 行的原生 trace 时间戳倒退")
                    previous_ns = timestamp
                    if (name == "tracing_mark_write" or text in by_token) and re.fullmatch(
                            r"# [0-9a-fA-F]+ " + re.escape(text), raw):
                        if text in by_token:
                            by_token[text]["observations"].append({"trace_ns": timestamp, "cpu": cpu, "pid": int(pid)})
                        normalized = None
                    elif name in event_ids and raw == f"type: {event_ids[name]}":
                        # 诊断事件保留在两份原始轨迹中，不改变正式调度 CSV 契约。
                        if name == DIAGNOSTIC_WAKING:
                            payload("wakeup", text)
                            normalized = None
                        else:
                            normalized = EVENTS[name]
                    else:
                        raise TraceFormatError(f"第 {line} 行的事件类型无法核对：{name}")
                    seen[cpu] += 1
                    # 覆盖量来自停采计数，使用本 CPU 首个尚存事件的时间作为位置提示。
                    if cpu in remaining:
                        emit(timestamp, cpu, "loss", dropped_count=remaining.pop(cpu))
                    if normalized is not None:
                        emit(timestamp, cpu, normalized, **payload(normalized, text))
        except (TraceFormatError, OSError) as exc:
            # 发生歧义后不再尝试重新对齐；保留已经确认的前缀与原始文件。
            malformed = str(exc)
            issues.append(malformed)

    for cpu in sorted(set(stats) | set(seen) | set(printed_markers) | set(native_markers)):
        counters = stats.get(cpu)
        pretty, native = printed_markers[cpu], native_markers[cpu]
        if counters is None or counters["entries"] != seen[cpu] or counters["read events"]:
            issues.append(f"CPU {cpu} 的停采计数与非消费式导出不一致")
        if counters and counters["commit overrun"]:
            issues.append(f"CPU {cpu} 有 commit overrun，无法确认确切丢失量")
        if (pretty != native or None in pretty or None in native or
                sum(count for count in pretty if count is not None) > counts.get(cpu, 0)):
            issues.append(f"CPU {cpu} 的 LOST 标记无法与计数核对")
    return (total if not issues else None), malformed
