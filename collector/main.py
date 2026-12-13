"""通过 runner 的 JSONL 协议控制 Linux 上的调度采集。"""

import argparse
import json
import os
import re
import select
import signal
import sys
import time
from contextlib import contextmanager
from pathlib import Path

from .markers import MARKER_NAME, sweep, write_evidence
from .normalize import export
from .tracefs import CSV_NAME, NS_NAME, RAW_NAME, TraceInstance, pick_root

VERSION = "1.0.0"
MAX_COMMAND_BYTES = 4096


class WorkerError(Exception):
    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


def now_ns():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def validate(value, kind, schema):
    from tools.validate_run import _check_schema

    errors = []
    _check_schema(value, kind, schema, kind, errors)
    if errors:
        raise WorkerError("；".join(errors), 2)


def check_signal(interrupted):
    if signum := interrupted():
        raise WorkerError(f"收到信号 {signum}", 128 + signum)


@contextmanager
def interrupt_wakeup():
    received = None
    read_fd, write_fd = os.pipe()
    os.set_blocking(write_fd, False)
    previous_fd = signal.set_wakeup_fd(write_fd, warn_on_full_buffer=False)

    def on_signal(signum, _frame):
        nonlocal received
        if received is None:
            received = signum

    handlers = {sig: signal.signal(sig, on_signal) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield lambda: received, read_fd
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        signal.set_wakeup_fd(previous_fd)
        os.close(write_fd)
        os.close(read_fd)


def commands(fd, config, schema, interrupted, wake_fd):
    from tools.validate_run import _reject_constant, _unique_object

    pending = bytearray()
    while True:
        check_signal(interrupted)
        if b"\n" not in pending:
            ready, _, _ = select.select([fd, wake_fd], [], [])
            check_signal(interrupted)
            if wake_fd in ready:
                os.read(wake_fd, MAX_COMMAND_BYTES)
            if fd not in ready:
                continue
            chunk = os.read(fd, MAX_COMMAND_BYTES)
            check_signal(interrupted)
            if not chunk:
                reason = "stdin 在命令行结束前关闭" if pending else "stdin 在显式 stop 前关闭"
                raise WorkerError(reason, 5)
            pending.extend(chunk)
        line, separator, rest = pending.partition(b"\n")
        if len(line) > MAX_COMMAND_BYTES:
            raise WorkerError("控制命令超过长度限制", 2)
        if not separator:
            continue
        pending = rest
        try:
            message = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_object,
                                 parse_constant=_reject_constant)
        except ValueError as exc:
            raise WorkerError(f"无法读取控制命令：{exc}", 2) from exc
        validate(message, "command", schema)
        if message["run_id"] != config["run_id"]:
            raise WorkerError("控制命令的 run_id 与配置不一致", 2)
        yield message


def verify_start(run_dir, config, start_at, schema):
    from tools.validate_run import _read_json

    original = config["measurement"]["start_at_ns"]
    expected = dict(config, measurement=dict(config["measurement"], start_at_ns=start_at))
    try:
        frozen = _read_json(run_dir / "config.json")
    except (OSError, ValueError) as exc:
        raise WorkerError(f"无法读取最终配置：{exc}", 2) from exc
    validate(frozen, "config", schema)
    if original not in (None, start_at) or frozen != expected:
        raise WorkerError("start 命令与冻结配置不一致，或起点以外的配置已改变", 2)
    if now_ns() >= start_at:
        raise WorkerError("已错过共同 start_at_ns", 2)


def emit(base, event, details):
    message = dict(base, module="collector", event=event, timestamp_ns=now_ns(), pid=os.getpid(),
                   details=details, threads=[])
    print(json.dumps(message, ensure_ascii=False), flush=True)


def clock_details(clock, evidence=None):
    return {"app_clock": "CLOCK_MONOTONIC", "trace_clock": clock, "alignment": {
        "state": "unverified" if clock else "unavailable", "offset_ns": None, "uncertainty_ns": None,
        "valid_from_trace_ns": None, "valid_to_trace_ns": None, "evidence": evidence,
    }}


