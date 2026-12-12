"""固定任务算法与单 worker 的采样。"""

import os
import signal
import time
from pathlib import Path

ALGORITHM = "lcg64-v1"
MASK = (1 << 64) - 1
MULTIPLIER = 6364136223846793005
INCREMENT = 1442695040888963407
INTERVAL_NS = 100_000_000
CHUNK_ITERATIONS = 256
CONTROL_POLL_NS = 2_000_000


def now_ns():
    return time.clock_gettime_ns(time.CLOCK_MONOTONIC)


def iterate(state, iterations):
    for _ in range(iterations):
        state = (state * MULTIPLIER + INCREMENT) & MASK
    return state


class Samples:
    def __init__(self, start, end, emit):
        self.start = start
        self.end = end
        self.boundary = min(start + INTERVAL_NS, end)
        self.emit = emit
        self.count = self.checksum = 0
        self.total_count = self.total_checksum = 0
        self.last_completion = start - 1

    def _write(self, end):
        self.emit((self.start, end, self.count, f"{self.checksum:016x}"))
        self.start = end
        self.count = self.checksum = 0

    def advance(self, observed):
        # 区间固定在共同采样轴；即便没有完成任务也输出零计数行。
        while self.start < self.end and self.boundary <= observed:
            self._write(self.boundary)
            self.boundary = min(self.start + INTERVAL_NS, self.end)

    def complete(self, observed, result):
        self.advance(observed)
        if self.start <= observed < self.end:
            self.count += 1
            self.checksum = (self.checksum + result) & MASK
            self.total_count += 1
            self.total_checksum = (self.total_checksum + result) & MASK
            self.last_completion = observed

    def close(self, observed):
        # 同一时钟刻度内先完成后停止时，右端至少比该完成时刻大 1 ns。
        end = min(self.end, max(observed, self.last_completion + 1))
        self.advance(end)
        if self.start < end:
            self._write(end)


def stop_requested(channel, timeout=0):
    try:
        return channel.poll(timeout) and channel.recv() == ("stop", None)
    except EOFError:
        return True


def competition_mode(competition):
    competition = competition or {}
    mode = competition.get("mode", "continuous")
    work_ns = competition.get("burst_work_ns", 20_000_000)
    idle_ns = competition.get("burst_idle_ns", 80_000_000)
    phase_stride_ns = competition.get("phase_stride_ns", 0)
    if mode not in ("continuous", "periodic"):
        raise ValueError(f"未知后台负载模式：{mode}")
    if work_ns < 1 or idle_ns < 0 or phase_stride_ns < 0:
        raise ValueError("后台 burst 参数无效")
    return mode, work_ns, idle_ns, phase_stride_ns


