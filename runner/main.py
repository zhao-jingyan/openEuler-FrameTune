"""在 Linux 上编排 E1 的默认、无竞争运行。"""

import argparse
import csv
import json
import os
from pathlib import Path
import platform
import selectors
import shutil
import signal
import subprocess
import sys
import time
import uuid

from tools.validate_run import SCHEMA_PATH, _check_schema, _read_json, _reject_constant, _unique_object, validate_run

ROOT = SCHEMA_PATH.parent.parent
VERSION = "1.0.0"
MAX_NS = (1 << 63) - 1


class RunError(Exception):
    def __init__(self, message, code=5):
        super().__init__(message)
        self.code = code


def write_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def validate(value, definition, schema, code=5):
    errors = []
    _check_schema(value, definition, schema, definition, errors)
    if errors:
        raise RunError("；".join(errors), code)


def monotonic_ns():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def git_facts():
    def git(*args):
        try:
            return subprocess.check_output(["git", "-C", ROOT, *args], text=True,
                                           stderr=subprocess.DEVNULL, timeout=5).strip()
        except (OSError, subprocess.SubprocessError):
            return None
    revision = git("rev-parse", "HEAD")
    dirty = git("status", "--porcelain")
    return {"git_revision": revision or "unknown", "git_dirty": dirty != "",
            "component_versions": {"runner": VERSION}}


def read_proc(pid, name):
    return Path(f"/proc/{pid}/{name}").read_text(encoding="utf-8").strip()


