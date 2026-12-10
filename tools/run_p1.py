#!/usr/bin/env python3
"""生成并串行执行 P1 的 K3/K4 预设采样计划。"""

import argparse
import copy
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUEST_LOCK = Path("/tmp/frametune-guest-experiment.lock")
PROFILES = ("light", "heavy")
VERSION = 1


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.replace(path)


def build_plan(phase):
    configs = {}
    order = []
    for profile in PROFILES:
        baseline = read_json(ROOT / "configs" / f"k0-{profile}.json")
        if (baseline["workload"]["profile"] != profile or not baseline["frozen"]["workload"] or
                baseline["strategy"]["kind"] != "default" or baseline["strategy"]["target_nice"] is not None or
                baseline["execution"]["cpus"] != [0, 1, 2, 3]):
            raise ValueError(f"K0 {profile} 的冻结工作量、默认策略或 CPU 范围不符合 P1")
        for block in range(1, 4):
            if phase == "k3":
                conditions = [(False, 0), (True, 0)]
                if block % 2 == 0:
                    conditions.reverse()
            else:
                workers = (0, 4, 8)
                conditions = [(True, workers[(block - 1 + offset) % len(workers)]) for offset in range(len(workers))]
            for position, (capture, workers) in enumerate(conditions, 1):
                suffix = ("on" if capture else "off") if phase == "k3" else f"w{workers}"
                config_id = f"{phase}-{profile}-{block}-{suffix}"
                path = f"configs/{config_id}.json"
                config = copy.deepcopy(baseline)
                config.update(run_id=config_id)
                config["measurement"] = {"start_at_ns": None, "warmup_ns": 2_000_000_000,
                                         "duration_ns": (20 if phase == "k3" else 30) * 1_000_000_000}
                config["capture"]["scheduler"] = capture
                config["competition"]["workers"] = workers
                config["frozen"].update(targets=False, protocol=False)
                order.append({"seq": len(order) + 1, "profile": profile, "block": block, "position": position,
                              "scheduler": capture, "workers": workers, "config_id": config_id, "config": path})
                configs[path] = config
    return {"plan_version": VERSION, "phase": phase, "order": order}, configs