def busy_intervals(start, end, origin, work_ns, idle_ns, phase_ns):
    """返回按共同起点固定相位的半开工作区间。"""
    cycle_ns = work_ns + idle_ns
    first_busy = origin + phase_ns
    cursor = start
    while cursor < end:
        if cursor < first_busy:
            cursor = min(end, first_busy)
            continue
        cycle_index = max(0, (cursor - first_busy) // cycle_ns)
        cycle_start = first_busy + cycle_index * cycle_ns
        busy_start = max(cursor, cycle_start)
        busy_end = min(end, cycle_start + work_ns)
        if busy_start < busy_end:
            yield busy_start, busy_end
        cursor = max(cursor, cycle_start + cycle_ns)


def wait_until_or_stop(channel, deadline):
    while True:
        observed = now_ns()
        if observed >= deadline:
            return False
        if stop_requested(channel, min((deadline - observed) / 1e9, 0.05)):
            return True


def run_mode(channel, start, end, origin, seed, iterations, samples, competition, worker_id):
    mode, work_ns, idle_ns, phase_stride_ns = competition_mode(competition)
    if mode == "continuous":
        return run_phase(channel, end, seed, iterations, samples)

    first = last = None
    phase_ns = phase_stride_ns * worker_id
    for index, (busy_start, busy_end) in enumerate(
            busy_intervals(start, end, origin, work_ns, idle_ns, phase_ns)):
        if wait_until_or_stop(channel, busy_start):
            return first, now_ns(), True
        segment_first, segment_last, stopped = run_phase(
            channel, busy_end, seed ^ (index * 0x9E3779B97F4A7C15), iterations, samples)
        if first is None:
            first = segment_first
        if segment_last is not None:
            last = segment_last
        if stopped:
            return first, segment_last, True
    if wait_until_or_stop(channel, end):
        return first, now_ns(), True
    return first, now_ns(), False


def run_phase(channel, deadline, seed, iterations, samples=None):
    state = seed
    remaining = iterations
    first = None
    next_check = 0
    observed = now_ns()
    while observed < deadline:
        if observed >= next_check:
            if stop_requested(channel):
                return first, now_ns(), True
            next_check = observed + CONTROL_POLL_NS
            observed = now_ns()
        if samples and observed >= samples.boundary:
            samples.advance(observed)
            observed = now_ns()
        if observed >= deadline:
            break
        if first is None:
            first = observed
        # 每项任务固定步数。长任务只在小块之间检查时钟和停止，半成品不入账。
        chunk = min(remaining, CHUNK_ITERATIONS)
        state = iterate(state, chunk)
        remaining -= chunk
        observed = now_ns()
        if not remaining and observed < deadline:
            if samples:
                samples.complete(observed, state)
                observed = now_ns()
            remaining = iterations
    return first, observed, False


def scheduling_facts():
    proc = Path("/proc/self")
    cgroup = (proc / "cgroup").read_text(encoding="utf-8").strip()
    try:
        autogroup = (proc / "autogroup").read_text(encoding="utf-8").strip() or None
    except OSError:
        autogroup = None
    return {"cgroup": cgroup, "autogroup": autogroup}


def worker(channel, worker_id, cpus, iterations, competition=None):
    # 父进程处理整个进程组的停止信号，并通过管道统一停止子进程。
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    facts = {"worker_id": worker_id, "pid": os.getpid()}
    boundaries = dict.fromkeys(("actual_start_ns", "actual_end_ns", "actual_sample_start_ns",
                                "actual_sample_end_ns"))
    try:
        os.sched_setaffinity(0, cpus)
        actual_cpus = os.sched_getaffinity(0)
        if actual_cpus != set(cpus):
            raise ValueError(f"CPU 亲和性回读不符：{sorted(actual_cpus)}")
        facts["cpus"] = sorted(actual_cpus)
        channel.send(("ready", dict(facts, **scheduling_facts())))
        command, plan = channel.recv()
        samples = None
        if command == "start":
            start, sample_start, end = plan
            observed = now_ns()
            while observed < start:
                if stop_requested(channel, min((start - observed) / 1e9, 0.05)):
                    break
                observed = now_ns()
            else:
                seed = worker_id + 1
                stopped = False
                if start < sample_start and observed < sample_start:
                    first, last, stopped = run_mode(
                        channel, start, sample_start, start, seed, iterations,
                        None, competition, worker_id)
                    boundaries.update(actual_start_ns=first, actual_end_ns=last if first is not None else None)
                if not stopped:
                    # 重新从同一 seed 开始，采样校验值不依赖预热完成量。
                    samples = Samples(sample_start, end, lambda row: channel.send(("row", row)))
                    first, last, _ = run_mode(
                        channel, sample_start, end, start, seed, iterations,
                        samples, competition, worker_id)
                    samples.close(last if last is not None else now_ns())
                    if first is not None:
                        if boundaries["actual_start_ns"] is None:
                            boundaries["actual_start_ns"] = first
                        boundaries.update(actual_end_ns=last, actual_sample_start_ns=first,
                                          actual_sample_end_ns=last)
        # 退出前重新读取，保留运行期间发生的组调度变化。
        channel.send(("done", dict(facts, **boundaries, **scheduling_facts(),
                                  completed_tasks=samples.total_count if samples else 0,
                                  checksum=f"{samples.total_checksum if samples else 0:016x}")))
    except (EOFError, BrokenPipeError):
        # 父进程已退出，不留下仍在执行负载的子进程。
        pass
    except (OSError, ValueError) as exc:
        channel.send(("error", f"worker {worker_id}: {exc}"))
        raise SystemExit(1) from None
    finally:
        channel.close()
