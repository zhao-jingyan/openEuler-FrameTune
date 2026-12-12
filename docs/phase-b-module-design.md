# Phase B 模块与机制设计：持续竞争时，帧晚在哪里？

基线是 `phase-a-v2-baseline`（`f8ce41f`）。这是归档 Phase A v2 结果的仓库提交；首轮 VM 使用的源码包 revision 是 `4c85e46`，两者不要混作同一构建身份。下文的**现状**来自该基线的源码与首轮报告；**假设**给出可反驳的解释；**提案**是待实验的改动，不是已实现的能力或已取得的收益。

首要问题是：在 4 个 vCPU 同时面对 4 个持续工作的后台 worker 时，能否让更多更新赶上**原定**的提交截止，而不靠跳过更新或饿死后台？建议保留 S2 作无帧控制的参照，在 S3 上一次只改一个因素。不先加大 RT 优先级，也不因某个 p99 下降就选定默认内核。

**后续实验结果**：已做完[五档独立复现](phase-a-v2-reproduction-2026-12-13.md)和[持续竞争归因](phase-b-bottleneck-2026-12-13.md)。当前优先项改为拆 `glXSwapBuffers` 内的阻塞及唤醒路径；本设计的 margin / VIP 消融保留为候选，不优先于已测出的提交路径。

## 现状：从一次更新到一次调度提示

| 环节 | 谁做什么 | 边界在哪里 |
| --- | --- | --- |
| 定时与负载 | `runner/` 给出共同起点、预热和采样窗；`runner/background/` 制造竞争。[heavy 配置](../configs/e1-heavy.json)固定约 16.67 ms 一次更新。 | 后台是被测资源的竞争者，其吞吐是成本，不是调参手段。 |
| GUI 发起 | [demo 的 `Run::tick()`](../demo/main.cpp) 按绝对槽位计时，迟到时先记 `UPDATE_SKIPPED`，只对当前槽产生 `UPDATE_REQUEST` 和新 `revision`。随后计算波形、记 `STAGE_END`、调用 `item->update()`。 | `--rtg` 下才在计算前由 GUI 调用 `beginFrame(0)` 并设置 Build margin `-3`。计时器醒晚导致的预算损失，不能靠本次 Begin 追回。 |
| Render 消费与提交 | `beforeFrameBegin` 分配 `frame_id`；绘制回调通过 `SYNC_CONSUME` 记录实际消费的 revision。`beforeRendering` 登记当前 TID、设置 Render margin `-5`；`afterRendering` 记渲染结束。`frameSwapped` 的有效 `onSwap()` 记录 `FRAME_SUBMIT`，随后设置 Submit margin `-13` 并 End。 | 阶段控制仅在启用 RTG 时发生。`frame_id` 与 `revision` 不必一一对应；`RtgController::active_` 使活动窗口中的重复 Begin 不另开帧。**Submit margin 写在软件提交时间戳之后**，不能解释同一帧已发生的按时提交。 |
| 控制接口 | `RtgController` 启用 RTG、建 VIP 组（RT 线程数参数为 5）、设置 60 Hz、先加 GUI，再按实际回调 TID 去重加线程。[`LinuxRtg`](../src/frametune/backend/linux_rtg.cpp) 封装 `/proc/self/sched_rtg_ctrl` 的 ioctl、组查询及销毁。 | 5 不是实测加入线程数。Begin/Margin/End 按**调用线程的当前组**生效，不是把组号交给旁路线程执行。全局 enable/disable 不是每组私有开关。 |
| 内核反馈 | [内核补丁](../kernel/rtg/patches/openEuler-frame-rtg.patch)中的 `rtg_ctrl.c` 把 Begin/End 变为帧状态与时间戳；`frame_rtg.c` 的 `set_frame_margin()` 设定“帧周期取整毫秒 + margin”的虚拟负载时间尺度。帧组 tick 按经过时间与组负载更新 `frame_vload`、`frame_util`，经 `sched_set_group_normalized_util()` 更新组需求和首选簇。 | 更负的 margin 令虚拟负载更早爬升，不会改变软件截止。VIP 入组另有调度类/优先级路径，可在条件满足时进入 FIFO；它与 margin 不是一个旋钮。首选簇也不是实际迁核或 VM 提频的证据。 |
| 测量 | [`analyze/main.py`](../analyze/main.py) 用采样窗内计划发出的**实际请求**匹配同 revision 首次 `FRAME_SUBMIT`（可匹配到排空期）；[`revisions.py`](../analyze/revisions.py) 核对绘制证据。 | 截止为 `planned_ns + update_period_ns`，不是“实际醒来后再给一周期”。按时率分母为请求数，未提交算 miss；跳过的槽位不入分母，要另报。lateness p99 只覆盖已提交请求，按时记零。这里不测显示器实际呈现。 |

