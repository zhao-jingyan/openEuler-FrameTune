"""在 Linux 上编排默认和固定策略的 Qt 实验。"""

import argparse
from contextlib import ExitStack, contextmanager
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

from controller import ControlError, FixedNice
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


class Worker:
    def __init__(self, name, process, log, raw, base, schema, *, wrapped=False):
        self.name = name
        self.process = process
        self.log = log
        self.raw = raw
        self.last_ns = 0
        self.base = base
        self.schema = schema
        self.pending = bytearray()
        self.wrapped = wrapped
        self.pid = None
        self.last_message = None
        self.selector = selectors.DefaultSelector()
        self.selector.register(process.stdout, selectors.EVENT_READ)

    def expect(self, event, deadline):
        while b"\n" not in self.pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self.selector.select(remaining):
                raise RunError(f"等待 {self.name} {event} 超时")
            data = os.read(self.process.stdout.fileno(), 8192)
            if not data:
                raise RunError(f"{self.name} 在 {event} 前关闭协议流")
            self.raw.write(data)
            self.pending.extend(data)
            if len(self.pending) > 65536:
                raise RunError(f"{self.name} 协议消息过长")
        line, rest = self.pending.split(b"\n", 1)
        self.pending = rest
        message = json.loads(line, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        validate(message, "lifecycle", self.schema)
        if any(message[key] != value for key, value in self.base.items()) or (
            message["module"] != self.name or not self.accept_pid(message["pid"])
        ):
            raise RunError(f"{self.name} 协议身份不匹配", 4)
        if message["timestamp_ns"] < self.last_ns or message["timestamp_ns"] > monotonic_ns():
            raise RunError(f"{self.name} 生命周期时间戳倒退或超前")
        self.last_ns = message["timestamp_ns"]
        self.last_message = message
        self.log.write(line + b"\n")
        self.log.flush()
        if message["event"] == "error":
            raise RunError(f"{self.name} 报错：{message['details']}")
        if message["event"] != event:
            raise RunError(f"{self.name} 协议顺序错误：期望 {event}，收到 {message['event']}")
        return message

    def accept_pid(self, pid):
        if self.pid is not None:
            return pid == self.pid
        if pid == self.process.pid:
            self.pid = pid
            return True
        if self.wrapped:
            # sudo 可能另起监控进程；就绪时核对父进程链，之后锁定采集器身份。
            ancestor = pid
            while ancestor > 1:
                try:
                    parent = int(read_proc(ancestor, "stat").rsplit(")", 1)[1].split()[1])
                except (OSError, ValueError, IndexError):
                    return False
                if parent == self.process.pid:
                    self.pid = pid
                    return True
                ancestor = parent
        return False

    def send(self, command, start=None):
        message = dict(self.base, command=command, start_at_ns=start)
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        self.process.stdin.flush()

    def finish(self, timeout=15):
        done = self.expect("done", time.monotonic() + timeout)
        if self.process.wait(timeout=5) != 0:
            raise RunError(f"{self.name} 退出码：{self.process.returncode}")
        return done

    def close(self):
        self.selector.close()
        self.process.stdin.close()
        self.process.stdout.close()


def stop_process(process):
    if process.poll() is None:
        try:
            process.terminate()
            process.wait(timeout=6)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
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


def verify_demo_done(ready, done):
    def identities(threads):
        return {t["thread_key"]: {k: v for k, v in t.items() if k != "exited_ns"} for t in threads}
    if len(ready["threads"]) != len(done["threads"]) or identities(ready["threads"]) != identities(done["threads"]):
        raise RunError("demo 结束时报告的线程身份与就绪不符", 4)
    if any(t["exited_ns"] is None for t in done["threads"]):
        raise RunError("demo 未记录线程探针结束边界", 4)


def module_loss(message, allow_unknown=False):
    value = message["details"].get("lost_events")
    if value is None and allow_unknown:
        return None
    if type(value) is not int or not 0 <= value <= MAX_NS:
        raise RunError(f"{message['module']} 未报告有效的丢失数")
    return value


def verify_background(ready, done, config):
    before, after = ready["details"], done["details"]
    if after.get("reason") != "window_ended":
        raise RunError("后台负载未完整运行到共同窗口结束")
    m = config["measurement"]
    sample = m["start_at_ns"] + m["warmup_ns"]
    end = sample + m["duration_ns"]
    if (after.get("start_at_ns"), after.get("sample_start_ns"), after.get("sample_end_ns")) != (
            m["start_at_ns"], sample, end):
        raise RunError("后台负载回报的采样窗口与配置不一致")
    worker_ids = set(range(config["competition"]["workers"]))
    expected_cpus = config["execution"]["cpus"]
    identities = []
    for report in (before, after):
        workers = report.get("workers")
        if not isinstance(workers, list) or len(workers) != len(worker_ids):
            raise RunError("后台负载未回报全部 worker")
        observed = {}
        for entry in workers:
            if not isinstance(entry, dict) or type(entry.get("worker_id")) is not int or (
                type(entry.get("pid")) is not int or entry["pid"] <= 0 or entry.get("cpus") != expected_cpus
            ):
                raise RunError("后台 worker 的身份或亲和性回报无效", 4)
            observed[entry["worker_id"]] = entry["pid"]
        if observed.keys() != worker_ids or len(set(observed.values())) != len(observed):
            raise RunError("后台 worker 编号或 PID 不一致", 4)
        identities.append(observed)
    if identities[0] != identities[1]:
        raise RunError("后台 worker 在采样过程中身份改变", 4)


def update_capture(metadata, status, message, schema):
    details = message["details"]
    clock, trace, issues = (details.get(name) for name in ("clock", "scheduler_trace", "issues"))
    if not isinstance(clock, dict) or not isinstance(trace, dict) or not isinstance(issues, list):
        raise RunError("采集器未报告完整的时钟、轨迹和问题列表")
    if not all(isinstance(issue, str) and issue for issue in issues):
        raise RunError("采集器的问题列表格式不正确")
    if not isinstance(clock.get("alignment"), dict) or clock["alignment"].get("state") == "verified":
        raise RunError("采集器不可直接声明时钟已对齐")
    updated = dict(metadata, clock=clock, scheduler_trace=trace)
    validate(updated, "metadata", schema)
    loss = module_loss(message, allow_unknown=True)
    metadata.update(clock=clock, scheduler_trace=trace)
    status["lost_events"]["scheduler"] = loss
    status["issues"].extend(issue for issue in issues if issue not in status["issues"])


@contextmanager
def fixed_control(folder, config, metadata, demo_pid, log, status):
    strategy = config["strategy"]
    if strategy["kind"] == "default":
        yield
        return

    if len({thread["tid"] for thread in metadata["threads"]}) != 2:
        raise RunError("固定策略需要独立的 GUI 和渲染线程", 4)
    base = {key: config[key] for key in ("schema_version", "run_id")}
    control = FixedNice(run_id=base["run_id"], boot_id=metadata["environment"]["boot_id"], demo_pid=demo_pid,
                        threads=metadata["threads"], target_roles=strategy["target_roles"],
                        target_nice=strategy["target_nice"])

    def record(event, details):
        row = dict(base, module="controller", event=event, timestamp_ns=monotonic_ns(), pid=os.getpid(),
                   details=details, threads=[])
        log.write((json.dumps(row, ensure_ascii=False) + "\n").encode())
        log.flush()

    started = time.process_time_ns()
    status["exit_codes"]["controller"] = 5
    try:
        with control:
            record("ready", {"target_roles": strategy["target_roles"], "target_nice": strategy["target_nice"]})
            cpu_ns = time.process_time_ns() - started
            yield
            started = time.process_time_ns()
        record("done", {"cpu_time_ns": cpu_ns + time.process_time_ns() - started})
        status["exit_codes"]["controller"] = 0
    except ControlError as error:
        record("error", {"reason": str(error)})
        code = error.failure.code if isinstance(error.failure, RunError) else 5
        raise RunError(str(error), code) from error
    finally:
        # 此处 demo 仍存活，异常路径也已尝试恢复并保留逐次调用。
        control.write_events(folder)
        status["lost_events"]["control"] = 0


def run(args, config, schema, cpus):
    folder = args.output_root.resolve() / config["run_id"]
    folder.mkdir(parents=True, mode=0o700, exist_ok=False)
    (folder / "logs").mkdir()
    base = {key: config[key] for key in ("schema_version", "run_id")}
    with_background = config["competition"]["workers"] > 0
    with_capture = config["capture"]["scheduler"]
    status = dict(base, state="created", reason=None, started_ns=None, ended_ns=None,
                  exit_codes=dict.fromkeys(("demo", "collector", "controller", "background")),
                  lost_events={"app": None, "scheduler": None if with_capture else 0, "control": None if config["strategy"]["kind"] == "fixed" else 0,
                               "background": None if with_background else 0}, issues=[])
    write_json(folder / "config.json", config)
    write_json(folder / "status.json", status)
    write_json(folder / "summary.json", dict(base, data_origin="measurement", analysis_state="not_run",
               eligibility={"performance_comparison": False, "request_latency": False,
                            "scheduler_attribution": False, "reasons": ["analysis_not_run"]},
               metrics=None, thread_metrics=[]))
    produced = {"app_events.csv"} | ({"background.csv"} if with_background else set())
    if with_capture:
        produced.add("sched_events.csv")
    for name, spec in schema["x-csv-files"].items():
        if name not in produced:
            with (folder / name).open("w", encoding="utf-8", newline="") as stream:
                csv.writer(stream, lineterminator="\n").writerow(spec["columns"])

    processes, workers = {}, {}
    code = 0
    metadata = None
    collector = None
    with ExitStack() as resources:
        def launch(name, argv, *, wrapped=False):
            stderr = resources.enter_context((folder / f"logs/{name}.log").open("wb"))
            raw = resources.enter_context((folder / f"logs/{name}.stdout.log").open("wb"))
            process = subprocess.Popen([*argv, "--run-dir", str(folder)], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=stderr, start_new_session=True,
                                       preexec_fn=lambda: os.sched_setaffinity(0, cpus), bufsize=0)
            processes[name] = process
            worker = Worker(name, process, log, raw, base, schema, wrapped=wrapped)
            workers[name] = worker
            return worker

        try:
            log = resources.enter_context((folder / "lifecycle.jsonl").open("wb"))
            demo = launch("demo", [args.demo_bin])
            background = launch("background", args.background_command) if with_background else None
            if with_capture:
                collector = launch("collector", args.collector_command, wrapped=args.collector_sudo)
            ready = demo.expect("ready", time.monotonic() + 20)
            check_threads(ready["threads"], demo.process.pid, cpus)
            bg_ready = background.expect("ready", time.monotonic() + 20) if background else None
            metadata = make_metadata(base, ready, cpus, demo.process.pid)
            if bg_ready:
                metadata["provenance"]["component_versions"]["background"] = bg_ready.get("schema_version", VERSION)
            if collector:
                capture_ready = collector.expect("ready", time.monotonic() + 20)
                metadata["provenance"]["component_versions"]["collector"] = capture_ready["schema_version"]
            validate(metadata, "metadata", schema)
            write_json(folder / "metadata.json", metadata)
            with fixed_control(folder, config, metadata, demo.process.pid, log, status):
                start = monotonic_ns() + 500_000_000
                measurement = config["measurement"]
                window = measurement["warmup_ns"] + measurement["duration_ns"]
                if start + window > MAX_NS:
                    raise RunError("计划时间超出 64 位范围", 2)
                measurement["start_at_ns"] = start
                write_json(folder / "config.json", config)
                status.update(state="running", started_ns=start)
                write_json(folder / "status.json", status)
                if collector:
                    collector.send("start", start)
                for name, worker in workers.items():
                    if name != "collector":
                        worker.send("start", start)
                drained = demo.expect("drained", (start + window) / 1e9 + 10)
                if drained["timestamp_ns"] < start + window:
                    raise RunError("demo 在窗口结束前报告 drained")
            demo.send("stop")
            done = demo.finish()
            verify_demo_done(ready, done)
            metadata["threads"] = done["threads"]
            status["lost_events"]["app"] = module_loss(done)
            if collector:
                collector.send("stop")
                capture_done = collector.finish(timeout=40)
                capture = capture_done["details"].get("capture", {})
                if not isinstance(capture, dict) or capture.get("start_at_ns") != start:
                    raise RunError("采集器回报的共同起点与配置不一致")
                update_capture(metadata, status, capture_done, schema)
            if background:
                bg_done = background.finish()
                verify_background(bg_ready, bg_done, config)
                status["lost_events"]["background"] = module_loss(bg_done)
            write_json(folder / "metadata.json", metadata)
            status.update(state="completed", ended_ns=monotonic_ns())
            for name, process in processes.items():
                status["exit_codes"][name] = process.returncode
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
            if collector and metadata and collector.last_message and collector.last_message["event"] == "error":
                try:
                    update_capture(metadata, status, collector.last_message, schema)
                    write_json(folder / "metadata.json", metadata)
                except RunError:
                    pass
        finally:
            if collector and collector.process.poll() is None:
                # 先关管道，让 sudo 中的采集器停采、导出并移除私有实例。
                collector.process.stdin.close()
                try:
                    collector.expect("done", time.monotonic() + 15)
                except (RunError, OSError, ValueError):
                    pass
                if collector.last_message and collector.last_message["event"] in ("done", "error"):
                    try:
                        collector.process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
                if metadata and collector.last_message and collector.last_message["event"] in ("done", "error"):
                    try:
                        update_capture(metadata, status, collector.last_message, schema)
                        write_json(folder / "metadata.json", metadata)
                    except RunError:
                        pass
            for name, process in reversed(processes.items()):
                stop_process(process)
                status["exit_codes"][name] = process.returncode
            for worker in workers.values():
                worker.close()
            status["ended_ns"] = max(monotonic_ns(), status["started_ns"] or 0)
            write_json(folder / "status.json", status)
    print(folder)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(prog="frametune-runner", description="编排 Linux 上的默认和固定策略 Qt 实验")
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION} (contract {VERSION})")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--demo-bin", type=Path, default=ROOT / "build/demo/frametune-demo")
    parser.add_argument("--background-bin", type=Path, help="覆盖内置后台负载入口")
    parser.add_argument("--collector-sudo", action="store_true", help="仅通过 sudo -n 启动调度采集器")
    args = parser.parse_args(argv)
    if sys.platform != "linux":
        print("runner 只支持 Linux 目标机", file=sys.stderr)
        return 3
    try:
        schema = _read_json(SCHEMA_PATH)
        config = _read_json(args.config)
        validate(config, "config", schema, 2)
        if (config["data_origin"] != "measurement" or
                config["measurement"]["start_at_ns"] is not None or
                config["workload"]["profile"] not in ("light", "heavy") or
                config["workload"]["scene_id"] != "waveform-v1"):
            raise RunError("仅支持 measurement 且起点为 null 的 waveform-v1 轻/重档", 2)
        if config["strategy"]["kind"] == "fixed" and not all(config["frozen"].values()):
            raise RunError("固定策略要求工作量、目标和实验协议已冻结", 2)
        config["run_id"] = f'{config["run_id"][:64]}-{uuid.uuid4().hex[:12]}'
        cpus = set(config["execution"]["cpus"])
        if not cpus <= os.sched_getaffinity(0):
            raise RunError("请求的 CPU 不在 runner 可用范围内", 3)
        config["execution"]["cpus"] = sorted(cpus)
        args.background_command = [sys.executable, ROOT / "bin/frametune-background"]
        if args.background_bin is not None:
            if not shutil.which(str(args.background_bin.resolve())):
                raise RunError(f"找不到可执行后台负载：{args.background_bin}", 3)
            args.background_command = [args.background_bin.resolve()]
        args.collector_command = [sys.executable, ROOT / "bin/frametune-collector"]
        if args.collector_sudo and config["capture"]["scheduler"]:
            sudo = shutil.which("sudo")
            if sudo is None:
                raise RunError("找不到 sudo", 3)
            args.collector_command[:0] = [sudo, "-n", "--"]
        args.demo_bin = args.demo_bin.resolve()
        if shutil.which(str(args.demo_bin)) is None:
            raise RunError(f"找不到可执行 demo：{args.demo_bin}", 3)
    except (RunError, OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return exc.code if isinstance(exc, RunError) else 2

    received_signal = False

    def interrupted(signum, _frame):
        nonlocal received_signal
        # 首次中断触发清理，后续信号不打断正在执行的恢复。
        if not received_signal:
            received_signal = True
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
