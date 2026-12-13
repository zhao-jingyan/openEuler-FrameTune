#!/usr/bin/env python3
"""校验已结束运行的格式与跨文件约束，不代替分析器或实验关口。"""

import argparse
import csv
import json
import re
import sys
from pathlib import Path

from jsonschema import Draft202012Validator

if __name__ == "__main__":
    from ui_schedule import HELPER_SCENES, active_slot, planned_count
else:
    from tools.ui_schedule import HELPER_SCENES, active_slot, planned_count


SCHEMA_PATH = Path(__file__).resolve().parents[1] / "schemas/contract-v1.schema.json"
DECIMAL = re.compile(r"-?(?:0|[1-9][0-9]*)")


def _reject_constant(value):
    raise ValueError(f"JSON 不允许非有限数值：{value}")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"JSON 键重复：{key}")
        result[key] = value
    return result


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant,
                      object_pairs_hook=_unique_object)


def _validator(definition, schema):
    return Draft202012Validator({"$ref": f"#/$defs/{definition}", "$defs": schema["$defs"]})


def _schema_errors(value, validator, location, errors):
    for error in validator.iter_errors(value):
        field = ".".join(str(part) for part in error.absolute_path)
        errors.append(f"{location}{'.' + field if field else ''}：{error.message}")


def _check_schema(value, definition, schema, location, errors):
    _schema_errors(value, _validator(definition, schema), location, errors)


def _is_integer_field(definition):
    return definition.get("type") == "integer" or any(
        branch.get("type") == "integer" for branch in definition.get("anyOf", [])
    )


def _read_csv(path, specification, schema, errors):
    definition = specification["definition"]
    columns = specification["columns"]
    fields = schema["$defs"][definition]["properties"]
    integer_fields = {name for name, field in fields.items() if _is_integer_field(field)}
    validator = _validator(definition, schema)
    rows = []
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle, strict=True)
        if next(reader, None) != columns:
            errors.append(f"{path.name}：列名或列顺序不符合契约，应为 {','.join(columns)}")
            return rows
        for line, values in enumerate(reader, start=2):
            if len(values) != len(columns):
                errors.append(f"{path.name}:{line}：列数不符")
                continue
            row = {}
            for name, value in zip(columns, values):
                if value == "":
                    row[name] = None
                elif name in integer_fields:
                    if not DECIMAL.fullmatch(value):
                        errors.append(f"{path.name}:{line}.{name}：应为十进制整数")
                        row[name] = value
                    else:
                        row[name] = int(value)
                else:
                    row[name] = value
            _schema_errors(row, validator, f"{path.name}:{line}", errors)
            rows.append(row)
    return rows


def validate_frame_helper(file, mode, app, threads):
    """核对每个实际请求的辅助任务、同修订消费及提交时序。"""
    helpers = [thread for thread in threads.values() if "frame_helper" in thread["roles"]]
    if len(helpers) != 1 or helpers[0]["roles"] != ["frame_helper"] or helpers[0]["exited_ns"] is None:
        return ["帧辅助变体缺少独立辅助线程的生命周期"]
    helper = helpers[0]
    requests = [event for event in app if event["event"] == "UPDATE_REQUEST"]
    stage_end = {event["revision"]: event["timestamp_ns"] for event in app if event["event"] == "STAGE_END"}
    sync = {event["frame_id"]: event for event in app if event["event"] == "SYNC_CONSUME"}
    errors, consumed = [], {}
    fields = ["revision", "update_id", "started_ns", "completed_ns", "consumed_ns", "value"]
    try:
        with file.open(encoding="utf-8", newline="") as stream:
            rows = csv.reader(stream)
            if next(rows, []) != fields:
                return ["frame_helper.csv 表头不匹配"]
            previous = helper["registered_ns"]
            total = 0
            for total, row in enumerate(rows, 1):
                if total > len(requests) or len(row) != len(fields):
                    return ["辅助任务与实际请求不一一对应"]
                request = requests[total - 1]
                revision, update, started, ended, used, value = map(int, row)
                if (revision, update) != (request["revision"], request["update_id"]):
                    errors.append(f"辅助任务与请求的修订或槽位不匹配：{revision}")
                if not (max(previous, request["timestamp_ns"]) <= started <= ended <= helper["exited_ns"]):
                    errors.append(f"辅助任务越过请求时序或线程生命周期：{revision}")
                if not 0 <= value <= 0xffffffff:
                    errors.append(f"辅助任务结果超出范围：{revision}")
                previous = ended
                if mode == "required":
                    if not ended <= used <= stage_end.get(revision, -1):
                        errors.append(f"依赖修订未在发布前消费同一辅助结果：{revision}")
                    consumed[revision] = used
                elif used != 0:
                    errors.append(f"无依赖修订意外消费辅助结果：{revision}")
            if total != len(requests):
                errors.append("辅助任务与实际请求不一一对应")
    except (OSError, ValueError, csv.Error) as error:
        return [f"frame_helper.csv：{error}"]
    if mode == "required":
        for event in app:
            if event["event"] == "FRAME_SUBMIT":
                revision = event["revision"]
                painted = sync.get(event["frame_id"])
                if not (revision in consumed and painted and painted["revision"] == revision and
                        consumed[revision] <= painted["timestamp_ns"] <= event["timestamp_ns"]):
                    errors.append(f"提交缺少同修订的辅助结果及渲染消费证据：{revision}")
    return errors