def stop_and_export(trace, run_dir, columns, base, capture, issues):
    capture["stop_before_ns"] = now_ns()
    trace.set("tracing_on", 0)
    capture["stop_after_ns"] = now_ns()
    failed = False
    try:
        trace.check_clock()
    except OSError as exc:
        issues.append(f"停采时无法确认 trace clock：{exc}")
        trace.clock = None
        failed = True
    try:
        trace.check_coverage()
    except (OSError, ValueError) as exc:
        issues.append(str(exc))
    for name, native in ((RAW_NAME, False), (NS_NAME, True)):
        try:
            trace.snapshot(run_dir / name, native=native)
        except OSError as exc:
            issues.append(f"无法完整保存 {name}：{exc}")
            failed = True
    stats = trace.stats()
    capture["per_cpu_stats"] = stats
    if capture["arm_after_ns"] is None:
        issues.append("未收到有效 start 或未确认成功开启采集")
    # 先把读取计数时发现的问题交给归一化，保证无法核实的损失不会报告为零。
    issues.extend(trace.issues)
    if trace.clock is None:
        return None, True
    lost, format_error = export(run_dir, columns, base, trace.event_ids, stats, issues,
                                capture.get("clock_markers", []))
    return lost, failed or format_error is not None


def work(run_dir, config, schema, fd, interrupted, wake_fd, make_trace):
    base = {"schema_version": VERSION, "run_id": config["run_id"]}
    trace = None
    prepared = False
    lost = None
    issues = []
    failure = None
    capture = dict.fromkeys(("start_at_ns", "arm_before_ns", "arm_after_ns", "stop_before_ns", "stop_after_ns"))
    try:
        check_signal(interrupted)
        if not config["capture"]["scheduler"]:
            raise WorkerError("配置未启用调度采集", 2)
        try:
            trace = make_trace()
            trace.configure(config["execution"]["cpus"])
        except (OSError, ValueError) as exc:
            raise WorkerError(f"无法准备私有 tracefs 实例：{exc}", 3) from exc
        prepared = True
        capture.update(instance=trace.path.name, event_ids=trace.event_ids, buffer_size_kib=trace.buffer_size_kib,
                       cpus=sorted(trace.cpus), online_cpus=sorted(trace.online_at_setup), timestamp_unit="ns")
        check_signal(interrupted)
        emit(base, "ready", {"clock": clock_details(trace.clock), "capture": capture})
        for command in commands(fd, config, schema, interrupted, wake_fd):
            if command["command"] == "stop":
                if capture["start_at_ns"] is not None:
                    measurement = config["measurement"]
                    end_at = capture["start_at_ns"] + measurement["warmup_ns"] + measurement["duration_ns"]
                    if now_ns() < end_at:
                        issues.append("在共同采样窗口结束前收到 stop")
                break
            if capture["start_at_ns"] is not None:
                raise WorkerError("重复收到 start 命令", 2)
            start_at = command["start_at_ns"]
            verify_start(run_dir, config, start_at, schema)
            check_signal(interrupted)
            capture["start_at_ns"] = start_at
            # 在共同起点之前打开采集，避免丢掉边界事件。采样窗口仍由 runner 定义。
            capture["arm_before_ns"] = now_ns()
            trace.set("tracing_on", 1)
            capture["arm_after_ns"] = now_ns()
            sweep(trace, config["execution"]["cpus"], "start", capture, now_ns)
            if now_ns() >= start_at:
                raise WorkerError("采集开启或起点标记未能在共同 start_at_ns 之前完成", 5)
    except WorkerError as exc:
        failure = exc
    except (OSError, ValueError) as exc:
        failure = WorkerError(f"采集失败：{exc}", 5)
    finally:
        if prepared:
            try:
                if capture["arm_after_ns"] is not None:
                    sweep(trace, config["execution"]["cpus"], "stop", capture, now_ns)
                lost, failed = stop_and_export(trace, run_dir, schema["x-csv-files"][CSV_NAME]["columns"], base, capture, issues)
                if failed and failure is None:
                    failure = WorkerError("调度轨迹导出不完整，详见 issues", 5)
            except (OSError, ValueError) as exc:
                issues.append(f"无法停采或导出：{exc}")
                if failure is None:
                    failure = WorkerError(issues[-1], 5)
            if capture.get("clock_markers") or capture.get("clock_marker_issues"):
                try:
                    write_evidence(run_dir, base, trace, capture)
                except OSError as exc:
                    issues.append(f"无法保存时钟标记证据：{exc}")
                    if failure is None:
                        failure = WorkerError(issues[-1], 5)
        if trace is not None and trace.path is not None:
            try:
                if capture["stop_after_ns"] is None:
                    trace.set("tracing_on", 0)
            except OSError as exc:
                issues.append(f"清理时无法关闭实例采集：{exc}")
            try:
                trace.remove()
            except OSError as exc:
                reason = f"无法移除私有 tracefs 实例 {trace.path.name}：{exc}"
                if failure is not None:
                    issues.append(str(failure))
                issues.append(reason)
                failure = WorkerError(reason, 6)
    if (signum := interrupted()) and (failure is None or failure.code != 6):
        if failure is not None and failure.code not in (130, 143):
            issues.append(str(failure))
        failure = WorkerError(f"收到信号 {signum}", 128 + signum)
    clock = trace.clock if trace is not None else None
    raw_exists = prepared and (run_dir / RAW_NAME).is_file()
    capture.pop("clock_markers", None)
    evidence_path = MARKER_NAME if prepared and (run_dir / MARKER_NAME).is_file() else None
    details = {"clock": clock_details(clock, evidence_path), "capture": capture, "issues": issues, "lost_events": lost,
               "clock_marker_path": evidence_path,
               "scheduler_trace": {"path": RAW_NAME if raw_exists else None,
                                   "format": "tracefs-text" if raw_exists else None},
               "native_trace_path": NS_NAME if prepared and (run_dir / NS_NAME).is_file() else None}
    if failure is not None:
        details.update(reason=str(failure), exit_code=failure.code)
        emit(base, "error", details)
        print(failure, file=sys.stderr)
        return failure.code
    emit(base, "done", details)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="frametune-collector", description="从私有 tracefs 实例采集调度事件")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION} (contract {VERSION})")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--diagnostic-waking", action="store_true")
    args = parser.parse_args(argv)
    run_dir = args.run_dir.resolve()
    config = None
    try:
        from tools.validate_run import SCHEMA_PATH, _read_json

        schema = _read_json(SCHEMA_PATH)
        config = _read_json(run_dir / "config.json")
        validate(config, "config", schema)
        if sys.platform != "linux":
            raise WorkerError("采集器需要 Linux tracefs", 3)
        if any((run_dir / name).exists() for name in (CSV_NAME, RAW_NAME, NS_NAME, MARKER_NAME)):
            raise WorkerError("运行目录已包含采集产物，拒绝覆盖", 2)
    except (WorkerError, OSError, ValueError, ImportError) as exc:
        code = exc.code if isinstance(exc, WorkerError) else 2
        run_id = config.get("run_id") if isinstance(config, dict) else None
        if isinstance(run_id, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", run_id):
            emit({"schema_version": VERSION, "run_id": run_id}, "error", {"reason": str(exc), "exit_code": code})
        print(exc, file=sys.stderr)
        return code

    with interrupt_wakeup() as (interrupted, wake_fd):
        return work(run_dir, config, schema, sys.stdin.fileno(), interrupted, wake_fd,
                    lambda: TraceInstance(pick_root(), capture_waking=args.diagnostic_waking))
