"""在本机用模拟系统调用验证 N0，不修改任何真实线程的 nice。"""

import errno
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from controller import ControlError, FixedNice
from controller.linux import LinuxNice, OperationError, _LinuxThread
from tools.validate_run import SCHEMA_PATH, _check_schema, _read_csv, _read_json


def thread(key, tid, roles, nice=0):
    return dict(thread_key=key, pid=41, tid=tid, roles=roles, starttime_ticks=1700 + tid,
                original_nice=nice, registered_ns=1, exited_ns=None)


class FakeNice:
    def __init__(self, entries):
        self.values = {t["tid"]: t["original_nice"] for t in entries}
        self.identities = {t["tid"]: t["starttime_ticks"] for t in entries}
        self.writes = []
        self.fail_writes = {}
        self.override_writes = {}
        self.fail_reads = set()
        self.gone = set()

    @contextmanager
    def bind(self, target, boot_id):
        tid = target.tid

        def check():
            if tid in self.gone:
                raise ProcessLookupError(errno.ESRCH, "线程已退出")
            if boot_id != "boot" or self.identities.get(tid) != target.starttime_ticks:
                raise OperationError("identity_mismatch", "登记身份已变化")

        class Task:
            def read(task):
                check()
                if (tid, self.values[tid]) in self.fail_reads:
                    raise OSError(errno.EIO, "回读失败")
                return self.values[tid]

            def write(task, value):
                check()
                self.writes.append((tid, value))
                if (tid, value) in self.fail_writes:
                    raise self.fail_writes[tid, value]
                self.values[tid] = self.override_writes.get((tid, value), value)

        yield Task()