def materialize(batch, plan, configs):
    if batch.exists():
        if read_json(batch / "plan.json") != plan or any(read_json(batch / p) != c for p, c in configs.items()):
            raise ValueError("现有计划或配置与冻结预设不一致，请使用新目录")
        return
    batch.mkdir(parents=True, mode=0o700)
    (batch / "configs").mkdir()
    for path, config in configs.items():
        write_json(batch / path, config)
    write_json(batch / "plan.json", plan)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def journal(stream, entry, state, **fields):
    stream.write(json.dumps(dict(entry, state=state, utc=utc_now(), **fields), ensure_ascii=False) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def run_directory(root, config_id, log, previous, *, accept_unannounced=False):
    # runner 的 stdout 是正式目录；若 runner 中断未打印，仍可识别唯一的同前缀产物。
    pattern = re.compile(re.escape(config_id) + r"-[0-9a-f]{12}")
    paths = [p for p in root.iterdir() if p.name not in previous and pattern.fullmatch(p.name) and p.is_dir()]
    if len(paths) != 1:
        return None
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
    if not accept_unannounced and (not lines or Path(lines[-1]) != paths[0]):
        return None
    return paths[0]


def check_result(run_dir):
    if run_dir is None:
        return "无法确认 runner 输出的运行目录"
    try:
        status = read_json(run_dir / "status.json")
        config = read_json(run_dir / "config.json")
        if status["run_id"] != run_dir.name or config["run_id"] != run_dir.name:
            return "实际 run_id 与运行目录不一致"
        if status["state"] != "completed" or status["issues"]:
            return "运行未完成或 status.issues 非空"
        if not all(type(status["lost_events"][key]) is int and status["lost_events"][key] == 0
                   for key in ("app", "scheduler", "control", "background")):
            return "至少一个事件流有丢失或丢失量未知"
    except (OSError, KeyError, TypeError, ValueError) as exc:
        return f"无法核对 runner 产物：{exc}"
    return None


@contextmanager
def forward_interrupts():
    state = {"signal": None, "child": None}

    def forward(signum, _frame):
        if state["signal"] is None:
            state["signal"] = signum
            if state["child"] is not None:
                state["child"].send_signal(signum)

    saved = {sig: signal.signal(sig, forward) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield state
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)


def remaining_entries(path, plan):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    index = 0
    attempt = 1
    for pair in range(0, len(rows), 2):
        if pair + 1 == len(rows) or index == len(plan["order"]):
            raise ValueError("批次日志不完整，请检查原始运行后再安排复跑")
        start, end = rows[pair:pair + 2]
        entry = plan["order"][index]
        if (start["state"] != "started" or end["state"] not in ("failed", "completed") or
                any(row[key] != value for row in (start, end) for key, value in entry.items()) or
                any(row["attempt"] != attempt for row in (start, end))):
            raise ValueError("批次日志与预设顺序不一致")
        if end["state"] == "completed":
            index += 1
            attempt = 1
        else:
            attempt += 1
    return plan["order"][index:], attempt


def execute(args, batch, plan, evidence):
    with args.lock_file.open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(f"采样机已被占用：{args.lock_file}") from exc
        run_root, logs, history = (batch / name for name in ("runs", "logs", "runs.jsonl"))
        shared = [sys.executable, str(args.runner.resolve()), "--output-root", str(run_root), "--collector-sudo"]
        if args.demo_bin is not None:
            shared += ["--demo-bin", str(args.demo_bin.resolve())]
        receipt = batch / "execution.json"
        invocation = {"argv_prefix": shared, "k3_pass_evidence": evidence, "lock_file": str(args.lock_file.resolve())}
        if args.resume:
            if read_json(receipt) != invocation:
                raise ValueError("复跑必须使用原 runner 参数、客体锁和 K3 结论")
            remaining, attempt = remaining_entries(history, plan)
        else:
            if any(path.exists() for path in (run_root, logs, history, receipt)):
                raise ValueError("此计划已执行过；可用 --resume 从首个未完成轮继续")
            run_root.mkdir()
            logs.mkdir()
            write_json(receipt, invocation)
            remaining, attempt = plan["order"], 1
        with history.open("a" if args.resume else "x", encoding="utf-8") as stream, forward_interrupts() as interrupts:
            for entry in remaining:
                if interrupts["signal"]:
                    return 128 + interrupts["signal"]
                prefix = f"{entry['seq']:02d}-{entry['config_id']}-try{attempt}"
                out, err = (logs / f"{prefix}.{kind}.log" for kind in ("stdout", "stderr"))
                print(f"[{entry['seq']}/{len(plan['order'])}] {entry['config_id']}", flush=True)
                previous = {path.name for path in run_root.iterdir()}
                journal(stream, entry, "started", attempt=attempt, run_id=None)
                code, reason = None, None
                try:
                    with out.open("wb") as stdout, err.open("wb") as stderr:
                        # runner 继承锁；即使编排器异常消失，活动采样也继续独占机器。
                        with subprocess.Popen([*shared, "--config", str(batch / entry["config"])],
                                              stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                                              pass_fds=(lock.fileno(),), start_new_session=True) as child:
                            interrupts["child"] = child
                            if interrupts["signal"]:
                                child.send_signal(interrupts["signal"])
                            code = child.wait()
                            interrupts["child"] = None
                except OSError as exc:
                    reason = str(exc)
                if interrupts["signal"]:
                    reason = f"收到信号 {interrupts['signal']}，已等待 runner 退出"
                actual = run_directory(run_root, entry["config_id"], out, previous,
                                       accept_unannounced=bool(code or reason))
                reason = reason or (f"runner 退出码为 {code}" if code else check_result(actual))
                journal(stream, entry, "failed" if reason else "completed", attempt=attempt, runner_exit_code=code,
                        run_id=actual.name if actual else None, run_dir=str(actual) if actual else None, reason=reason)
                if reason:
                    print(f"{entry['config_id']}：{reason}；详见 {err}", file=sys.stderr)
                    return 128 + interrupts["signal"] if interrupts["signal"] else 5
                attempt = 1
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("k3", "k4"))
    parser.add_argument("--output-root", type=Path, required=True, help="本次批次目录，可复用尚未执行的同一计划")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan-only", action="store_true", help="只写计划和配置，不获取客体锁、不启动 runner")
    mode.add_argument("--resume", action="store_true", help="保留历史，从首个未完成轮继续")
    parser.add_argument("--runner", type=Path, default=ROOT / "bin/frametune-runner", help="runner Python 入口")
    parser.add_argument("--demo-bin", type=Path, help="传给 runner 的 demo 程序")
    parser.add_argument("--lock-file", type=Path, default=GUEST_LOCK, help="采样机的独占锁")
    parser.add_argument("--k3-passed", type=Path, metavar="EVIDENCE", help="analyze.p1 生成的 K3 通过报告；实跑 K4 必填")
    args = parser.parse_args(argv)
    batch = args.output_root.resolve()
    evidence = None
    try:
        if args.phase == "k4" and not args.plan_only:
            if args.k3_passed is None:
                raise ValueError("K4 实跑要求操作者用 --k3-passed 指定已通过 K3 的结论文件")
            path = args.k3_passed.resolve()
            content = path.read_bytes()
            report = json.loads(content)
            if not isinstance(report, dict) or report.get("phase") != "k3" or report.get("passed") is not True:
                raise ValueError("K3 结论未通过，不能启动 K4")
            evidence = {"path": str(path), "sha256": hashlib.sha256(content).hexdigest()}
        plan, configs = build_plan(args.phase)
        if args.resume and not (batch / "plan.json").is_file():
            raise ValueError("找不到要复跑的原计划")
        materialize(batch, plan, configs)
        print(f"{batch / 'plan.json'}：{len(plan['order'])} 轮", flush=True)
        return 0 if args.plan_only else execute(args, batch, plan, evidence)
    except (OSError, KeyError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