class Demo:
    def __init__(self, process, log, raw, base, schema):
        self.process = process
        self.log = log
        self.raw = raw
        self.last_ns = 0
        self.base = base
        self.schema = schema
        self.pending = bytearray()
        self.selector = selectors.DefaultSelector()
        self.selector.register(process.stdout, selectors.EVENT_READ)

    def expect(self, event, deadline):
        while b"\n" not in self.pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self.selector.select(remaining):
                raise RunError(f"等待 demo {event} 超时")
            data = os.read(self.process.stdout.fileno(), 8192)
            if not data:
                raise RunError(f"demo 在 {event} 前关闭协议流")
            self.raw.write(data)
            self.pending.extend(data)
            if len(self.pending) > 65536:
                raise RunError("demo 协议消息过长")
        line, rest = self.pending.split(b"\n", 1)
        self.pending = rest
        message = json.loads(line, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        validate(message, "lifecycle", self.schema)
        if any(message[key] != value for key, value in self.base.items()) or (
            message["module"] != "demo" or message["pid"] != self.process.pid
        ):
            raise RunError("demo 协议身份不匹配", 4)
        if message["timestamp_ns"] < self.last_ns or message["timestamp_ns"] > monotonic_ns():
            raise RunError("demo 生命周期时间戳倒退或超前")
        self.last_ns = message["timestamp_ns"]
        self.log.write(line + b"\n")
        self.log.flush()
        if message["event"] == "error":
            raise RunError(f"demo 报错：{message['details']}")
        if message["event"] != event:
            raise RunError(f"demo 协议顺序错误：期望 {event}，收到 {message['event']}")
        return message

    def send(self, command, start=None):
        message = dict(self.base, command=command, start_at_ns=start)
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        self.process.stdin.flush()

    def close(self):
        self.selector.close()
        self.process.stdin.close()
        self.process.stdout.close()


def stop_process(process):
    if process.poll() is None:
        try:
            process.terminate()
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def check_threads(threads, pid, cpus):
    roles = [role for thread in threads for role in thread["roles"]]
    if sorted(roles) != ["gui", "render"] or any(t["exited_ns"] is not None for t in threads):
        raise RunError("demo 就绪时未报告唯一的 GUI / render 角色", 4)
    for thread in threads:
        tid = thread["tid"]
        try:
            stat = read_proc(pid, f"task/{tid}/stat").rsplit(")", 1)[1].split()
            actual = (int(stat[19]), os.getpriority(os.PRIO_PROCESS, tid), os.sched_getaffinity(tid))
        except (OSError, IndexError, ValueError) as exc:
            raise RunError(f"无法核对线程 {tid}：{exc}", 4) from exc
        if thread["pid"] != pid or actual != (thread["starttime_ticks"], thread["original_nice"], cpus):
            raise RunError(f"线程 {tid} 的身份、nice 或 CPU 范围不匹配", 4)


def make_metadata(base, ready, cpus, pid):
    os_release = platform.freedesktop_os_release()
    system = platform.uname()
    versions = git_facts()
    details = ready["details"]
    qt = {key: details.get(key) for key in ("qt_version", "graphics_backend", "render_loop")}
    if any(not isinstance(value, str) or not value for value in qt.values()):
        raise RunError("demo ready 缺少实际 Qt、后端或渲染循环信息")
    versions["component_versions"]["demo"] = details.get("version", "unknown")
    try:
        autogroup = read_proc(pid, "autogroup") or None
    except FileNotFoundError:
        autogroup = None
    return dict(base, provenance=versions, environment={
        "os_name": os_release["NAME"], "os_release": os_release.get("VERSION_ID", "unknown"),
        "kernel_release": system.release, "architecture": system.machine, **qt,
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "clk_tck": os.sysconf("SC_CLK_TCK"), "cgroup": read_proc(pid, "cgroup"),
        "autogroup": autogroup, "effective_cpus": sorted(cpus),
    }, clock={"app_clock": "CLOCK_MONOTONIC", "trace_clock": None, "alignment": {
        "state": "unavailable", "offset_ns": None, "uncertainty_ns": None,
        "valid_from_trace_ns": None, "valid_to_trace_ns": None, "evidence": None}},
        revision_submission={"state": "unverified", "evidence": None},
        scheduler_trace={"path": None, "format": None}, threads=ready["threads"])


def run(args, config, schema, cpus):
    folder = args.output_root.resolve() / config["run_id"]
    folder.mkdir(parents=True, exist_ok=False)
    (folder / "logs").mkdir()
    base = {key: config[key] for key in ("schema_version", "run_id")}
    status = dict(base, state="created", reason=None, started_ns=None, ended_ns=None,
                  exit_codes=dict.fromkeys(("demo", "collector", "controller", "background")),
                  lost_events={"app": None, "scheduler": 0, "control": 0, "background": 0}, issues=[])
    write_json(folder / "config.json", config)
    write_json(folder / "status.json", status)
    write_json(folder / "summary.json", dict(base, data_origin="measurement", analysis_state="not_run",
               eligibility={"performance_comparison": False, "request_latency": False,
                            "scheduler_attribution": False, "reasons": ["analysis_not_run"]},
               metrics=None, thread_metrics=[]))
    for name, spec in schema["x-csv-files"].items():
        if name != "app_events.csv":
            with (folder / name).open("w", encoding="utf-8", newline="") as stream:
                csv.writer(stream, lineterminator="\n").writerow(spec["columns"])

    process = demo = None
    code = 0
    try:
        with (folder / "lifecycle.jsonl").open("wb") as log, \
                (folder / "logs/demo.log").open("wb") as stderr, \
                (folder / "logs/demo.stdout.log").open("wb") as raw:
            process = subprocess.Popen([str(args.demo_bin), "--run-dir", str(folder)], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=stderr,
                                       preexec_fn=lambda: os.sched_setaffinity(0, cpus), bufsize=0)
            demo = Demo(process, log, raw, base, schema)
            ready = demo.expect("ready", time.monotonic() + 20)
            check_threads(ready["threads"], process.pid, cpus)
            metadata = make_metadata(base, ready, cpus, process.pid)
            validate(metadata, "metadata", schema)
            write_json(folder / "metadata.json", metadata)
            start = monotonic_ns() + 500_000_000
            measurement = config["measurement"]
            window = measurement["warmup_ns"] + measurement["duration_ns"]
            if start + window > MAX_NS:
                raise RunError("计划时间超出 64 位范围", 2)
            measurement["start_at_ns"] = start
            write_json(folder / "config.json", config)
            status.update(state="running", started_ns=start)
            write_json(folder / "status.json", status)
            demo.send("start", start)
            drained = demo.expect("drained", (start + window) / 1e9 + 10)
            if drained["timestamp_ns"] < start + window:
                raise RunError("demo 在窗口结束前报告 drained")
            demo.send("stop")
            done = demo.expect("done", time.monotonic() + 15)
            if process.wait(timeout=5) != 0:
                raise RunError(f"demo 退出码：{process.returncode}")
            def identities(threads):
                return {t["thread_key"]: {k: v for k, v in t.items() if k != "exited_ns"} for t in threads}
            if len(ready["threads"]) != len(done["threads"]) or identities(ready["threads"]) != identities(done["threads"]):
                raise RunError("demo 结束时报告的线程身份与就绪不符", 4)
            if any(t["exited_ns"] is None for t in done["threads"]):
                raise RunError("demo 未记录线程探针结束边界", 4)
            lost = done["details"].get("lost_events")
            if type(lost) is not int or not 0 <= lost <= MAX_NS:
                raise RunError("demo 未报告有效的丢失数")
            metadata["threads"] = done["threads"]
            write_json(folder / "metadata.json", metadata)
            status["lost_events"]["app"] = lost
            status.update(state="completed", ended_ns=monotonic_ns())
            status["exit_codes"]["demo"] = 0
            write_json(folder / "status.json", status)
            issues = validate_run(folder)
            if issues:
                status["issues"].extend(dict.fromkeys(issues[:25]))
                raise RunError("运行目录校验失败")
    except (RunError, OSError, ValueError, subprocess.SubprocessError) as exc:
        code = exc.code if isinstance(exc, RunError) else 5
        state = "interrupted" if code in (130, 143) else "failed"
        status.update(state=state, reason=str(exc))
        print(f"{folder}：{exc}", file=sys.stderr)
    finally:
        if process is not None:
            stop_process(process)
            status["exit_codes"]["demo"] = process.returncode
        if demo is not None:
            demo.close()
        status["ended_ns"] = max(monotonic_ns(), status["started_ns"] or 0)
        write_json(folder / "status.json", status)
    print(folder)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(prog="frametune-runner", description="编排 Linux 上的默认无竞争 Qt 冒烟运行")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION} (contract {VERSION})")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--demo-bin", type=Path, default=ROOT / "build/demo/frametune-demo")
    args = parser.parse_args(argv)
    if sys.platform != "linux":
        print("runner 只支持 Linux 目标机", file=sys.stderr)
        return 3
    try:
        schema = _read_json(SCHEMA_PATH)
        config = _read_json(args.config)
        validate(config, "config", schema, 2)
        if (config["strategy"]["kind"] != "default" or config["competition"]["workers"] != 0 or
                config["capture"]["scheduler"] or config["data_origin"] != "measurement" or
                config["measurement"]["start_at_ns"] is not None or
                config["workload"]["profile"] not in ("light", "heavy") or
                config["workload"]["scene_id"] != "waveform-v1"):
            raise RunError("E1 仅支持 measurement、default、无竞争、禁用调度采集且起点为 null 的 waveform-v1 轻/重档", 2)
        config["run_id"] = f'{config["run_id"][:64]}-{uuid.uuid4().hex[:12]}'
        cpus = set(config["execution"]["cpus"])
        if not cpus <= os.sched_getaffinity(0):
            raise RunError("请求的 CPU 不在 runner 可用范围内", 3)
        args.demo_bin = args.demo_bin.resolve()
        if shutil.which(str(args.demo_bin)) is None:
            raise RunError(f"找不到可执行 demo：{args.demo_bin}", 3)
    except (RunError, OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return exc.code if isinstance(exc, RunError) else 2

    def interrupted(signum, _frame):
        raise RunError(f"收到信号 {signum}", 128 + signum)

    previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        return run(args, config, schema, cpus)
    except (RunError, OSError) as exc:
        print(exc, file=sys.stderr)
        return exc.code if isinstance(exc, RunError) else 5
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
