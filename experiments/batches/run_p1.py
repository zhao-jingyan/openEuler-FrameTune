#!/usr/bin/env python3
"""生成并串行执行 K3、K4、K5、F0a、F0b 的预设采样计划。"""

import argparse
import copy
import fcntl
import hashlib
import json
import os
import random
import re
import signal
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from itertools import permutations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GUEST_LOCK = Path("/tmp/frametune-guest-experiment.lock")
PROFILES = ("light", "heavy")
VERSION = 1
F0B_SEED = 2026121102
F0B_BLOCKS = 5
F0B_NICE = {"default": None, "render-5": -5, "render-10": -10}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.replace(path)


def read_evidence(path):
    path = path.resolve()
    content = path.read_bytes()
    return json.loads(content), {"path": str(path), "sha256": hashlib.sha256(content).hexdigest()}


def build_plan(phase):
    configs = {}
    order = []
    fixed_protocol = phase in ("f0a", "f0b")
    heavy_only = phase == "k5" or fixed_protocol
    profiles = ("heavy",) if heavy_only else PROFILES
    plan = {"plan_version": VERSION, "phase": phase, "order": order}
    if phase == "f0b":
        rng = random.Random(F0B_SEED)
        # 六种顺序各用至多一次。抽五种后，每个条件在各位置出现一或两次。
        block_orders = sorted(permutations(F0B_NICE), key=lambda _: rng.random())[:F0B_BLOCKS]
        # 区组内三个策略共用一个输入种子，区组间使用独立种子以便配对并降低顺序偏差。
        seed_rng = random.Random(F0B_SEED ^ 0x5F0B)
        block_seeds = [seed_rng.randrange(0, 2**31) for _ in range(F0B_BLOCKS)]
        plan.update(seed=F0B_SEED, blocks=F0B_BLOCKS, default_nice=0, block_seeds=block_seeds)
    for profile in profiles:
        baseline = read_json(ROOT / "configs" / f"k0-{profile}.json")
        if (baseline["workload"]["profile"] != profile or not baseline["frozen"]["workload"] or
                baseline["strategy"]["kind"] != "default" or baseline["strategy"]["target_nice"] is not None or
                baseline["execution"]["cpus"] != [0, 1, 2, 3]):
            raise ValueError(f"K0 {profile} 的冻结工作量、默认策略或 CPU 范围不符合 P1")
        if heavy_only and baseline["workload"]["update_period_ns"] != 20_000_000:
            raise ValueError(f"{phase.upper()} 要求 K0 重档使用冻结的 50 Hz 更新频率")
        for block in range(1, plan.get("blocks", 3) + 1):
            if phase == "f0b":
                conditions = [(name, True, 4) for name in block_orders[block - 1]]
            elif phase == "k3":
                conditions = [("off", False, 0), ("on", True, 0)]
                if block % 2 == 0:
                    conditions.reverse()
            else:
                if phase == "f0a":
                    conditions = [(name, True, 4) for name in ("default", "gui", "render")]
                else:
                    conditions = [(f"w{workers}", True, workers) for workers in (0, 4, 8)]
                # 每种条件在三个区组各占一次首位、中间位和末位。
                conditions = conditions[block - 1:] + conditions[:block - 1]
            for position, (condition, capture, workers) in enumerate(conditions, 1):
                config_id = f"{phase}-{profile}-{block}-{condition}"
                path = f"configs/{config_id}.json"
                config = copy.deepcopy(baseline)
                config.update(run_id=config_id)
                if phase == "f0b":
                    config["workload"]["seed"] = block_seeds[block - 1]
                config["measurement"] = {"start_at_ns": None, "warmup_ns": 2_000_000_000,
                                         "duration_ns": (20 if phase == "k3" else 30) * 1_000_000_000}
                config["capture"]["scheduler"] = capture
                config["competition"]["workers"] = workers
                entry = {"seq": len(order) + 1, "profile": profile, "block": block, "position": position,
                         "scheduler": capture, "workers": workers, "config_id": config_id, "config": path}
                config["frozen"].update(targets=fixed_protocol, protocol=fixed_protocol)
                if fixed_protocol:
                    strategy = config["strategy"]
                    if condition != "default":
                        if phase == "f0b":
                            strategy.update(kind="fixed", target_roles=["render"], target_nice=F0B_NICE[condition])
                        else:
                            strategy.update(kind="fixed", target_roles=[condition], target_nice=-5)
                    entry.update(condition=condition, target_roles=strategy["target_roles"],
                                 target_nice=strategy["target_nice"])
                order.append(entry)
                configs[path] = config
    return plan, configs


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
    if plan["phase"] == "f0b" and os.getpriority(os.PRIO_PROCESS, 0) != plan["default_nice"]:
        raise ValueError("F0b 要求编排器以默认 nice 0 启动")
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
        invocation = {"argv_prefix": shared, **evidence, "lock_file": str(args.lock_file.resolve())}
        if args.resume:
            if read_json(receipt) != invocation:
                prerequisite = {"f0a": "K5 结论", "f0b": "K5 结论和 F0a 报告"}.get(plan["phase"], "K3 结论")
                raise ValueError(f"复跑必须使用原 runner 参数、客体锁和 {prerequisite}")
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
    parser.add_argument("phase", choices=("k3", "k4", "k5", "f0a", "f0b"))
    parser.add_argument("--output-root", type=Path, required=True, help="本次批次目录，可复用尚未执行的同一计划")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan-only", action="store_true", help="只写计划和配置，不获取客体锁、不启动 runner")
    mode.add_argument("--resume", action="store_true", help="保留历史，从首个未完成轮继续")
    parser.add_argument("--runner", type=Path, default=ROOT / "bin/frametune-runner", help="runner Python 入口")
    parser.add_argument("--demo-bin", type=Path, help="传给 runner 的 demo 程序")
    parser.add_argument("--lock-file", type=Path, default=GUEST_LOCK, help="采样机的独占锁")
    parser.add_argument("--k3-passed", type=Path, metavar="EVIDENCE",
                        help="experiments.analysis.p1 生成的 K3 通过报告；实跑 K4、K5 必填")
    parser.add_argument("--k5-passed", type=Path, metavar="EVIDENCE",
                        help="experiments.analysis.submit_chain 生成的 K5 A-R 报告；F0a、F0b 实跑必填")
    parser.add_argument("--f0a-report", type=Path, metavar="EVIDENCE",
                        help="experiments.analysis.submit_chain 生成的完整 F0a 位置对照报告；F0b 实跑必填")
    args = parser.parse_args(argv)
    batch = args.output_root.resolve()
    evidence = {"k3_pass_evidence": None} if args.phase == "k3" else {}
    phase = {"f0a": "F0a", "f0b": "F0b"}.get(args.phase, args.phase.upper())
    try:
        if args.phase in ("k4", "k5") and not args.plan_only:
            if args.k3_passed is None:
                raise ValueError(f"{phase} 实跑要求操作者用 --k3-passed 指定已通过 K3 的结论文件")
            report, evidence["k3_pass_evidence"] = read_evidence(args.k3_passed)
            if not isinstance(report, dict) or report.get("phase") != "k3" or report.get("passed") is not True:
                raise ValueError(f"K3 结论未通过，不能启动 {phase}")
        if args.phase in ("f0a", "f0b") and not args.plan_only:
            if args.k5_passed is None:
                raise ValueError(f"{phase} 实跑要求操作者用 --k5-passed 指定已通过 A-R 且选定 4 worker 的报告")
            report, evidence["k5_pass_evidence"] = read_evidence(args.k5_passed)
            if (not isinstance(report, dict) or report.get("phase") != "k5" or report.get("passed") is not True
                    or type(report.get("selected_workers")) is not int or report["selected_workers"] != 4
                    or report.get("issues")):
                raise ValueError(f"K5 A-R 未通过或未选定 4 worker，不能启动 {phase}")
        if args.phase == "f0b" and not args.plan_only:
            if args.f0a_report is None:
                raise ValueError("F0b 实跑要求用 --f0a-report 指定完整的 F0a 位置对照报告")
            report, evidence["f0a_report_evidence"] = read_evidence(args.f0a_report)
            if (not isinstance(report, dict) or report.get("phase") != "f0a" or report.get("issues") != []
                    or not isinstance(report.get("runs"), dict) or len(report["runs"]) != 9
                    or not isinstance(report.get("comparison"), list) or len(report["comparison"]) != 2):
                raise ValueError("F0a 报告须无问题且含 9 轮和 2 项位置对照，不能启动 F0b")
            run_pairs = {(row.get("block"), row.get("condition")) for row in report["runs"].values()
                         if isinstance(row, dict) and row.get("issues") == []}
            comparisons = {row.get("condition") for row in report["comparison"] if isinstance(row, dict)}
            if (len(run_pairs) != 9 or {(block, condition) for block in (1, 2, 3)
                                        for condition in ("default", "gui", "render")} != run_pairs
                    or comparisons != {"gui", "render"}):
                raise ValueError("F0a 报告的位置条件覆盖不完整，不能启动 F0b")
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