def validate_run(path: Path, *, parsed=None, include_summary=True) -> list[str]:
    """返回契约错误；可将校验通过的数据交给分析器，避免重复读验大文件。"""
    path = Path(path)
    errors = []
    if not path.is_dir():
        return [f"运行目录不存在：{path}"]
    schema = _read_json(SCHEMA_PATH)
    Draft202012Validator.check_schema(schema)
    documents = {}
    document_names = ("config", "metadata", "status", "summary") if include_summary else ("config", "metadata", "status")
    for name in document_names:
        file = path / f"{name}.json"
        if not file.exists():
            continue
        try:
            documents[name] = _read_json(file)
            _check_schema(documents[name], name, schema, file.name, errors)
        except (OSError, ValueError) as error:
            errors.append(f"{file.name}：{error}")
    if errors:
        return errors
    if "config" not in documents or "status" not in documents:
        return ["已结束运行至少需要 config.json 和 status.json"]
    config, status = documents["config"], documents["status"]
    complete = status["state"] == "completed"
    if status["state"] not in ("completed", "failed", "interrupted"):
        errors.append("仅校验已结束运行：status.state 应为 completed、failed 或 interrupted")
    if complete:
        for name in document_names:
            if name in ("config", "status"):
                continue
            if name not in documents:
                errors.append(f"完整运行缺少 {name}.json")
    records = {}
    for name, spec in schema["x-csv-files"].items():
        file = path / name
        if not file.exists():
            if complete:
                errors.append(f"完整运行缺少 {name}，禁用的模块也应输出表头")
            records[name] = []
            continue
        try:
            records[name] = _read_csv(file, spec, schema, errors)
        except (OSError, ValueError, csv.Error) as error:
            records[name] = []
            errors.append(f"{name}：{error}")
    lifecycle = []
    if (path / "lifecycle.jsonl").exists():
        try:
            for line, text in enumerate((path / "lifecycle.jsonl").read_text(encoding="utf-8").splitlines(), 1):
                event = json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_object)
                _check_schema(event, "lifecycle", schema, f"lifecycle.jsonl:{line}", errors)
                lifecycle.append(event)
        except (OSError, ValueError) as error:
            errors.append(f"lifecycle.jsonl：{error}")
    if errors:
        return errors

    def check(condition, message):
        if not condition:
            errors.append(message)

    run_id = config["run_id"]
    for name, document in documents.items():
        check(document["run_id"] == run_id, f"{name}.json：run_id 不一致")
    for name, rows in records.items():
        previous_seq = 0
        missing_sequences = 0
        stream = {"app_events.csv": "app", "sched_events.csv": "scheduler",
                  "background.csv": "background"}[name]
        for row in rows:
            check(row["run_id"] == run_id, f"{name}：run_id 不一致")
            check(row["seq"] > previous_seq, f"{name}：seq 必须严格递增")
            if row["seq"] != previous_seq + 1:
                check(status["lost_events"][stream] != 0, f"{name}：seq 缺口未记录丢事件")
                missing_sequences += max(0, row["seq"] - previous_seq - 1)
            previous_seq = row["seq"]
        declared = sum(row.get("dropped_count") or 0 for row in rows)
        total = status["lost_events"][stream]
        check(total is None or total >= declared, f"{name}：丢事件总量小于显式 LOSS 记录")
        check(total is None or total >= missing_sequences, f"{name}：seq 缺口大于丢事件总量")
    for event in lifecycle:
        check(event["run_id"] == run_id, "lifecycle.jsonl：run_id 不一致")
        if event["event"] == "ready" and event["module"] == "demo":
            check(bool(event["threads"]), "demo ready 必须报告实际线程身份")
            check(all(event["details"].get(field) for field in ("qt_version", "graphics_backend", "render_loop")),
                  "demo ready 缺少 Qt、后端或 render loop 信息")

    check(status["ended_ns"] is not None, "结束运行缺少 ended_ns")
    if status["started_ns"] is not None and status["ended_ns"] is not None:
        check(status["started_ns"] <= status["ended_ns"], "运行结束早于开始")
    if status["state"] in ("failed", "interrupted"):
        check(status["reason"] is not None, "失败或中断运行必须说明 reason")
    if complete:
        check(status["reason"] is None, "completed 的 reason 应为空")
        required_modules = ["demo"]
        if config["capture"]["scheduler"]:
            required_modules.append("collector")
        if config["competition"]["workers"]:
            required_modules.append("background")
        for module in status["exit_codes"]:
            check(status["exit_codes"][module] == (0 if module in required_modules else None),
                  f"{module}：完成运行的退出码与启用配置不一致")
        check(config["measurement"]["start_at_ns"] is not None, "完整运行缺少绝对 start_at_ns")
        if status["started_ns"] is not None:
            check(status["started_ns"] == config["measurement"]["start_at_ns"], "status.started_ns 与计划起点不一致")

    meta = documents.get("metadata")
    summary = documents.get("summary")
    app = records["app_events.csv"]
    sched = records["sched_events.csv"]
    background = records["background.csv"]
    app_clean = status["lost_events"]["app"] == 0
    threads = {}
    if meta:
        check(meta["environment"]["effective_cpus"] == config["execution"]["cpus"], "实际 CPU 范围与配置不一致")
        identities = set()
        for thread in meta["threads"]:
            key = thread["thread_key"]
            check(key not in threads, f"线程键重复：{key}")
            identity = (thread["pid"], thread["tid"], thread["starttime_ticks"])
            check(identity not in identities, f"线程身份重复：{key}")
            identities.add(identity)
            end = thread["exited_ns"]
            check(end is None or end >= thread["registered_ns"], f"线程生命周期倒置：{key}")
            for previous in threads.values():
                if previous["tid"] == thread["tid"]:
                    a0, a1 = previous["registered_ns"], previous["exited_ns"]
                    b0, b1 = thread["registered_ns"], thread["exited_ns"]
                    check((a1 is not None and a1 <= b0) or (b1 is not None and b1 <= a0),
                          f"同一 TID 生命周期重叠：{key}")
            threads[key] = thread
        if complete:
            check(bool(threads), "完整运行缺少目标线程身份")
        alignment = meta["clock"]["alignment"]
        if alignment["state"] == "verified":
            for field in ("offset_ns", "uncertainty_ns", "valid_from_trace_ns", "valid_to_trace_ns", "evidence"):
                check(alignment[field] is not None, f"已验证时钟缺少 {field}")
            lower, upper = alignment["valid_from_trace_ns"], alignment["valid_to_trace_ns"]
            if lower is not None and upper is not None:
                check(lower <= upper, "时钟验证区间倒置")
                measure = config["measurement"]
                start, offset, uncertainty = (measure["start_at_ns"], alignment["offset_ns"],
                                               alignment["uncertainty_ns"])
                if complete and config["capture"]["scheduler"] and None not in (start, offset, uncertainty):
                    sample_start = start + measure["warmup_ns"]
                    sample_end = sample_start + measure["duration_ns"]
                    check(lower + offset + uncertainty <= sample_start and sample_end <= upper + offset - uncertainty,
                          "时钟验证区间考虑不确定度后未完全覆盖采样窗口")
            check(meta["clock"]["trace_clock"] is not None, "已验证时钟缺少 trace_clock")
        if meta["revision_submission"]["state"] == "verified":
            check(meta["revision_submission"]["evidence"] is not None, "修订关联验证缺少 evidence")
        trace = meta["scheduler_trace"]
        if config["capture"]["scheduler"] and complete:
            check(trace["path"] is not None and trace["format"] is not None, "启用调度采集但缺少原始轨迹元数据")
            if trace["path"]:
                target = path / trace["path"]
                check(not Path(trace["path"]).is_absolute() and target.resolve().is_relative_to(path.resolve()),
                      "原始轨迹路径必须在运行目录内")
                if target.resolve().is_relative_to(path.resolve()):
                    check(target.is_file(), "原始调度轨迹不存在")
    if not config["capture"]["scheduler"]:
        check(not sched, "禁用调度采集时 sched_events.csv 应只有表头")

    def check_thread(key, timestamp, source):
        if not meta:
            return
        check(key in threads, f"{source}：未知 thread_key {key}")
        if key in threads:
            thread = threads[key]
            check(timestamp >= thread["registered_ns"] and
                  (thread["exited_ns"] is None or timestamp <= thread["exited_ns"]),
                  f"{source}：事件不在线程生命周期内 {key}")

    requests, updates, stages, consumed, submitted = {}, set(), {}, {}, set()
    last_timestamp = {}
    start = config["measurement"]["start_at_ns"]
    workload = config["workload"]
    period = workload["update_period_ns"]
    duration = config["measurement"]["warmup_ns"] + config["measurement"]["duration_ns"]
    for event in app:
        kind, key, ts = event["event"], event["thread_key"], event["timestamp_ns"]
        if kind != "LOSS":
            check(key is not None, "应用事件缺少 thread_key")
        if key is not None:
            check_thread(key, ts, "app_events.csv")
            check(ts >= last_timestamp.get(key, 0), f"应用线程时间戳倒退：{key}")
            last_timestamp[key] = ts
            if key in threads and kind in ("THREAD_START", "THREAD_END"):
                boundary = threads[key]["registered_ns" if kind == "THREAD_START" else "exited_ns"]
                # 失败时可能只来得及导出应用事件，未完成握手同步退出边界。
                if complete or boundary is not None:
                    check(ts == boundary, f"{kind} 与线程登记边界不一致")
        if kind in ("UPDATE_REQUEST", "UPDATE_SKIPPED"):
            uid = event["update_id"]
            check(uid not in updates, "update_id 重复")
            updates.add(uid)
            if start is not None:
                check(active_slot(workload, uid - 1) and (uid - 1) * period < duration,
                      "更新事件必须位于运行窗口内的活动槽")
                check(event["planned_ns"] == start + (uid - 1) * period, "更新计划时间与绝对序列不一致")
                check(ts >= event["planned_ns"], "更新请求或跳过标记早于计划时间")
            if kind == "UPDATE_REQUEST":
                revision = event["revision"]
                check(revision not in requests, "请求 revision 重复")
                requests[revision] = ts
        if kind in ("STAGE_BEGIN", "STAGE_END"):
            stage = event["stage_id"]
            if kind == "STAGE_BEGIN":
                check(stage not in stages, "stage_id 重复")
                stages[stage] = event
            else:
                begin = stages.get(stage)
                if app_clean:
                    check(begin is not None, "STAGE_END 缺少 STAGE_BEGIN")
                if begin:
                    check(begin["event"] == "STAGE_BEGIN", "STAGE_END 重复")
                    check(begin["timestamp_ns"] <= ts, "STAGE_END 早于 STAGE_BEGIN")
                    check(begin["thread_key"] == key and begin["revision"] == event["revision"], "阶段线程或修订不匹配")
                    stages[stage] = event
        if kind == "SYNC_CONSUME":
            check(event["frame_id"] not in consumed, "同一帧重复 SYNC_CONSUME")
            consumed[event["frame_id"]] = event
        if kind == "FRAME_SUBMIT":
            fid = event["frame_id"]
            check(fid not in submitted, "同一帧重复 FRAME_SUBMIT")
            submitted.add(fid)
            if meta and app_clean and meta["revision_submission"]["state"] == "verified":
                sync = consumed.get(fid)
                check(sync is not None, "已验证关联的提交缺少同步记录")
                if sync:
                    check(sync["revision"] == event["revision"], "提交修订与同步消费修订不一致")
                    check(sync["timestamp_ns"] <= ts, "提交早于同步消费")
        if event["revision"] is not None and kind != "UPDATE_REQUEST" and app_clean:
            check(event["revision"] in requests, "应用事件引用未请求的修订")
            if event["revision"] in requests:
                check(ts >= requests[event["revision"]], "修订事件早于请求")
    if complete and app_clean and start is not None:
        count = planned_count(workload, start, start, start + duration)
        check(len(updates) == count,
              "绝对更新计划存在未报告的请求/跳过，或 update_id 越界")
        check(all(event["event"] == "STAGE_END" for event in stages.values()), "完整运行存在未结束阶段")
        if workload["scene_id"] in HELPER_SCENES:
            errors.extend(validate_frame_helper(path / "frame_helper.csv", HELPER_SCENES[workload["scene_id"]][1],
                                                app, threads))
    if app_clean:
        for field, allocating_event in (("revision", "UPDATE_REQUEST"), ("frame_id", "FRAME_BEGIN"),
                                        ("stage_id", "STAGE_BEGIN")):
            values = {event[field] for event in app if event[field] is not None}
            check(not values or (min(values) == 1 and max(values) == len(values)),
                  f"{field} 应从 1 连续分配")
            allocated = [event[field] for event in app if event["event"] == allocating_event]
            check(allocated == sorted(values), f"{field} 的分配顺序或入口记录不一致")

    previous_end = {}
    for sample in background:
        worker = sample["worker_id"]
        check(worker < config["competition"]["workers"], "后台 worker_id 超出配置")
        check(sample["task_iterations"] == config["competition"]["task_iterations"], "后台任务规模与配置不一致")
        check(sample["interval_start_ns"] < sample["timestamp_ns"], "后台采样区间应为正时长")
        check(sample["interval_start_ns"] >= previous_end.get(worker, 0), "同一后台 worker 采样区间重叠")
        previous_end[worker] = sample["timestamp_ns"]

    if summary:
        flags = summary["eligibility"]
        check(summary["data_origin"] == config["data_origin"], "summary.data_origin 与配置不一致")
        analyzed = summary["analysis_state"] == "completed"
        if not analyzed:
            check(summary["metrics"] is None and not summary["thread_metrics"], "未完成分析时不应输出指标")
            check(not any(flags[name] for name in ("performance_comparison", "request_latency", "scheduler_attribution")),
                  "未完成分析却声明指标资格")
        else:
            check(summary["metrics"] is not None, "完成分析缺少 metrics")
        if not flags["performance_comparison"]:
            check(bool(flags["reasons"]), "无性能比较资格时必须说明 reasons")
        if flags["performance_comparison"]:
            check(config["data_origin"] == "measurement", "合成数据不能用于性能比较")
            check(complete and analyzed and meta is not None, "性能比较需要完整运行和分析")
            check(all(config["frozen"].values()), "性能比较前需冻结工作量、目标和实验协议")
            check(all(value == 0 for value in status["lost_events"].values()), "丢事件或丢失量未知，不能声明完整性能比较")
            check(all(value in (0, None) for value in status["exit_codes"].values()) and not status["issues"],
                  "组件退出失败或存在 issues，不能用于性能比较")
        request_valid = bool(meta and app_clean and meta["revision_submission"]["state"] == "verified")
        clock_valid = bool(meta and config["capture"]["scheduler"] and
                           meta["clock"]["alignment"]["state"] == "verified" and app_clean and
                           status["lost_events"]["scheduler"] == 0 and sched)
        if flags["request_latency"]:
            check(request_valid, "修订关联未验证或事件丢失，不能启用请求时延")
        if flags["scheduler_attribution"]:
            check(clock_valid, "时钟未验证、未采集或丢事件，不能精确归因调度")
        metrics = summary["metrics"]
        if metrics and not flags["request_latency"]:
            check(all(metrics[name] is None for name in ("request_to_submit_p95_ns", "request_to_submit_p99_ns")),
                  "请求时延不可用时对应指标必须为 null")
        for metric in summary["thread_metrics"]:
            check(metric["thread_key"] in threads, "线程指标引用未知身份")
            check(metric["coverage_start_ns"] <= metric["coverage_end_ns"], "线程指标覆盖区间倒置")
            if metric["precise"]:
                check(flags["scheduler_attribution"] and clock_valid, "不具备调度归因资格却输出精确线程指标")
    if parsed is not None and not errors:
        parsed.update(documents=documents, records=records, lifecycle=lifecycle)
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path, help="已结束运行或合成样例目录")
    args = parser.parse_args()
    try:
        errors = validate_run(args.run_dir)
    except (OSError, ValueError) as error:
        errors = [str(error)]
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    print(f"契约校验通过：{args.run_dir}（不代表通过实验关口）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