## 现状与假设：把 S2、S3 的两次比较拆开

[S2 配置](../kernel/rtg/setups/S2-rtg-core.config)与 [S3 配置](../kernel/rtg/setups/S3-frame-rtg.config)都启用 WALT 和 RTG core，都关闭 RT 线程 LIMIT 和 RTG DEBUG。WALT 提供窗口化运行负载；core 提供相关线程组、组负载记账和调度挂点。比如 `update_group_demand()` 遇到无组任务就返回，不能从“编进 core”推导出“GUI 已被当成帧组”。

- **S2 default → S3 default：比较编入帧扩展的差异。** S2 没有帧控制节点（见 [proc guard 修正](../kernel/rtg/patches/0004-fix-rtg-core-proc-guard.patch)）；S3 额外编入 `frame_rtg.o` 和 `rtg_ctrl.o`，但不传 `--rtg`，demo 仍不建组、不开帧。如果两者不同，不能归功或归咎于阶段 margin。
- **S3 default → S3 controlled：比较同一内核上的整套活动控制。** 后者同时改变组成员、VIP 策略和帧窗口反馈，不是“单测 margin”。S4 还多一个编译期开关 `CONFIG_SCHED_RTG_RT_THREAD_LIMIT`，不是 S3 的运行时策略，不能拿它替代这组对照。

[Phase A v2 首轮表](phase-a-v2-results-2026-12-12.md)给出了以下持续 4 路结果（每格 9 轮，各指标取轮中位数）：

| 条件 | 按时率 | 未提交率 | lateness p99 | 最长连续 miss | 后台 task/s |
| --- | ---: | ---: | ---: | ---: | ---: |
| S2 default | 10.4% | 0.00% | 13.29 ms | 34 | 50,660 |
| S3 default | 7.4% | 0.56% | 26.12 ms | 35 | 49,562 |
| S3 controlled | 13.6% | 0.00% | 12.33 ms | 28 | 49,573 |

按表中数值，S2 → S3 default 的 p99 是**变长**，晚两周期及以上的比例也由 0.00% 升至 2.78%（基线 tag 的首轮报告观察段方向措辞有误，当前分支已更正）。激活 S3 控制后长尾缩短，但仍有约六分之五的请求错过截止。同步 burst 中 S2 / S3 default 的按时率则为 91.1% / 76.7%；不能只做饱和场景，更不能把这一天的排序写成因果结论。

## 提案：先找丢掉的毫秒，再选控制点

对一个有提交的 revision，可以把总耗时分成三段：**计划时刻 → GUI 实际请求 → GUI 算完 → 对应提交**。第三段还可用 `SYNC_CONSUME` 和 Render 事件细分。先按按时、刚超时、长串 miss 分桶，对照 GUI/Render 是在运行、可运行但等 CPU，还是阻塞；没有提交的请求和跳过的槽单列，不给它们虚构延迟。

