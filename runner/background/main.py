"""后台负载入口、控制协议与 CSV 导出。"""

import argparse
import csv
import json
import multiprocessing
import os
import re
import signal
import sys
import tempfile
from multiprocessing.connection import wait
from pathlib import Path

from tools.validate_run import SCHEMA_PATH, _check_schema, _read_json, _reject_constant, _unique_object

from .workload import ALGORITHM, INTERVAL_NS, now_ns, worker

VERSION = "1.0.0"
MAX_NS = (1 << 63) - 1
MAX_WORKERS = 256
MAX_COMMAND_BYTES = 4096
READY_TIMEOUT_NS = 15_000_000_000
CLEANUP_TIMEOUT_NS = 5_000_000_000
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")


def reject_float(value):
    raise ValueError(f"纳秒和计数等数值字段必须用十进制整数：{value}")


def parse_json(text):
    return json.loads(text, parse_constant=_reject_constant, parse_float=reject_float,
                      object_pairs_hook=_unique_object)


def validate(value, definition, schema):
    errors = []
    _check_schema(value, definition, schema, definition, errors)
    if errors:
        raise ValueError(errors[0])


def emit(run_id, event, details):
    message = dict(schema_version=VERSION, run_id=run_id, module="background", event=event,
                   timestamp_ns=now_ns(), pid=os.getpid(), details=details, threads=[])
    print(json.dumps(message, ensure_ascii=False), flush=True)


class Background:
    def __init__(self, config, schema, config_path, output):
        self.config = config
        self.schema = schema
        self.config_path = config_path
        self.output = output
        self.run_id = config["run_id"]
        self.cpus = sorted(config["execution"]["cpus"])
        self.worker_count = config["competition"]["workers"]
        self.iterations = config["competition"]["task_iterations"]
        self.channels = {}
        self.processes = []
        self.ready = {}
        self.results = {}
        self.running = None
        self.stop = None
        self.failure = None
        self.signal = None
        self.seq = 0
        self.input = bytearray()
        self.stdin = sys.stdin.fileno()
        self.context = multiprocessing.get_context("spawn")

    def launch(self):
        for worker_id in range(self.worker_count):
            if self.signal:
                break
            parent, child = self.context.Pipe()
            process = self.context.Process(
                target=worker,
                args=(child, worker_id, self.cpus, self.iterations, self.config["competition"]))
            try:
                process.start()
            except BaseException:
                parent.close()
                raise
            finally:
                child.close()
            self.channels[parent] = worker_id
            self.processes.append(process)

    def on_signal(self, signum, _frame):
        self.signal = signal.Signals(signum).name

    def request_stop(self, reason):
        self.stdin = None
        if self.stop is None and (self.failure or self.running is None or now_ns() < self.running[-1]):
            self.stop = reason
            for channel in self.channels:
                try:
                    channel.send(("stop", None))
                except (BrokenPipeError, ConnectionResetError):
                    pass

    def command(self, line):
        message = parse_json(line.decode("utf-8"))
        validate(message, "command", self.schema)
        if message["run_id"] != self.run_id:
            raise ValueError("命令 run_id 与配置不一致")
        if message["command"] == "stop":
            self.request_stop("stop")
            return
        if len(self.ready) != self.worker_count or self.running is not None:
            raise ValueError("start 必须在 ready 后发送，且只能发送一次")
        start = message["start_at_ns"]
        if start <= now_ns():
            raise ValueError("错过共同 start_at_ns")
        final = parse_json(self.config_path.read_text(encoding="utf-8"))
        validate(final, "config", self.schema)
        measurement = self.config["measurement"]
        prior = measurement["start_at_ns"]
        expected = dict(self.config, measurement=dict(measurement, start_at_ns=start))
        if final != expected or (prior is not None and prior != start):
            raise ValueError("最终配置与 start 命令或初始配置不一致")
        sample_start = start + measurement["warmup_ns"]
        end = sample_start + measurement["duration_ns"]
        if end > MAX_NS:
            raise ValueError("计划窗口超出 64 位范围")
        if start <= now_ns():
            raise ValueError("核对最终配置时错过共同 start_at_ns")
        self.running = (start, sample_start, end)
        for channel in self.channels:
            if start <= now_ns():
                raise ValueError("广播 start 时错过共同 start_at_ns")
            channel.send(("start", self.running))

    def read_stdin(self):
        chunk = os.read(self.stdin, MAX_COMMAND_BYTES)
        if not chunk:
            if self.input:
                raise ValueError("stdin 存在未换行结束的命令")
            self.request_stop("stdin_eof")
            return
        self.input.extend(chunk)
        while self.stdin is not None:
            end = self.input.find(b"\n")
            if end == -1:
                if len(self.input) > MAX_COMMAND_BYTES:
                    raise ValueError("stdin 命令过长")
                break
            if end > MAX_COMMAND_BYTES:
                raise ValueError("stdin 命令过长")
            line = bytes(self.input[:end])
            del self.input[:end + 1]
            self.command(line)

    def read_worker(self, channel):
        worker_id = self.channels[channel]
        try:
            kind, payload = channel.recv()
        except (EOFError, ConnectionResetError):
            del self.channels[channel]
            channel.close()
            if worker_id not in self.results and not self.failure:
                raise ValueError(f"worker {worker_id} 未报告结果即退出") from None
            return
        if kind == "error":
            raise ValueError(payload)
        if kind == "ready":
            self.ready[worker_id] = payload
        elif kind == "done":
            self.results[worker_id] = payload
        else:
            start, end, count, checksum = payload
            self.seq += 1
            self.output.writerow((VERSION, self.run_id, self.seq, end, worker_id,
                                  self.ready[worker_id]["pid"], start, count, self.iterations, checksum))

    def facts(self):
        competition = self.config["competition"]
        return dict(algorithm=ALGORITHM, worker_count=self.worker_count, cpus=self.cpus,
                    task_iterations=self.iterations, interval_ns=INTERVAL_NS,
                    mode=competition.get("mode", "continuous"),
                    burst_work_ns=competition.get("burst_work_ns", 20_000_000),
                    burst_idle_ns=competition.get("burst_idle_ns", 80_000_000),
                    phase_stride_ns=competition.get("phase_stride_ns", 0))

    def collect(self):
        startup_deadline = now_ns() + READY_TIMEOUT_NS
        cleanup_deadline = None
        reported_ready = False
        while True:
            if self.signal:
                self.request_stop(self.signal)
            if not reported_ready and len(self.ready) == self.worker_count and not self.stop:
                emit(self.run_id, "ready", dict(self.facts(), workers=[self.ready[i] for i in sorted(self.ready)]))
                reported_ready = True
            current = now_ns()
            if self.stop:
                if not self.channels:
                    break
                if cleanup_deadline is None:
                    cleanup_deadline = current + CLEANUP_TIMEOUT_NS
                if current >= cleanup_deadline:
                    self.failure = self.failure or "停止后有 worker 未退出"
                    break
            elif self.running and current >= self.running[-1]:
                if not self.channels:
                    break
                if current >= self.running[-1] + CLEANUP_TIMEOUT_NS:
                    self.failure = "采样结束后有 worker 未退出"
                    self.request_stop("error")
            elif not reported_ready and current >= startup_deadline:
                self.failure = "等待 worker 就绪超时"
                self.request_stop("error")

            sources = list(self.channels)
            if self.stdin is not None:
                sources.append(self.stdin)
            for source in wait(sources, timeout=0.05):
                try:
                    if isinstance(source, int):
                        self.read_stdin()
                    else:
                        self.read_worker(source)
                except (OSError, ValueError) as exc:
                    self.failure = self.failure or str(exc)
                    self.request_stop("error")

    def reap(self):
        for channel in self.channels:
            channel.close()
        deadline = now_ns() + CLEANUP_TIMEOUT_NS
        for process in self.processes:
            process.join(timeout=max(0, (deadline - now_ns()) / 1e9))
            if process.is_alive():
                process.kill()
                process.join()
            if process.exitcode:
                self.failure = self.failure or f"worker PID {process.pid} 退出码：{process.exitcode}"
            process.close()

    def run(self):
        try:
            try:
                self.launch()
            except (OSError, RuntimeError) as exc:
                self.failure = f"无法启动 worker：{exc}"
                self.request_stop("error")
            self.collect()
        finally:
            self.reap()
        if self.failure:
            raise ValueError(self.failure)
        start, sample_start, end = self.running or (None, None, None)
        return dict(self.facts(), reason=self.stop or "window_ended", lost_events=0,
                    start_at_ns=start, sample_start_ns=sample_start, sample_end_ns=end,
                    workers=[self.results[i] for i in sorted(self.results)])


