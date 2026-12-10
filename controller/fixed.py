"""单轮固定 nice 设置、回读和恢复，输出 S0 控制记录。"""

import csv
import errno
import os
import re
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .linux import LinuxNice, OperationError

_COLUMNS = (
    "schema_version", "run_id", "seq", "timestamp_ns", "thread_key", "operation", "previous_nice",
    "requested_nice", "observed_nice", "request_ns", "call_start_ns", "call_end_ns", "outcome", "errno",
)
_MAX_TID = (1 << 31) - 1
_MAX_NS = (1 << 63) - 1


def _integer(value, lower, upper):
    return type(value) is int and lower <= value <= upper


def _identifier(value, limit):
    return (isinstance(value, str) and len(value) <= limit
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value) is not None)


def _roles(values):
    if not isinstance(values, (list, tuple)) or not values or any(role not in ("gui", "render") for role in values):
        raise ValueError("角色必须来自 gui、render")
    result = frozenset(values)
    if len(result) != len(values):
        raise ValueError("角色不能重复")
    return result


def _now():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


@dataclass(frozen=True)
class _Target:
    thread_key: str
    pid: int
    tid: int
    starttime_ticks: int
    original_nice: int
    roles: frozenset[str]


def _targets(threads, demo_pid, roles):
    roster = []
    keys, tids = set(), set()
    for thread in threads:
        if (not _identifier(thread["thread_key"], 64) or not _integer(thread["pid"], 1, _MAX_TID)
                or thread["pid"] != demo_pid or not _integer(thread["tid"], 1, _MAX_TID)
                or not _integer(thread["starttime_ticks"], 0, _MAX_NS)
                or not _integer(thread["original_nice"], -20, 19) or thread["exited_ns"] is not None):
            raise ValueError("线程必须是本轮 demo 已登记且仍存活的有效身份")
        key, tid = thread["thread_key"], thread["tid"]
        if key in keys or tid in tids:
            raise ValueError("线程登记包含重复的 thread_key 或 TID")
        keys.add(key)
        tids.add(tid)
        registered_roles = _roles(thread["roles"])
        if registered_roles & roles:
            roster.append(_Target(key, demo_pid, tid, thread["starttime_ticks"], thread["original_nice"],
                                  registered_roles))
    if roles - {role for thread in roster for role in thread.roles}:
        raise ValueError("固定策略缺少已登记的目标角色")
    return tuple(roster)


class ControlError(RuntimeError):
    """主操作和各恢复操作的失败，原始事件可通过 FixedNice.events 读取。"""

    def __init__(self, failure, restore_failures):
        self.failure = failure
        self.restore_failures = tuple(restore_failures)
        messages = ([str(failure)] if failure else []) + [str(error) for error in self.restore_failures]
        super().__init__("；".join(messages))


def _os_error(exc):
    if exc.errno in (errno.EACCES, errno.EPERM):
        outcome = "permission_denied"
    elif exc.errno == errno.ESRCH:
        outcome = "target_exited"
    else:
        outcome = "syscall_failed"
    return OperationError(outcome, str(exc), exc.errno)


class FixedNice:
    """在受控 demo 存活期间进入一次，离开时尝试恢复所有本轮可能修改的线程。"""

    def __init__(self, *, run_id, boot_id, demo_pid, threads, target_roles, target_nice, _backend=None):
        if not _identifier(run_id, 96) or not isinstance(boot_id, str) or not boot_id.strip():
            raise ValueError("需要有效的 run_id 和 boot_id")
        if not _integer(demo_pid, 1, _MAX_TID) or not _integer(target_nice, -20, 19):
            raise ValueError("需要有效的 demo PID 和 [-20, 19] 内的整数 nice")
        self._targets = _targets(threads, demo_pid, _roles(target_roles))
        self._run_id = run_id
        self._boot_id = boot_id
        self._target_nice = target_nice
        self._backend = LinuxNice() if _backend is None else _backend
        self._events = []
        self._pending = []
        self._used = False

    @property
    def events(self):
        return tuple(row.copy() for row in self._events)

    def _invoke(self, target, operation):
        previous = observed = None
        requested = {"read": None, "set": self._target_nice, "restore": target.original_nice}[operation]
        request = _now()
        started = _now()
        outcome, code = "syscall_failed", None
        phase = "read"
        try:
            with self._backend.bind(target, self._boot_id) as task:
                previous = task.read()
                if operation != "restore" and previous != target.original_nice:
                    observed = previous
                    raise OperationError("verify_failed", "实时 nice 与登记原值不一致")
                if operation == "read" or previous == requested:
                    observed = previous
                else:
                    if operation == "set":
                        # 写入后回读失败时仍需恢复，因此在尝试写入前先登记。
                        self._pending.append(target)
                    phase = "write"
                    task.write(requested)
                    phase = "verify"
                    observed = task.read()
                    if observed != requested:
                        reason = "restore_failed" if operation == "restore" else "verify_failed"
                        raise OperationError(reason, f"nice 回读为 {observed}，预期 {requested}")
            outcome = "ok"
        except (OperationError, OSError) as exc:
            failure = _os_error(exc) if isinstance(exc, OSError) else exc
            outcome, code = failure.outcome, failure.errno
            if outcome == "syscall_failed":
                if operation == "restore":
                    outcome = "restore_failed"
                elif phase == "verify":
                    outcome = "verify_failed"
            raise OperationError(outcome, f"{target.thread_key} {operation} ({outcome})：{failure}", code) from exc
        finally:
            ended = _now()
            self._events.append(dict(schema_version="1.0.0", run_id=self._run_id, seq=len(self._events) + 1,
                                     timestamp_ns=ended, thread_key=target.thread_key, operation=operation,
                                     previous_nice=previous, requested_nice=requested, observed_nice=observed,
                                     request_ns=request, call_start_ns=started, call_end_ns=ended,
                                     outcome=outcome, errno=code))

    def __enter__(self):
        if self._used:
            raise RuntimeError("每次运行只能应用一次固定 nice")
        self._used = True
        try:
            for target in self._targets:
                self._invoke(target, "read")
            for target in self._targets:
                self._invoke(target, "set")
        except BaseException as exc:
            failures = self._restore()
            if isinstance(exc, OperationError) or failures:
                raise ControlError(exc, failures) from exc
            raise
        return self

    def _restore(self):
        failures = []
        while self._pending:
            target = self._pending.pop()
            try:
                self._invoke(target, "restore")
            except OperationError as exc:
                failures.append(exc)
        return failures

    def __exit__(self, _type, error, _traceback):
        failures = self._restore()
        if failures:
            raise ControlError(error, failures) from error

    def write_events(self, run_dir):
        """将现有事件原子导出到本轮 control_events.csv，可在失败后调用。"""
        path = Path(run_dir) / "control_events.csv"
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                             prefix=".control-", delete=False) as stream:
                temporary = Path(stream.name)
                writer = csv.DictWriter(stream, fieldnames=_COLUMNS, lineterminator="\n")
                writer.writeheader()
                writer.writerows(self._events)
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
