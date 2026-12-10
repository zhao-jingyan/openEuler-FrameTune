"""通过 procfs 核验 Linux 线程，并执行单线程 nice 调用。"""

import errno
import os
import sys
from contextlib import contextmanager
from pathlib import Path


class OperationError(Exception):
    def __init__(self, outcome, message, code=None):
        super().__init__(message)
        self.outcome = outcome
        self.errno = code


def _stat_identity(raw):
    # comm 可以含右括号、空格和换行，最后一个右括号后才是字段 3。
    prefix, end, tail = raw.rpartition(b")")
    tid, opening, _ = prefix.partition(b" (")
    fields = tail.split()
    try:
        if not end or not opening:
            raise ValueError
        return int(tid), fields[0], int(fields[1]), int(fields[19])
    except (ValueError, IndexError):
        raise OperationError("syscall_failed", "线程 stat 格式无效") from None


class _LinuxThread:
    def __init__(self, task_fd, target, owner_pid):
        self.task_fd = task_fd
        self.target = target
        self.owner_pid = owner_pid

    def check(self):
        try:
            fd = os.open("stat", os.O_RDONLY, dir_fd=self.task_fd)
            with os.fdopen(fd, "rb") as stat:
                tid, state, parent, starttime = _stat_identity(stat.read())
        except FileNotFoundError as exc:
            raise ProcessLookupError(errno.ESRCH, "线程已退出") from exc
        if (tid, parent, starttime) != (self.target.tid, self.owner_pid, self.target.starttime_ticks):
            raise OperationError("identity_mismatch", "TID、父进程或 starttime 与登记不一致")
        if state in (b"Z", b"X", b"x"):
            raise ProcessLookupError(errno.ESRCH, "线程已退出")

    def read(self):
        self.check()
        value = os.getpriority(os.PRIO_PROCESS, self.target.tid)
        self.check()
        return value

    def write(self, value):
        self.check()
        os.setpriority(os.PRIO_PROCESS, self.target.tid, value)
        self.check()


class LinuxNice:
    def __init__(self, proc=Path("/proc")):
        if sys.platform != "linux":
            raise OSError(errno.ENOSYS, "固定 nice 控制需要 Linux")
        self.proc = proc

    @contextmanager
    def bind(self, target, boot_id):
        if (self.proc / "sys/kernel/random/boot_id").read_text(encoding="ascii").strip() != boot_id:
            raise OperationError("identity_mismatch", "boot_id 与登记不一致")
        try:
            path = self.proc / str(target.pid) / "task" / str(target.tid)
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError as exc:
            raise ProcessLookupError(errno.ESRCH, "线程已退出") from exc
        try:
            # 在一次操作中通过同一个目录 FD 核验，避免事后检查重新打开已复用的路径。
            yield _LinuxThread(fd, target, os.getpid())
        finally:
            os.close(fd)
