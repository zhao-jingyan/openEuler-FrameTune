"""只配置并读取本轮创建的 tracefs 实例。"""

import os
import re
import shutil
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

TRACE_ROOTS = (Path("/sys/kernel/tracing"), Path("/sys/kernel/debug/tracing"))
ONLINE = Path("/sys/devices/system/cpu/online")
CLOCK = "mono"
BUFFER_KIB = 4096
EVENTS = {
    "sched_wakeup": "wakeup",
    "sched_wakeup_new": "wakeup_new",
    "sched_switch": "switch",
    "sched_migrate_task": "migrate",
    "sched_process_exit": "exit",
}
COUNTERS = ("entries", "overrun", "commit overrun", "dropped events", "read events")
DIAGNOSTIC_WAKING = "sched_waking"
RAW_NAME = "sched_trace.txt"
NS_NAME = "sched_trace.ns.txt"
CSV_NAME = "sched_events.csv"


@contextmanager
def atomic_output(path, mode):
    options = {"encoding": "utf-8", "newline": ""} if mode == "w" else {}
    with tempfile.NamedTemporaryFile(mode=mode, dir=path.parent, prefix=f".{path.name}.",
                                     delete=False, **options) as stream:
        temp = Path(stream.name)
        try:
            # 提权启动采集器时，保留运行目录所有者对此轮产物的读权限。
            os.fchmod(stream.fileno(), 0o600)
            if os.geteuid() == 0:
                owner = path.parent.stat()
                os.fchown(stream.fileno(), owner.st_uid, owner.st_gid)
            yield stream
            stream.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def pick_root():
    for root in TRACE_ROOTS:
        if (root / "instances").is_dir():
            return root
    raise OSError("未找到可访问且支持实例的 tracefs；请由操作者准备目标机")


def online_cpus(path):
    cpus = set()
    for item in path.read_text(encoding="ascii").strip().split(","):
        first, _, last = item.partition("-")
        cpus.update(range(int(first), int(last or first) + 1))
    if not cpus:
        raise ValueError("在线 CPU 列表为空")
    return cpus


class TraceInstance:
    def __init__(self, root, online=ONLINE, *, capture_waking=False):
        self.root = root
        self.online = online
        self.path = None
        self.clock = None
        self.cpus = set()
        self.online_at_setup = set()
        self.event_ids = {}
        self.buffer_size_kib = None
        self.issues = []
        self.capture_waking = capture_waking

    def create(self):
        path = self.root / "instances" / f"frametune-{os.getpid()}-{uuid.uuid4().hex[:12]}"
        path.mkdir()
        self.path = path

    def read(self, name):
        return (self.path / name).read_text(encoding="ascii").strip()

    def write(self, name, value):
        (self.path / name).write_text(f"{value}\n", encoding="ascii")

    def set(self, name, value):
        self.write(name, value)
        actual = self.read(name)
        if actual != str(value):
            raise OSError(f"实例 {name} 回读为 {actual!r}，预期 {value!r}")

    def check_clock(self):
        active = re.findall(r"\[([^\[\]\s]+)\]", self.read("trace_clock"))
        if active != [CLOCK]:
            raise OSError(f"实例 trace_clock 未选中 {CLOCK}：{active}")

    def check_coverage(self):
        online = online_cpus(self.online)
        mask = int(self.read("tracing_cpumask").replace(",", ""), 16)
        if online != self.online_at_setup or not online <= self.cpus or any(not (mask >> c & 1) for c in online):
            raise OSError("在线 CPU 集合变化，或实例没有覆盖全部在线 CPU")

    def configure(self, execution_cpus):
        # 某些内核第一次启用实例事件时会顺带扩容顶层缓冲区；不替操作者触发它。
        global_size = (self.root / "buffer_size_kb").read_text(encoding="ascii").strip()
        if not re.fullmatch(r"[0-9]+|X", global_size):
            raise OSError(f"tracefs 顶层缓冲区未确认已初始化：{global_size!r}；未创建采集实例")
        self.create()
        self.set("tracing_on", 0)
        if self.read("current_tracer") != "nop" or self.read("events/enable") != "0":
            raise OSError("新 tracefs 实例的 tracer 或事件状态不符合预期")
        self.write("trace_clock", CLOCK)
        self.check_clock()
        self.clock = CLOCK
        self.write("buffer_size_kb", BUFFER_KIB)
        self.buffer_size_kib = int(self.read("buffer_size_kb"))
        if self.buffer_size_kib < BUFFER_KIB:
            raise OSError(f"实例 ring buffer 回读大小不足：{self.buffer_size_kib} KiB/CPU")
        for name, value in (("context-info", 1), ("markers", 1), ("overwrite", 1),
                            ("sym-offset", 0), ("sym-addr", 0), ("raw", 0), ("hex", 0), ("bin", 0), ("latency-format", 0), ("annotate", 0)):
            self.set(f"options/{name}", value)
        for name in ("fields", "stacktrace", "userstacktrace"):
            if (self.path / "options" / name).exists():
                self.set(f"options/{name}", 0)
        self.online_at_setup = online_cpus(self.online)
        self.cpus = {int(path.name[3:]) for path in (self.path / "per_cpu").iterdir()
                     if re.fullmatch(r"cpu[0-9]+", path.name)}
        if not set(execution_cpus) <= self.online_at_setup:
            raise OSError("配置的实验 CPU 不全在线")
        self.check_coverage()
        for name in (*EVENTS, DIAGNOSTIC_WAKING) if self.capture_waking else EVENTS:
            base = f"events/sched/{name}"
            event_id = int(self.read(f"{base}/id"))
            if event_id <= 0 or event_id in self.event_ids.values():
                raise OSError(f"{name} 的 tracefs 事件 ID 无效：{event_id}")
            self.event_ids[name] = event_id
            self.set(f"{base}/enable", 1)
        # Linux 在以 O_TRUNC 打开实例的 trace 时清空该实例的 ring buffer。
        with (self.path / "trace").open("wb"):
            pass
        for cpu, counters in self.stats().items():
            if any(counters.values()):
                self.issues.append(f"CPU {cpu} 采集前 ring buffer 非空或计数未归零")

    def stats(self):
        result = {}
        for cpu in sorted(self.cpus):
            try:
                values = dict(line.split(":", 1) for line in self.read(f"per_cpu/cpu{cpu}/stats").splitlines()
                              if ":" in line)
                counters = {name: int(values[name]) for name in COUNTERS}
                if any(value < 0 for value in counters.values()):
                    raise ValueError("计数为负")
                result[cpu] = counters
            except (OSError, KeyError, ValueError) as exc:
                self.issues.append(f"CPU {cpu} 无法读取完整的 ring buffer 计数：{exc}")
        return result

    def snapshot(self, path, *, native):
        self.set("options/raw", int(native))
        with atomic_output(path, "wb") as output:
            # 读取中途失败也保留已落盘的原始字节。
            error = None
            try:
                with (self.path / "trace").open("rb") as stream:
                    shutil.copyfileobj(stream, output, length=256 * 1024)
            except OSError as exc:
                if not output.tell():
                    raise
                error = exc
        if error is not None:
            raise error

    def remove(self):
        if self.path is not None:
            self.path.rmdir()