| 待验证的解释 | 最小试验（均为提案） | 什么结果会否定它 |
| --- | --- | --- |
| S2/S3 default 的差异来自竞争时的排队，或者仅是启动批次/虚拟化波动。 | 先跨日复跑原矩阵，不改内核或 bench。再对两个 default 做独立归因轮：核对组状态、GUI 定时迟到、GUI/Render 的 runnable wait 与实际运行时间。 | 排序不复现则停止解释配置差；若耗时差主要在阻塞而非排队，就不把它归到 CPU 选核或 RT 优先级。 |
| S3 controlled 主要靠关键线程优先运行，而非阶段负载曲线。 | 在 S3 做一组消融：保持相同组、帧率、Begin/End 与原 margin，统一将建组、组属性、加线程的类型从 `Vip` 换作 `NormalTask`。核对两个实际 TID 的组号和调度类，再与原 controlled 配对比较。 | 类别确实改变，排队和按时率却未变，则没有证据扩大 VIP 使用；若类别没有按设计改变，该轮不能检验假设。 |
| 大量请求只晚一点：GUI 已经醒来，但 Render 接手时原定截止所剩时间不足。 | **候选策略**放在 demo 控制器，不改内核 ABI：先只改 Render margin。用实际消费的 revision 找原定截止，在 `beforeRendering` 比较剩余时间与预先冻结的 Render 预算；余量不足且尚未过期，仅本帧从原 `-5` 切到一个预登记、更负且在内核合法范围内的值。每帧最多切一次；缺匹配、已过期或余量充足均沿用原值，End 后清状态。Build、Submit、VIP、负载不动。 | 先确认 `FRAME_MARGIN` / `FRAME_MAX_TIME` 和 `frame_util` 确实响应；若 wait 未缩短、主要耗时其实在 GUI 唤醒前，或只改善已提交帧的 p99 而没增加按时数，就撤掉候选，不继续加码。 |

策略只读应用已有时刻并在实际帧线程执行；`src/frametune/` 继续只管 ABI。实验层负责条件、顺序和阈值；`collector/`、`analyze/` 只负责证据，不在测量代码里偷偷开控制。策略选择、剩余时间和实际 margin 如需新增记录，应只放入单列的诊断轮；沿用原策略的对照要用同一构建。调试轨迹可按组号、线程身份和已对齐时钟关联，不能凭 ioctl 返回成功就断言负载已改变。

## 验收与失败回退（计划，不是结果）

1. **先过资格门。** 按[机器状态计划](machine-state-plan.md)核对快照、boot、内核/config、bench 摘要、CPU 集及采样窗；候选 demo 单列版本和摘要，不冒充冻结二进制。检查请求/提交审计、事件无丢失、同组目标 TID、应有的 Begin/End 配平和空 `rtg_error`。主性能轮关闭 scheduler trace；归因轮另跑，时钟未验证、调度区间不全时标为不可归因，不拼入性能表。
2. **预先定对照。** 原矩阵跨日方向可复现后再筛选；主场景固定 `e1-heavy × continuous-4`，无后台与同步 burst 检查退化。主对照是同一 S3 构建的原 controlled，S3 default 用于确认控制的净效果，S2 default 作为跨内核参照。按[实验协议](experimental-protocol.md)每格先筛选 9 轮，入选后正式 15 轮；同内核策略同 seed/轮次交错配对，独立启动的 setup 梯不伪作配对。不混合旧 stock 批次或 trace 轮。
3. **只把按时提交增加算作主收益。** 按协议，主场景 miss rate 相对目标对照至少下降 10%，且绝对下降至少 2 个百分点；95% CI 不跨零，预定义比较族经 Holm 校正后 `p < 0.05`。例如对照按时率若为 13.6%，则 miss rate 为 86.4%；仅满足相对门槛就需要按时率达到约 22.24%，不是升至 15.6% 即可。用当批对照判定，不把这个示例当固定目标。
4. **同时查代价。** 逐轮计算后报中位数、IQR 和原始轮值，不跨轮拼 p99；已提交不足 100 帧则标记该轮 p99 低置信度。并列未提交率、晚两周期比例、最长连续 miss、计划/请求/跳过数；不能用更多跳槽换按时率。lateness p99 和连续 miss 不明显恶化，`stage_p95`、`request_to_submit_p99` 的退化不超过“对照的 10% 与 0.25 ms 的较大者”；同场景后台总吞吐下降不超过 10%，另看每个 worker 是否受饿。无后台吞吐记不适用，不记零。
5. **失败时退到有名字的条件。** 身份不符、加线程/帧操作失败、计数不平或组残留：留存失败记录，不把半途失控轮当 default；确认线程、组与全局状态清理后才重测。新策略未过主指标或任一护栏：撤去新分支，恢复原 S3 controlled 的固定 margin；若原 controlled 本身不适用，则不传 `--rtg`，记作 S3 default。若回归只在 S3 相对 S2 可复现，退回 **S2 default 做独立内核对照**，而非在 S2 上尝试帧 ioctl。跨日反向、区间跨零或其他场景明显退化，都不晋升默认策略；分别记录“证据不足”或具体场景代价。
