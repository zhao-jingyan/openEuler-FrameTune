# N0 固定 nice 控制

通过关口 A-R 且 T0 冻结目标角色后，R3 可在 Linux 上对本轮由 runner 直接启动、已登记且仍存活的 demo 线程使用 `FixedNice`。输入使用本轮 `run_id`、启动 ID `boot_id`、runner 启动的 demo PID、经 S0 校验的 ready 线程登记、冻结的 `target_roles` 和固定的 `target_nice`。nice 接受 `[-20, 19]` 内的整数。默认策略不进入这个控制作用域。

`FixedNice` 是进程内接口。Linux 后端要求目标是调用进程的直接子进程中的线程。每次读取、设置和恢复都会通过 `/proc/<pid>/task/<tid>/stat` 核验启动 ID、所属进程、父进程、TID 和 starttime，并在每次 nice 系统调用前后核验线程身份。调用者须在恢复完成前保持 demo 存活。Linux 的 nice 调用仍以数字 TID 寻址，身份核验和系统调用之间存在竞态窗口。

R3 在所有目标设置成功并回读一致后才可开始采样。收到 demo `drained` 后先离开控制作用域完成恢复，再让 demo 退出。`FixedNice` 会在进入失败或作用域异常退出时尝试恢复所有可能被修改的目标，并在个别目标恢复失败后继续尝试其余目标。runner 应让正常停止、stdin EOF、SIGINT 和 SIGTERM 都进入同一清理路径，并在恢复期间避免再次中断清理。强制杀死控制进程可能丢失尚未写出的事件，也会阻止恢复。

```python
from controller import FixedNice

control = FixedNice(
    run_id=run_id,
    boot_id=boot_id,
    demo_pid=demo.pid,
    threads=registered_threads,
    target_roles=frozen_roles,
    target_nice=fixed_nice,
)
try:
    with control:
        run_until_demo_drained()
finally:
    control.write_events(run_dir)
```

`ControlError.failure` 保留触发清理的错误，`ControlError.restore_failures` 保留逐目标恢复失败，`control.events` 保留 S0 记录。`write_events` 原子导出 `control_events.csv`。任一控制失败应使本轮退出性能对照。即使设置回读失败后成功恢复，恢复行的 `previous_nice` 也必须记录实时旧值。当前目录校验器只用成功的设置行推进旧值账本，R3 联调时须核对这种失败场景的账本规则。

本地接口测试使用模拟后端、模拟 procfs 和模拟 nice 系统调用。

```sh
python -m unittest discover -s tests -p test_controller.py -v
```

2026-12-11 在 openEuler ARM64 客体完成 15 项接口测试，并对本校验程序自行启动的子线程实测 `0 → -5 → 0`。正常退出、主动抛出异常后均读到恢复值；两次均留下 read/set/restore 事件。原始实测在 `runs/r1-20261211/n0-live.jsonl`。此验收未对 Qt 线程改 nice。

R3 已在同一客体将该接口接入 runner，并在真实 Qt 渲染线程上核对了设置、回读和恢复的时机。见 [K5 与 R3 记录](../docs/k5-render-submit.md)。