class FixedNiceTest(unittest.TestCase):
    def setUp(self):
        self.entries = [thread("gui", 41, ["gui"], 0), thread("render", 42, ["render"], 3)]
        self.backend = FakeNice(self.entries)

    def controller(self, **overrides):
        args = dict(run_id="n0-test", boot_id="boot", demo_pid=41, threads=self.entries,
                    target_roles=["gui", "render"], target_nice=-5, _backend=self.backend)
        args.update(overrides)
        return FixedNice(**args)

    def test_set_verify_restore_and_csv_contract(self):
        control = self.controller()
        with control:
            self.assertEqual(self.backend.values, {41: -5, 42: -5})
        self.assertEqual(self.backend.values, {41: 0, 42: 3})
        self.assertEqual(self.backend.writes, [(41, -5), (42, -5), (42, 3), (41, 0)])
        expected = [("read", "gui", 0, None, 0), ("read", "render", 3, None, 3),
                    ("set", "gui", 0, -5, -5), ("set", "render", 3, -5, -5),
                    ("restore", "render", -5, 3, 3), ("restore", "gui", -5, 0, 0)]
        schema = _read_json(SCHEMA_PATH)
        with tempfile.TemporaryDirectory() as path:
            control.write_events(path)
            errors = []
            rows = _read_csv(Path(path) / "control_events.csv", schema["x-csv-files"]["control_events.csv"],
                             schema, errors)
            self.assertEqual(errors, [])
        self.assertEqual(list(control.events), rows)
        self.assertEqual([tuple(row[k] for k in ("operation", "thread_key", "previous_nice", "requested_nice",
                                                "observed_nice")) for row in rows], expected)
        self.assertEqual([row["seq"] for row in rows], list(range(1, 7)))
        for row in rows:
            self.assertEqual((row["outcome"], row["errno"]), ("ok", None))
            self.assertLessEqual(row["request_ns"], row["call_start_ns"])
            self.assertLessEqual(row["call_start_ns"], row["call_end_ns"])
            self.assertEqual(row["call_end_ns"], row["timestamp_ns"])
        with self.assertRaises(RuntimeError), control:
            self.fail("固定设置不能重复执行")

    def test_one_thread_with_two_roles_is_only_set_once(self):
        self.entries[0]["roles"] = ["gui", "render"]
        with self.controller(threads=self.entries[:1], target_nice=-20):
            self.assertEqual(self.backend.values[41], -20)
        self.assertEqual(self.backend.writes, [(41, -20), (41, 0)])

    def test_target_roles_filter_and_noop_set(self):
        control = self.controller(target_roles=["gui"], target_nice=0)
        with control:
            self.assertEqual(self.backend.values, {41: 0, 42: 3})
        self.assertEqual(self.backend.writes, [])
        self.assertEqual([(r["thread_key"], r["operation"], r["outcome"]) for r in control.events],
                         [("gui", "read", "ok"), ("gui", "set", "ok")])

    def test_rejects_invalid_nice_and_unregistered_targets_before_calling_backend(self):
        invalid = [dict(target_nice=value) for value in (-21, 20, True, 1.0, None)]
        invalid += [dict(threads=self.entries[:1]), dict(threads=self.entries + self.entries[:1]),
                    dict(demo_pid=12), dict(threads=[self.entries[0], dict(self.entries[1], tid=0)]),
                    dict(threads=[self.entries[0], dict(self.entries[1], exited_ns=3)])]
        for overrides in invalid:
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.controller(**overrides)
        self.assertEqual(self.backend.writes, [])

    def test_preflight_state_mismatch_does_not_modify_first_thread(self):
        self.backend.values[42] = 4
        control = self.controller()
        with self.assertRaises(ControlError) as error, control:
            self.fail("回读值与登记不同")
        self.assertEqual(error.exception.failure.outcome, "verify_failed")
        self.assertEqual(self.backend.writes, [])
        self.assertEqual(control.events[-1]["observed_nice"], 4)

    def test_permission_error_rolls_back_successful_set(self):
        self.backend.fail_writes[42, -5] = PermissionError(errno.EACCES, "权限不足")
        control = self.controller()
        with self.assertRaises(ControlError) as error, control:
            self.fail("第二个目标未设置成功")
        self.assertEqual(error.exception.failure.outcome, "permission_denied")
        self.assertEqual(error.exception.restore_failures, ())
        self.assertEqual(self.backend.values, {41: 0, 42: 3})
        self.assertEqual(self.backend.writes, [(41, -5), (42, -5), (41, 0)])
        failure = control.events[3]
        self.assertEqual((failure["previous_nice"], failure["errno"], failure["observed_nice"]),
                         (3, errno.EACCES, None))
        errors = []
        _check_schema(failure, "control_event", _read_json(SCHEMA_PATH), "control", errors)
        self.assertEqual(errors, [])

    def test_verify_mismatch_rolls_back_unconfirmed_write(self):
        self.backend.override_writes[42, -5] = -4
        control = self.controller()
        with self.assertRaises(ControlError) as error, control:
            self.fail("回读必须与请求匹配")
        self.assertEqual(error.exception.failure.outcome, "verify_failed")
        self.assertEqual(self.backend.values, {41: 0, 42: 3})
        self.assertEqual(self.backend.writes[-2:], [(42, 3), (41, 0)])
        failed, restored = control.events[3:5]
        self.assertEqual((failed["observed_nice"], restored["previous_nice"]), (-4, -4))

    def test_readback_syscall_failure_preserves_restore_failure_and_attempts_other_targets(self):
        self.backend.fail_reads.add((42, -5))
        control = self.controller()
        with self.assertRaises(ControlError) as error, control:
            self.fail("目标回读失败")
        self.assertEqual(error.exception.failure.outcome, "verify_failed")
        self.assertEqual([f.outcome for f in error.exception.restore_failures], ["restore_failed"])
        self.assertEqual(self.backend.values, {41: 0, 42: -5})
        self.assertEqual(control.events[-2]["errno"], errno.EIO)
        self.assertEqual(control.events[-1]["outcome"], "ok")

    def test_restore_reports_exited_or_reused_tid_without_touching_it(self):
        for failure in ("target_exited", "identity_mismatch"):
            with self.subTest(failure=failure):
                self.setUp()
                control = self.controller()
                with self.assertRaises(ControlError) as error, control:
                    if failure == "target_exited":
                        self.backend.gone.add(42)
                    else:
                        self.backend.identities[42] += 1
                self.assertIsNone(error.exception.failure)
                self.assertEqual([exc.outcome for exc in error.exception.restore_failures], [failure])
                self.assertEqual(self.backend.writes, [(41, -5), (42, -5), (41, 0)])

    def test_body_exception_still_restores_and_preserves_exception(self):
        with self.assertRaises(KeyboardInterrupt), self.controller():
            raise KeyboardInterrupt
        self.assertEqual(self.backend.values, {41: 0, 42: 3})

    def test_syscall_failure_and_restore_mismatch_are_distinct(self):
        self.backend.fail_writes[42, -5] = OSError(errno.EIO, "设置系统调用失败")
        self.backend.override_writes[41, 0] = -1
        control = self.controller()
        with self.assertRaises(ControlError) as error, control:
            self.fail("设置失败")
        self.assertEqual(error.exception.failure.outcome, "syscall_failed")
        self.assertEqual([f.outcome for f in error.exception.restore_failures], ["restore_failed"])
        self.assertEqual(control.events[-1]["observed_nice"], -1)


class LinuxIdentityTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.proc = Path(temp.name)
        boot_id = self.proc / "sys/kernel/random/boot_id"
        boot_id.parent.mkdir(parents=True)
        boot_id.write_text("boot\n")
        self.stat = self.proc / "41/task/42/stat"
        self.stat.parent.mkdir(parents=True)
        self.write_stat()
        with patch("controller.linux.sys.platform", "linux"):
            self.backend = LinuxNice(self.proc)

    def write_stat(self, tid=42, state="S", parent=None, ticks=1742):
        fields = [state, str(os.getpid() if parent is None else parent), *["0"] * 17, str(ticks)]
        self.stat.write_text(f"{tid} (线程名 ) 含空格\n第二行) " + " ".join(fields) + "\n")

    def controller(self, boot_id="boot"):
        return FixedNice(run_id="n0-linux", boot_id=boot_id, demo_pid=41,
                         threads=[thread("render", 42, ["render"])], target_roles=["render"],
                         target_nice=-5, _backend=self.backend)

    def test_proc_stat_identity_and_single_tid_syscalls(self):
        values = iter((0, 0, -5, -5, 0))
        with patch("controller.linux.os.getpriority", side_effect=lambda *_: next(values)) as read, \
                patch("controller.linux.os.setpriority") as write, self.controller():
            self.assertEqual(read.call_count, 3)
            write.assert_called_once_with(os.PRIO_PROCESS, 42, -5)
        self.assertEqual([call.args for call in write.call_args_list],
                         [(os.PRIO_PROCESS, 42, -5), (os.PRIO_PROCESS, 42, 0)])
        self.assertTrue(all(call.args == (os.PRIO_PROCESS, 42) for call in read.call_args_list))

    def test_wrong_boot_parent_or_reused_tid_is_rejected_before_any_syscalls(self):
        for boot, fields in (("other", {}), ("boot", {"parent": os.getpid() + 1}),
                             ("boot", {"ticks": 9000}), ("boot", {"tid": 45})):
            self.write_stat(**fields)
            with self.subTest(boot=boot, fields=fields), patch("controller.linux.os.getpriority") as read, \
                    patch("controller.linux.os.setpriority") as write:
                with self.assertRaises(ControlError) as error, self.controller(boot):
                    self.fail("身份错误")
                self.assertEqual(error.exception.failure.outcome, "identity_mismatch")
                read.assert_not_called()
                write.assert_not_called()

    def test_identity_is_rechecked_immediately_before_write(self):
        reads = 0
        original_read = _LinuxThread.read

        def read(task):
            nonlocal reads
            value = original_read(task)
            reads += 1
            if reads == 2:
                # 第二次读取已核验，写入前必须再检查变更后的 stat。
                self.write_stat(ticks=9000)
            return value

        with patch("controller.linux.os.getpriority", return_value=0), \
                patch.object(_LinuxThread, "read", read), patch("controller.linux.os.setpriority") as write:
            with self.assertRaises(ControlError) as error, self.controller():
                self.fail("写入前必须重新核验")
        self.assertEqual(reads, 2)
        self.assertEqual(error.exception.failure.outcome, "identity_mismatch")
        self.assertEqual([f.outcome for f in error.exception.restore_failures], ["identity_mismatch"])
        write.assert_not_called()

    def test_post_write_check_does_not_follow_reused_proc_path(self):
        def replace_task(*_):
            task = self.stat.parent
            previous = task.with_name("exited")
            task.rename(previous)
            (previous / "stat").unlink()
            task.mkdir()
            self.write_stat(ticks=9000)

        with patch("controller.linux.os.getpriority", return_value=0) as read, \
                patch("controller.linux.os.setpriority", side_effect=replace_task) as write:
            with self.assertRaises(ControlError) as error, self.controller():
                self.fail("写入后退出必须报错")
        self.assertEqual(error.exception.failure.outcome, "target_exited")
        self.assertEqual([f.outcome for f in error.exception.restore_failures], ["identity_mismatch"])
        self.assertEqual(read.call_count, 2)
        write.assert_called_once_with(os.PRIO_PROCESS, 42, -5)


if __name__ == "__main__":
    unittest.main()