def run_background(run_dir, config, schema):
    if not sys.platform.startswith("linux"):
        raise ValueError("后台负载需要 Linux CPU 亲和性")
    if config["competition"]["workers"] > MAX_WORKERS:
        raise ValueError(f"worker 数超过本实现上限 {MAX_WORKERS}")
    if not set(config["execution"]["cpus"]) <= os.sched_getaffinity(0):
        raise ValueError("配置的 CPU 范围超出进程允许的亲和性")
    columns = schema["x-csv-files"]["background.csv"]["columns"]
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=run_dir,
                                     prefix=".background-", delete=False) as stream:
        previous = {}
        try:
            output = csv.writer(stream, lineterminator="\n")
            background = Background(config, schema, run_dir / "config.json", output)
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous[sig] = signal.signal(sig, background.on_signal)
            output.writerow(columns)
            return background.run()
        finally:
            try:
                # 即使协议或子进程出错，也保留已经收到的完整区间。
                stream.close()
                os.replace(stream.name, run_dir / "background.csv")
            finally:
                for sig, handler in previous.items():
                    signal.signal(sig, handler)


def main():
    parser = argparse.ArgumentParser(description="运行 FrameTune 可计数后台负载")
    parser.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args()
    run_id = None
    try:
        config = parse_json((args.run_dir / "config.json").read_text(encoding="utf-8"))
        if isinstance(config, dict) and isinstance(config.get("run_id"), str) and RUN_ID.fullmatch(config["run_id"]):
            run_id = config["run_id"]
        if run_id is None:
            raise ValueError("配置缺少有效 run_id")
        schema = _read_json(SCHEMA_PATH)
        validate(config, "config", schema)
        details = run_background(args.run_dir, config, schema)
        emit(run_id, "done", details)
        return 0
    except (ValueError, OSError) as exc:
        print(f"background: {exc}", file=sys.stderr)
        if run_id is not None:
            try:
                emit(run_id, "error", {"message": str(exc)})
            except BrokenPipeError:
                pass
        return 1
