# K0 无竞争校准

2026-12-11，在 openEuler 24.03 LTS SP3 ARM64 客体上运行 Xorg、Qt 6.5.2 OpenGL/threaded。默认 nice，CPU 0–3，无后台竞争、无调度追踪。种子为 42，阶段预算为 8 ms。每组轻重档交替各三次，每轮预热 2 秒、采样 20 秒。逐轮要求轻档阶段 p95 ≤0.5 ms、重档 p95 在 4–7 ms、两档 p99 ≤8 ms、计划槽位跳过率 ≤0.5%，无事件丢失、坏配对或运行失败。

首次短跑遇到 Xorg 关屏，回调节奏降到约 1 Hz，480 个槽位跳过 464 个。后续采样前唤醒显示输出并关闭会话的 DPMS 和屏保。第一批 60 Hz 重档采用 `4096×384`，有一轮跳过 7/1200；其中部分时间与其他客体测试重叠。第二批重档 `4096×352` 两轮跳过 9 和 10 个槽位。第三批启用独占锁，重档 `4096×320` 仍有 7、9、24/1200 次跳过，轻档也有一轮 7/1200；第三批重档阶段 p95 为 4.896–5.003 ms、p99 为 5.912–7.449 ms。60 Hz 三批均不用于冻结。

第四批改用 20,000,000 ns 槽位周期（50 Hz），保留第三批工作量和原先全部验收阈值。原始测量位于 `runs/k0-20261211/`，包含校准协议、各轮配置、事件和统计。这个周期是应用更新目标，不能解释成显示刷新率。

| 50 Hz 校准运行 | 阶段 p95（ms） | 阶段 p99（ms） | 跳过 / 计划 |
| --- | ---: | ---: | ---: |
| `k0-cal4-light-c41acceecb1c` | 0.019 | 0.053 | 0 / 1000 |
| `k0-cal4-heavy-2ea2b0bf4eb0` | 5.392 | 6.006 | 0 / 1000 |
| `k0-cal4-light-c5f419b5031d` | 0.011 | 0.024 | 0 / 1000 |
| `k0-cal4-heavy-176aaa9d45bd` | 5.536 | 6.303 | 2 / 1000 |
| `k0-cal4-light-0b0d9434184d` | 0.012 | 0.038 | 0 / 1000 |
| `k0-cal4-heavy-fcbe06724b43` | 5.774 | 7.229 | 5 / 1000 |

六轮完整性与全部阈值均通过。冻结 [轻档](../configs/k0-light.json) `256×8`、[重档](../configs/k0-heavy.json) `4096×320`、种子 42、50 Hz 槽位及 8 ms 预算。只冻结 `workload`；后续实验仍须完成目标和正式协议冻结。K3、K4 使用另行记录的[预设判据](p1-criteria.md)。

在客体的 Xorg 会话环境中独占复跑，保存 runner 输出的路径，再逐轮生成 `summary.json`：

```bash
export DISPLAY=:0 XAUTHORITY="$HOME/.Xauthority" QSG_RENDER_LOOP=threaded QSG_RHI_BACKEND=opengl
flock -n /tmp/frametune-guest-experiment.lock bash -eu -c '
  xset dpms force on; xset -dpms; xset s off
  for rep in 1 2 3; do
    for profile in light heavy; do
      python -m runner --config "configs/k0-$profile.json" --output-root runs/k0-repeat
    done
  done
'
python -m analyze --run-dir "$RUN_DIR"
```
