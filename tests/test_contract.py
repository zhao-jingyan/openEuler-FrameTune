"""S0 独立契约测试：复制正样例，仅通过公开 API 和 CLI 验证行为。"""

import copy
import csv
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures/s0/valid-run"
SCHEMA = json.loads((ROOT / "schemas/contract-v1.schema.json").read_text(encoding="utf-8"))
VALIDATOR_PATH = ROOT / "tools/validate_run.py"
FLAGS = ("performance_comparison", "request_latency", "scheduler_attribution")

# 按路径加载公开入口，不依赖 tools 是包，也不调用校验器的内部辅助函数。
# 禁止加载入口时在 tests 以外生成字节码缓存。
_previous_bytecode = sys.dont_write_bytecode
sys.dont_write_bytecode = True
try:
    _spec = importlib.util.spec_from_file_location("s0_contract_validator", VALIDATOR_PATH)
    _module = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_module)
finally:
    sys.dont_write_bytecode = _previous_bytecode
validate_run = _module.validate_run


class ContractTests(unittest.TestCase):
    def setUp(self):
        # 所有变异数据均写入 tests 内的临时目录，退出后自动清理。
        temporary = tempfile.TemporaryDirectory(prefix=".contract-", dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.run = Path(temporary.name) / "run"
        self.reset_run()

    def reset_run(self):
        if self.run.exists():
            shutil.rmtree(self.run)
        shutil.copytree(FIXTURE, self.run)

    def read_json(self, name):
        return json.loads((self.run / name).read_text(encoding="utf-8"))

    def write_json(self, name, value):
        (self.run / name).write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    def read_rows(self, name):
        with (self.run / name).open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def write_rows(self, name, rows):
        with (self.run / name).open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=SCHEMA["x-csv-files"][name]["columns"])
            writer.writeheader()
            writer.writerows(rows)

    def read_lifecycle(self):
        return [
            json.loads(line)
            for line in (self.run / "lifecycle.jsonl").read_text(encoding="utf-8").splitlines()
        ]

    def write_lifecycle(self, events):
        (self.run / "lifecycle.jsonl").write_text(
            "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events),
            encoding="utf-8",
        )

    def errors(self):
        errors = validate_run(self.run)
        self.assertIsInstance(errors, list)
        self.assertTrue(all(isinstance(error, str) and error for error in errors))
        return errors

    def assert_valid(self):
        self.assertEqual(self.errors(), [])

    def assert_rejected(self):
        # 断言行为，不把中文诊断全文当成契约的一部分。
        self.assertTrue(self.errors(), "非法运行应返回非空错误列表")

    def complete_analysis(self, **flags):
        summary = self.read_json("summary.json")
        summary["analysis_state"] = "completed"
        metric_schema = next(
            branch
            for branch in SCHEMA["$defs"]["summary"]["properties"]["metrics"]["anyOf"]
            if branch.get("type") == "object"
        )
        # 按契约列出全部指标；无样本时用 null，不能以空对象绕过必填字段。
        summary["metrics"] = dict.fromkeys(metric_schema["properties"])
        summary["eligibility"] = {
            **dict.fromkeys(FLAGS, False),
            "reasons": ["contract_test_only"],
            **flags,
        }
        if summary["eligibility"]["performance_comparison"]:
            summary["eligibility"]["reasons"] = []
        self.write_json("summary.json", summary)
        return summary

    def set_flags(self, **flags):
        summary = self.read_json("summary.json")
        summary["eligibility"].update(flags)
        if not summary["eligibility"]["performance_comparison"]:
            summary["eligibility"]["reasons"] = ["contract_test_only"]
        self.write_json("summary.json", summary)

    def performance_run(self):
        config = self.read_json("config.json")
        config["data_origin"] = "measurement"
        config["frozen"] = {"workload": True, "targets": True, "protocol": True}
        self.write_json("config.json", config)
        summary = self.complete_analysis(performance_comparison=True)
        summary["data_origin"] = "measurement"
        self.write_json("summary.json", summary)

    def thread_metric(self, precise=True):
        thread = self.read_json("metadata.json")["threads"][0]
        return {
            "thread_key": thread["thread_key"],
            "coverage_start_ns": thread["registered_ns"],
            "coverage_end_ns": thread["exited_ns"],
            "running_ns": None,
            "runnable_wait_ns": None,
            "blocked_or_unknown_ns": None,
            "precise": precise,
        }

    def control_row(self, operation="read", outcome="ok", seq=1, **changes):
        thread = self.read_json("metadata.json")["threads"][0]
        timestamp = thread["registered_ns"] + 100 * seq
        row = {
            "schema_version": "1.0.0",
            "run_id": self.read_json("config.json")["run_id"],
            "seq": seq,
            "timestamp_ns": timestamp,
            "thread_key": thread["thread_key"],
            "operation": operation,
            "previous_nice": thread["original_nice"],
            "requested_nice": None if operation == "read" else thread["original_nice"],
            "observed_nice": thread["original_nice"] if outcome == "ok" else None,
            "request_ns": timestamp - 2,
            "call_start_ns": timestamp - 1,
            "call_end_ns": timestamp,
            "outcome": outcome,
            "errno": None if outcome == "ok" else 1,
        }
        row.update(changes)
        return row

    def populate_control(self):
        # 正样例的控制文件只有表头；为逐行测试补一条合法 read。
        self.write_rows("control_events.csv", [self.control_row()])

    def mismatch_submission(self):
        rows = self.read_rows("app_events.csv")
        submit = next(row for row in rows if row["event"] == "FRAME_SUBMIT" and row["frame_id"] == "2")
        # 修订 2 已经请求，避免把关联不一致误测成引用不存在的修订。
        submit["revision"] = "2"
        self.write_rows("app_events.csv", rows)

    def run_cli(self, *arguments):
        environment = os.environ.copy()
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run(
            [sys.executable, str(VALIDATOR_PATH), *map(str, arguments)],
            cwd=self.run.parent,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )

    def test_valid_fixture_api(self):
        self.assert_valid()
        summary = self.read_json("summary.json")
        self.assertEqual(summary["analysis_state"], "not_run")
        self.assertIsNone(summary["metrics"])
        self.assertTrue(all(summary["eligibility"][flag] is False for flag in FLAGS))

    def test_cli_valid_invalid_and_missing_argument(self):
        result = self.run_cli(self.run)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.strip())
        self.assertEqual(result.stderr, "")
        config = self.read_json("config.json")
        config["schema_version"] = "999.0.0"
        self.write_json("config.json", config)
        result = self.run_cli(self.run)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stderr.strip())
        self.assertEqual(result.stdout, "")
        self.assertEqual(self.run_cli().returncode, 2)

    def test_missing_run_directory(self):
        errors = validate_run(self.run / "missing")
        self.assertIsInstance(errors, list)
        self.assertTrue(errors)
        self.assertTrue(all(isinstance(error, str) for error in errors))
        self.assertEqual(self.run_cli(self.run / "missing").returncode, 1)

    def test_unknown_schema_version_in_every_json(self):
        for name in ("config.json", "metadata.json", "status.json", "summary.json"):
            with self.subTest(file=name):
                self.reset_run()
                document = self.read_json(name)
                document["schema_version"] = "999.0.0"
                self.write_json(name, document)
                self.assert_rejected()

    def test_unknown_schema_version_in_every_event_stream(self):
        for name in SCHEMA["x-csv-files"]:
            with self.subTest(file=name):
                self.reset_run()
                self.populate_control()
                rows = self.read_rows(name)
                rows[0]["schema_version"] = "999.0.0"
                self.write_rows(name, rows)
                self.assert_rejected()
        self.reset_run()
        events = self.read_lifecycle()
        events[0]["schema_version"] = "999.0.0"
        self.write_lifecycle(events)
        self.assert_rejected()

    def test_csv_headers_reject_missing_extra_and_reordered_columns(self):
        for name in SCHEMA["x-csv-files"]:
            for mutation in ("missing", "extra", "reordered"):
                with self.subTest(file=name, mutation=mutation):
                    self.reset_run()
                    with (self.run / name).open(encoding="utf-8", newline="") as handle:
                        rows = list(csv.reader(handle))
                    if mutation == "missing":
                        rows[0].pop()
                    elif mutation == "extra":
                        rows[0].append("unknown_column")
                    else:
                        rows[0][0], rows[0][1] = rows[0][1], rows[0][0]
                    with (self.run / name).open("w", encoding="utf-8", newline="") as handle:
                        csv.writer(handle).writerows(rows)
                    self.assert_rejected()

    def test_csv_rows_reject_missing_and_extra_cells(self):
        for name in SCHEMA["x-csv-files"]:
            for mutation in ("missing", "extra"):
                with self.subTest(file=name, mutation=mutation):
                    self.reset_run()
                    self.populate_control()
                    with (self.run / name).open(encoding="utf-8", newline="") as handle:
                        rows = list(csv.reader(handle))
                    if mutation == "missing":
                        rows[1].pop()
                    else:
                        rows[1].append("unexpected")
                    with (self.run / name).open("w", encoding="utf-8", newline="") as handle:
                        csv.writer(handle).writerows(rows)
                    self.assert_rejected()

    def test_csv_rejects_bad_integers(self):
        for name in SCHEMA["x-csv-files"]:
            for value in ("1.5", "1e3", "+1", "01", " 1", "NaN", "abc", ""):
                with self.subTest(file=name, value=value):
                    self.reset_run()
                    self.populate_control()
                    rows = self.read_rows(name)
                    rows[0]["seq"] = value
                    self.write_rows(name, rows)
                    self.assert_rejected()

    def test_run_id_cannot_cross_json_files(self):
        for name in ("config.json", "metadata.json", "status.json", "summary.json"):
            with self.subTest(file=name):
                self.reset_run()
                document = self.read_json(name)
                document["run_id"] = "another-run"
                self.write_json(name, document)
                self.assert_rejected()

    def test_run_id_cannot_cross_event_streams(self):
        for name in SCHEMA["x-csv-files"]:
            with self.subTest(file=name):
                self.reset_run()
                self.populate_control()
                rows = self.read_rows(name)
                rows[0]["run_id"] = "another-run"
                self.write_rows(name, rows)
                self.assert_rejected()
        self.reset_run()
        events = self.read_lifecycle()
        events[0]["run_id"] = "another-run"
        self.write_lifecycle(events)
        self.assert_rejected()

    def test_unknown_thread_key_in_app_control_and_summary(self):
        for name in ("app_events.csv", "control_events.csv", "summary.json"):
            with self.subTest(file=name):
                self.reset_run()
                if name == "summary.json":
                    summary = self.complete_analysis()
                    summary["thread_metrics"] = [self.thread_metric(precise=False)]
                    summary["thread_metrics"][0]["thread_key"] = "unknown-thread"
                    self.write_json(name, summary)
                else:
                    self.populate_control()
                    rows = self.read_rows(name)
                    rows[0]["thread_key"] = "unknown-thread"
                    self.write_rows(name, rows)
                self.assert_rejected()

    def test_reused_tid_with_distinct_identity_and_disjoint_lifetime_is_valid(self):
        for gap in (0, 1):
            with self.subTest(gap=gap):
                self.reset_run()
                metadata = self.read_json("metadata.json")
                original = metadata["threads"][0]
                previous = copy.deepcopy(original)
                previous.update(
                    thread_key="gui-previous",
                    starttime_ticks=original["starttime_ticks"] - 1,
                    registered_ns=original["registered_ns"] - 1000,
                    exited_ns=original["registered_ns"] - gap,
                )
                metadata["threads"].append(previous)
                self.write_json("metadata.json", metadata)
                self.assert_valid()

    def test_duplicate_identity_is_rejected_even_without_lifetime_overlap(self):
        metadata = self.read_json("metadata.json")
        original = metadata["threads"][0]
        previous = copy.deepcopy(original)
        previous.update(
            thread_key="gui-duplicate",
            registered_ns=original["registered_ns"] - 1000,
            exited_ns=original["registered_ns"] - 1,
        )
        metadata["threads"].append(previous)
        self.write_json("metadata.json", metadata)
        self.assert_rejected()
        previous["starttime_ticks"] -= 1
        self.write_json("metadata.json", metadata)
        self.assert_valid()

    def test_reused_tid_with_overlapping_lifetime_is_rejected(self):
        metadata = self.read_json("metadata.json")
        duplicate = copy.deepcopy(metadata["threads"][0])
        duplicate["thread_key"] = "gui-overlap"
        duplicate["starttime_ticks"] += 1
        metadata["threads"].append(duplicate)
        self.write_json("metadata.json", metadata)
        self.assert_rejected()

    def test_thread_starttime_ticks_supports_signed_64_bit_maximum(self):
        maximum = 2**63 - 1
        metadata = self.read_json("metadata.json")
        metadata["threads"][0]["starttime_ticks"] = maximum
        self.write_json("metadata.json", metadata)
        events = self.read_lifecycle()
        events[0]["threads"][0]["starttime_ticks"] = maximum
        self.write_lifecycle(events)
        self.assert_valid()

    def test_thread_starttime_ticks_rejects_overflow_in_metadata_and_ready(self):
        for source in ("metadata", "ready", "both"):
            with self.subTest(source=source):
                self.reset_run()
                # 保留超范围值；两处都溢出时也不能因身份副本一致而通过。
                if source in ("metadata", "both"):
                    metadata = self.read_json("metadata.json")
                    metadata["threads"][0]["starttime_ticks"] = 2**80
                    self.write_json("metadata.json", metadata)
                if source in ("ready", "both"):
                    events = self.read_lifecycle()
                    events[0]["threads"][0]["starttime_ticks"] = 2**80
                    self.write_lifecycle(events)
                self.assert_rejected()

    def test_nanoseconds_enforce_signed_64_bit_range(self):
        config = self.read_json("config.json")
        # 预算没有跨文件时间关联，用它隔离整数位宽校验。
        config["workload"]["stage_budget_ns"] = 2**63 - 1
        self.write_json("config.json", config)
        self.assert_valid()
        for overflow in (2**63, 2**80):
            with self.subTest(value=overflow):
                config["workload"]["stage_budget_ns"] = overflow
                self.write_json("config.json", config)
                self.assert_rejected()

    def test_application_event_irrelevant_fields_must_be_null(self):
        for event, field in (
            ("THREAD_START", "update_id"),
            ("THREAD_END", "planned_ns"),
            ("UPDATE_REQUEST", "frame_id"),
            ("STAGE_BEGIN", "update_id"),
            ("STAGE_END", "frame_id"),
            ("FRAME_BEGIN", "stage_id"),
            ("SYNC_CONSUME", "planned_ns"),
            ("RENDER_BEGIN", "update_id"),
            ("RENDER_END", "stage_id"),
            ("FRAME_SUBMIT", "stage_id"),
        ):
            with self.subTest(event=event, field=field):
                self.reset_run()
                rows = self.read_rows("app_events.csv")
                row = next(row for row in rows if row["event"] == event)
                self.assertEqual(row[field], "")
                # 仍然是已知列中的合法整数，拒绝原因应来自事件语义。
                row[field] = "99"
                self.write_rows("app_events.csv", rows)
                self.assert_rejected()
                row[field] = ""
                self.write_rows("app_events.csv", rows)
                self.assert_valid()

    def test_clean_app_ids_must_start_at_one_in_logged_records(self):
        for field in ("revision", "frame_id", "stage_id"):
            with self.subTest(field=field):
                self.reset_run()
                rows = self.read_rows("app_events.csv")
                # 同步重编号全部引用，避免仅因 BEGIN/END 或提交关联失配而失败。
                for row in rows:
                    if row[field]:
                        row[field] = str(int(row[field]) + 100)
                self.write_rows("app_events.csv", rows)
                self.assert_rejected()

    def test_clean_revision_allocations_must_be_contiguous(self):
        rows = self.read_rows("app_events.csv")
        for row in rows:
            if row["revision"] and int(row["revision"]) >= 2:
                row["revision"] = str(int(row["revision"]) + 1)
        self.write_rows("app_events.csv", rows)
        self.assert_rejected()

    def test_clean_app_ids_cannot_decrease_at_allocation(self):
        for field in ("revision", "frame_id", "stage_id"):
            with self.subTest(field=field):
                self.reset_run()
                rows = self.read_rows("app_events.csv")
                # 保留编号集合与所有引用，只交换首次分配 1、2 的顺序。
                for row in rows:
                    row[field] = {"1": "2", "2": "1"}.get(row[field], row[field])
                self.write_rows("app_events.csv", rows)
                self.assert_rejected()

    def test_app_ids_may_be_absent_when_no_allocations_are_logged(self):
        for field in ("revision", "frame_id", "stage_id"):
            with self.subTest(field=field):
                self.reset_run()
                rows = self.read_rows("app_events.csv")
                if field == "revision":
                    # 所有计划槽位均明确跳过时，没有任何 revision 是合法的。
                    for row in rows:
                        if row["event"] == "UPDATE_REQUEST":
                            row.update(event="UPDATE_SKIPPED", revision="")
                rows = [row for row in rows if not row[field]]
                for seq, row in enumerate(rows, 1):
                    row["seq"] = str(seq)
                self.write_rows("app_events.csv", rows)
                self.assert_valid()

    def test_update_request_plan_must_match_absolute_schedule(self):
        rows = self.read_rows("app_events.csv")
        request = next(row for row in rows if row["event"] == "UPDATE_REQUEST")
        request["planned_ns"] = str(int(request["planned_ns"]) + 1)
        self.write_rows("app_events.csv", rows)
        self.assert_rejected()

    def test_update_skipped_plan_must_match_absolute_schedule(self):
        rows = self.read_rows("app_events.csv")
        request = next(row for row in rows if row["update_id"] == "4")
        request.update(event="UPDATE_SKIPPED", revision="")
        rows = [row for row in rows if row["revision"] != "4"]
        for seq, row in enumerate(rows, 1):
            row["seq"] = str(seq)
        self.write_rows("app_events.csv", rows)
        self.assert_valid()
        request["planned_ns"] = str(int(request["planned_ns"]) + 1)
        self.write_rows("app_events.csv", rows)
        self.assert_rejected()

    def test_stage_end_cannot_precede_begin(self):
        rows = self.read_rows("app_events.csv")
        begin = next(row for row in rows if row["event"] == "STAGE_BEGIN")
        end = next(row for row in rows if row["event"] == "STAGE_END")
        end["timestamp_ns"] = str(int(begin["timestamp_ns"]) - 1)
        self.write_rows("app_events.csv", rows)
        errors = self.errors()
        # 同时可能触发线程时序错误；必须确实检查了阶段边界。
        self.assertTrue(any("STAGE_END" in error and "STAGE_BEGIN" in error for error in errors), errors)

    def test_verified_submission_must_match_sync_revision(self):
        self.mismatch_submission()
        self.assert_rejected()

    def test_unverified_submission_allows_mismatch_but_not_request_latency(self):
        self.mismatch_submission()
        metadata = self.read_json("metadata.json")
        metadata["revision_submission"] = {"state": "unverified", "evidence": None}
        self.write_json("metadata.json", metadata)
        self.complete_analysis()
        self.assert_valid()
        self.set_flags(request_latency=True)
        self.assert_rejected()

    def test_verified_request_latency_can_be_enabled(self):
        summary = self.complete_analysis(request_latency=True)
        summary["metrics"]["request_to_submit_p95_ns"] = 100
        summary["metrics"]["request_to_submit_p99_ns"] = 200
        self.write_json("summary.json", summary)
        self.assert_valid()

    def test_disabled_request_latency_metrics_must_remain_null(self):
        for metric in ("request_to_submit_p95_ns", "request_to_submit_p99_ns"):
            with self.subTest(metric=metric):
                self.reset_run()
                summary = self.complete_analysis()
                summary["metrics"][metric] = 0
                self.write_json("summary.json", summary)
                self.assert_rejected()

    def test_verified_scheduler_allows_precise_thread_metrics(self):
        summary = self.complete_analysis(scheduler_attribution=True)
        summary["thread_metrics"] = [self.thread_metric()]
        self.write_json("summary.json", summary)
        self.assert_valid()

    def test_unverified_clock_cannot_enable_precise_attribution(self):
        for state in ("unverified", "unavailable"):
            with self.subTest(state=state):
                self.reset_run()
                metadata = self.read_json("metadata.json")
                alignment = metadata["clock"]["alignment"]
                alignment.update(dict.fromkeys(alignment))
                alignment["state"] = state
                self.write_json("metadata.json", metadata)
                self.complete_analysis()
                self.assert_valid()
                self.set_flags(scheduler_attribution=True)
                self.assert_rejected()
                self.set_flags(scheduler_attribution=False)
                summary = self.read_json("summary.json")
                summary["thread_metrics"] = [self.thread_metric()]
                self.write_json("summary.json", summary)
                self.assert_rejected()

    def test_precise_thread_metrics_require_scheduler_flag(self):
        summary = self.complete_analysis()
        summary["thread_metrics"] = [self.thread_metric()]
        self.write_json("summary.json", summary)
        self.assert_rejected()

    def test_not_run_requires_null_metrics_and_empty_thread_metrics(self):
        for field in ("metrics", "thread_metrics"):
            with self.subTest(field=field):
                self.reset_run()
                completed = self.complete_analysis()
                summary = self.read_json("summary.json")
                summary["analysis_state"] = "not_run"
                summary["metrics"] = None
                summary[field] = completed["metrics"] if field == "metrics" else [self.thread_metric(False)]
                self.write_json("summary.json", summary)
                self.assert_rejected()

    def test_not_run_cannot_enable_any_eligibility_flag(self):
        for flag in FLAGS:
            with self.subTest(flag=flag):
                self.reset_run()
                # 性能样例先满足来源、冻结等前提，避免由其他资格门槛误拒绝。
                self.performance_run()
                summary = self.read_json("summary.json")
                summary["analysis_state"] = "not_run"
                summary["metrics"] = None
                summary["eligibility"] = {
                    **dict.fromkeys(FLAGS, False), "reasons": ["analysis_not_run"]
                }
                self.write_json("summary.json", summary)
                self.assert_valid()
                self.set_flags(**{flag: True})
                self.assert_rejected()

    def test_completed_analysis_requires_schema_complete_metrics(self):
        summary = self.complete_analysis()
        Draft202012Validator({"$ref": "#/$defs/summary", "$defs": SCHEMA["$defs"]}).validate(summary)
        self.assert_valid()
        for metrics in (None, {}):
            with self.subTest(metrics=metrics):
                summary["metrics"] = metrics
                self.write_json("summary.json", summary)
                self.assert_rejected()

    def test_measurement_with_all_prerequisites_allows_performance_comparison(self):
        self.performance_run()
        self.assert_valid()

    def test_synthetic_cannot_claim_performance_comparison(self):
        self.performance_run()
        for name in ("config.json", "summary.json"):
            document = self.read_json(name)
            document["data_origin"] = "synthetic"
            self.write_json(name, document)
        self.assert_rejected()
        self.set_flags(performance_comparison=False)
        self.assert_valid()

    def test_performance_comparison_requires_each_freeze(self):
        for field in ("workload", "targets", "protocol"):
            with self.subTest(field=field):
                self.reset_run()
                self.performance_run()
                config = self.read_json("config.json")
                config["frozen"][field] = False
                self.write_json("config.json", config)
                self.set_flags(performance_comparison=False)
                self.assert_valid()
                self.set_flags(performance_comparison=True)
                self.assert_rejected()

    def test_failed_and_interrupted_runs_cannot_claim_performance_comparison(self):
        for state in ("failed", "interrupted"):
            with self.subTest(state=state):
                self.reset_run()
                self.performance_run()
                status = self.read_json("status.json")
                status.update(state=state, reason="contract_test_failure")
                self.write_json("status.json", status)
                self.set_flags(performance_comparison=False)
                self.assert_valid()
                self.set_flags(performance_comparison=True)
                self.assert_rejected()

    def test_performance_comparison_requires_zero_loss_in_every_stream(self):
        for stream in ("app", "scheduler", "control", "background"):
            for loss in (1, None):
                with self.subTest(stream=stream, loss=loss):
                    self.reset_run()
                    self.performance_run()
                    status = self.read_json("status.json")
                    status["lost_events"][stream] = loss
                    self.write_json("status.json", status)
                    self.set_flags(performance_comparison=False)
                    self.assert_valid()
                    self.set_flags(performance_comparison=True)
                    self.assert_rejected()

    def test_component_failure_or_issues_prevent_performance_comparison(self):
        for failure in ("demo", "collector", "controller", "background", "issues"):
            with self.subTest(failure=failure):
                self.reset_run()
                self.performance_run()
                status = self.read_json("status.json")
                if failure == "issues":
                    status["issues"] = ["contract_test_failure"]
                else:
                    status["exit_codes"][failure] = 1
                self.write_json("status.json", status)
                self.assert_rejected()

    def test_control_failures_prevent_performance_comparison(self):
        for outcome in (
            "permission_denied", "target_exited", "identity_mismatch",
            "syscall_failed", "verify_failed", "restore_failed",
        ):
            with self.subTest(outcome=outcome):
                self.reset_run()
                self.performance_run()
                operation = "restore" if outcome == "restore_failed" else "read"
                self.write_rows("control_events.csv", [self.control_row(operation, outcome)])
                # 失败事实可以如实保存，但不能授予性能资格。
                self.set_flags(performance_comparison=False)
                self.assert_valid()
                self.set_flags(performance_comparison=True)
                self.assert_rejected()

    def test_successful_set_and_restore_can_be_performance_valid(self):
        self.performance_run()
        config = self.read_json("config.json")
        # 此正例只设置 GUI；启用的控制器须报告成功退出。
        config["strategy"].update(kind="fixed", target_roles=["gui"], target_nice=5)
        self.write_json("config.json", config)
        status = self.read_json("status.json")
        status["exit_codes"]["controller"] = 0
        self.write_json("status.json", status)
        self.write_rows("control_events.csv", [
            self.control_row("set", requested_nice=5, observed_nice=5),
            self.control_row("restore", seq=2, previous_nice=5),
        ])
        self.assert_valid()

    def test_failed_restore_cannot_hide_unrestored_nice_in_completed_run(self):
        config = self.read_json("config.json")
        config["strategy"].update(kind="fixed", target_roles=["gui"], target_nice=5)
        self.write_json("config.json", config)
        status = self.read_json("status.json")
        status["exit_codes"]["controller"] = 0
        self.write_json("status.json", status)
        self.write_rows("control_events.csv", [
            self.control_row("set", requested_nice=5, observed_nice=5),
            self.control_row("restore", "restore_failed", seq=2, previous_nice=5),
        ])
        self.assert_rejected()
        status = self.read_json("status.json")
        status.update(state="failed", reason="restore_failed")
        self.write_json("status.json", status)
        self.assert_valid()

    def test_app_loss_prevents_request_latency(self):
        for loss in (1, None):
            with self.subTest(loss=loss):
                self.reset_run()
                status = self.read_json("status.json")
                status["lost_events"]["app"] = loss
                self.write_json("status.json", status)
                self.complete_analysis()
                self.assert_valid()
                self.set_flags(request_latency=True)
                self.assert_rejected()

    def test_app_or_scheduler_loss_prevents_precise_attribution(self):
        for stream in ("app", "scheduler"):
            for loss in (1, None):
                with self.subTest(stream=stream, loss=loss):
                    self.reset_run()
                    status = self.read_json("status.json")
                    status["lost_events"][stream] = loss
                    self.write_json("status.json", status)
                    self.complete_analysis()
                    self.assert_valid()
                    self.set_flags(scheduler_attribution=True)
                    self.assert_rejected()
                    self.set_flags(scheduler_attribution=False)
                    summary = self.read_json("summary.json")
                    summary["thread_metrics"] = [self.thread_metric()]
                    self.write_json("summary.json", summary)
                    self.assert_rejected()

    def test_scheduler_loss_does_not_disable_verified_request_latency(self):
        status = self.read_json("status.json")
        status["lost_events"]["scheduler"] = 1
        self.write_json("status.json", status)
        self.complete_analysis(request_latency=True)
        self.assert_valid()

    def test_sequence_gap_requires_recorded_loss(self):
        for name, stream in (("app_events.csv", "app"), ("sched_events.csv", "scheduler")):
            with self.subTest(file=name):
                self.reset_run()
                rows = self.read_rows(name)
                for row in rows[1:]:
                    row["seq"] = str(int(row["seq"]) + 1)
                self.write_rows(name, rows)
                self.assert_rejected()
                status = self.read_json("status.json")
                status["lost_events"][stream] = 1
                self.write_json("status.json", status)
                self.assert_valid()

    def test_explicit_loss_cannot_exceed_declared_total(self):
        for name, stream, event in (
            ("app_events.csv", "app", "LOSS"),
            ("sched_events.csv", "scheduler", "loss"),
        ):
            with self.subTest(file=name):
                self.reset_run()
                rows = self.read_rows(name)
                loss = dict.fromkeys(SCHEMA["x-csv-files"][name]["columns"], "")
                loss.update(
                    schema_version="1.0.0",
                    run_id=self.read_json("config.json")["run_id"],
                    seq=str(len(rows) + 1),
                    timestamp_ns=rows[-1]["timestamp_ns"],
                    event=event,
                    dropped_count="2",
                )
                if name == "sched_events.csv":
                    loss["cpu"] = "0"
                rows.append(loss)
                self.write_rows(name, rows)
                status = self.read_json("status.json")
                status["lost_events"][stream] = 1
                self.write_json("status.json", status)
                self.assert_rejected()
                status["lost_events"][stream] = 2
                self.write_json("status.json", status)
                self.assert_valid()

    def test_background_interval_must_have_positive_duration(self):
        for excess in (0, 1):
            with self.subTest(excess=excess):
                self.reset_run()
                rows = self.read_rows("background.csv")
                rows[0]["interval_start_ns"] = str(int(rows[0]["timestamp_ns"]) + excess)
                self.write_rows("background.csv", rows)
                self.assert_rejected()

    def test_background_intervals_cannot_overlap_for_same_worker(self):
        rows = self.read_rows("background.csv")
        rows[1]["interval_start_ns"] = str(int(rows[0]["timestamp_ns"]) - 1)
        self.write_rows("background.csv", rows)
        self.assert_rejected()

    def test_background_intervals_can_overlap_for_distinct_workers(self):
        config = self.read_json("config.json")
        config["competition"]["workers"] = 2
        self.write_json("config.json", config)
        rows = self.read_rows("background.csv")
        rows[1].update(worker_id="1", interval_start_ns=rows[0]["interval_start_ns"])
        self.write_rows("background.csv", rows)
        self.assert_valid()

    def test_background_task_size_must_match_configuration(self):
        rows = self.read_rows("background.csv")
        rows[0]["task_iterations"] = str(int(rows[0]["task_iterations"]) + 1)
        self.write_rows("background.csv", rows)
        self.assert_rejected()

    def test_background_worker_must_be_configured(self):
        rows = self.read_rows("background.csv")
        rows[0]["worker_id"] = str(self.read_json("config.json")["competition"]["workers"])
        self.write_rows("background.csv", rows)
        self.assert_rejected()


if __name__ == "__main__":
    unittest.main()
