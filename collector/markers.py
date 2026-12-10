"""用实例内的标记配对两个时钟数轴；不判定是否已对齐。"""

import json
import os

from .tracefs import atomic_output

MARKER_NAME = "sched_trace.clock.json"


def sweep(trace, cpus, phase, capture, now_ns):
    markers = capture.setdefault("clock_markers", [])
    issues = capture.setdefault("clock_marker_issues", [])
    try:
        original = os.sched_getaffinity(0)
        with (trace.path / "trace_marker").open("wb", buffering=0) as stream:
            try:
                for cpu in sorted(cpus):
                    if cpu not in original:
                        issues.append(f"{phase}：CPU {cpu} 不在采集器原亲和性内")
                        continue
                    token = f"frametune-clock:{trace.path.name}:{phase}:{cpu}"
                    line = f"{token}\n".encode("ascii")
                    try:
                        os.sched_setaffinity(0, {cpu})
                        before = now_ns()
                        written = stream.write(line)
                        after = now_ns()
                        if written != len(line):
                            raise OSError(f"标记只写入 {written}/{len(line)} 字节")
                    except OSError as exc:
                        issues.append(f"{phase}：CPU {cpu} 标记写入失败：{exc}")
                        continue
                    markers.append({"token": token, "phase": phase, "requested_cpu": cpu,
                                    "mono_before_ns": before, "mono_after_ns": after, "observations": []})
            finally:
                os.sched_setaffinity(0, original)
    except (AttributeError, OSError) as exc:
        issues.append(f"{phase}：无法完成时钟标记或恢复采集器亲和性：{exc}")


def write_evidence(run_dir, base, trace, capture):
    with atomic_output(run_dir / MARKER_NAME, "w") as output:
        json.dump(dict(base, app_clock="CLOCK_MONOTONIC", trace_clock=trace.clock, state="unverified",
                       collector_pid=os.getpid(), markers=capture.get("clock_markers", []),
                       issues=capture.get("clock_marker_issues", [])), output, ensure_ascii=False, indent=2)
        output.write("\n")
