# E1：openEuler 图形会话冒烟记录

**结果：通过。** 2026-12-10 从干净的源码提交 `7ecc09d8a7587b4cfd86d09225f061dc48ce2c12` 在 openEuler 24.03 LTS SP3 (aarch64) 客体构建并运行。Qt 6.5.2 以 `xcb` 连接客体的 Xorg，实际图形后端为 OpenGL。目标环境、设备与权限见 [E0 环境记录](environment-setup.md)。

## 复跑

在 Linux 图形会话中从仓库根目录运行：

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build build
for profile in light heavy; do
  run_dir=$(.venv/bin/python -m runner --config "configs/e1-$profile.json" --output-root runs) || break
  .venv/bin/python tools/validate_run.py "$run_dir" || break
done
.venv/bin/python -m unittest discover -s tests -q
```

两档使用相同种子、16,666,667 ns 槽位周期、0.5 秒预热和 3 秒采样，绑定客体 CPU 0–3。轻档每次更新对 256 个点做 8 轮变换，重档对 4096 个点做 64 轮。迟到时只执行当前槽位，明确标记被越过的槽位；已经开始的计算执行完固定轮数。负载还未在 K0 校准，配置中的 8 ms 预算是候选值。第三轮用 `QSG_RENDER_LOOP=basic` 单独运行轻档，检查两个角色共用一个 TID 的情况。

## 结果

| 运行 ID | 渲染循环 | GUI TID | render TID | 实际更新 / 跳过 | `FRAME_SUBMIT` |
| --- | --- | ---: | ---: | ---: | ---: |
| `e1-light-181047d467f1` | threaded | 9549 | 9554 | 210 / 0 | 209 |
| `e1-heavy-8e244a1b9ac3` | threaded | 9559 | 9564 | 210 / 0 | 210 |
| `e1-light-fb4168f5a21c` | basic | 9629 | 9629 | 209 / 1 | 208 |

三轮都走完 `ready → drained → done`，demo 退出码为 0，应用缓冲报告零丢失，运行目录通过 v1 契约校验。每轮都记录了实际消费修订、渲染进出和线程生命周期；basic 一轮在 metadata 中记录一个身份、两个角色。Runner 在 ready 后用 `/proc` 核对了 TID、启动 tick、原始 nice 和 CPU 范围。客体上的 56 个 Python 测试全部通过，包括坏握手和 SIGTERM 后的 worker 回收。

完整运行目录保存在客体与开发机的 `runs/`（Git 忽略）。上表按运行期内全部记录计数，包含预热和排空期；原始 `app_events.csv` 的 SHA-256 依上表顺序为：

```text
a6bc04d8190b3319d4ca07b3021c6719b8a37a240bb775e2ecdd996a88ee7e42
66521241adb2a3750aad597d29af616df19601e6ee608f285fc0dda20e51234e
808afaed846f373db2f28e0fb7cd517f08da90a920d5080d803faa5993c4990e
```

本轮只验证启动、采样、正常退出和数据完整性。默认 nice 未变，后台竞争与内核调度采集均关闭，分析器未运行；`revision_submission` 仍为 `unverified`。`FRAME_SUBMIT` 是 Qt `frameSwapped` 回调计数，不能从它推断实际显示掉帧或性能收益。
