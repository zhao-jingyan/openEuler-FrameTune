# OpenHarmony RTG / Frame RTG 社区原始资料复核

## 结论先行

OpenHarmony 社区的原始材料并没有把 RTG 描述成一个“保证每帧按时完成”的独立调度器。更准确的理解是：

```text
WALT
  → RTG：把关键线程放进相关线程组，单独统计/预测负载，并参与 cluster/频率选择
  → Frame RTG：把 RTG 负载统计切成帧窗口，在帧开始/结束和 margin 变化时更新供给
  → 用户态帧感知：根据 UI/render 的绘帧阶段，在合适的时间点驱动 Begin/Margin/End
```

`CONFIG_SCHED_RTG_RT_THREAD_LIMIT` 是 Frame RTG 中的安全阀：限制被提升为 RT 线程的数量，防止“关键线程优先供给”扩散成全局 RT 线程泛滥。它不是一个与 RTG、Frame RTG 并列的调度策略，也不应预期单独带来性能提升。

因此，本项目当前的五档 setup 仍然成立，但解释要更严格：

| setup | 实验含义 | 社区机制对应 |
|---|---|---|
| S0 Vanilla | WALT/RTG/Frame RTG/LIMIT 全关 | 基线，不是 OpenHarmony RTG 产品路径 |
| S1 WALT | 只有 WALT | RTG 的内核依赖层，用于隔离 WALT 本身影响 |
| S2 RTG core | WALT + RTG，Frame RTG 关 | 静态相关线程组、分组负载统计/cluster 能力 |
| S3 Frame RTG | WALT + RTG + Frame RTG | 逐帧统计和帧供给路径 |
| S4 Frame RTG + LIMIT | S3 + RT 线程数量限制 | S3 的安全约束版本，验证 RT 线程上限的代价/收益 |

### 原始资料目录

本文只使用 OpenHarmony 官方仓库和官方文档，源码链接尽量固定到可复核版本。

| 材料 | 用途 |
|---|---|
| [RTG 内核文档](https://github.com/openharmony/docs/blob/master/zh-cn/device-dev/kernel/kernel-standard-sched-rtg.md) | 社区对 RTG 能力、配置和基本操作的公开说明 |
| [frame_aware_sched README（固定提交）](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/README_zh.md) | 用户态帧感知部件的架构说明 |
| [frame_info_const.h](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/common/include/frame_info_const.h) | UI 绘帧阶段事件定义 |
| [frame_ui_intf.cpp](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/frame_ui_intf.cpp) | 应用进程如何发出帧阶段事件 |
| [rme_core_sched.cpp](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_collector/src/rme_core_sched.cpp) | 固定版本中实际采用的 Begin/Margin/End 参数策略 |
| [intellisense_server.cpp](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_policy/src/intellisense_server.cpp) | 前后台、UI/render 线程和 RTG 生命周期 |
| [kernel RTG Kconfig](https://github.com/openharmony/kernel_linux_5.10/blob/master/kernel/sched/rtg/Kconfig) | RTG、Frame RTG、RT thread limit 的依赖关系和官方定义 |
| [kernel frame_rtg.h](https://github.com/openharmony/kernel_linux_5.10/blob/master/kernel/sched/rtg/frame_rtg.h) | 帧窗口、margin、RT 线程上限等常量 |
| [kernel frame_rtg.c](https://github.com/openharmony/kernel_linux_5.10/blob/master/kernel/sched/rtg/frame_rtg.c) | 帧负载、RT 线程提升和上限实现 |
| [kernel rtg_ctrl.c](https://github.com/openharmony/kernel_linux_5.10/blob/master/kernel/sched/rtg/rtg_ctrl.c) | 用户态控制入口、Begin/End/Margin 的内核语义 |

内核仓库的相关演进也值得保留：

- [`3591af0053c8`](https://github.com/openharmony/kernel_linux_5.10/commit/3591af0053c8)：引入 frame-based RTG；
- [`1b8c3ed80f78`](https://github.com/openharmony/kernel_linux_5.10/commit/1b8c3ed80f78)：支持限制组内实时线程数量；
- [`75a45686857e`](https://github.com/openharmony/kernel_linux_5.10/commit/75a45686857e)：引入 frame-based load tracking；
- [`e670b562f123`](https://github.com/openharmony/kernel_linux_5.10/commit/e670b562f123)：适配 `frame_aware_sched`；
- [`a60c6bd967bd`](https://github.com/openharmony/kernel_linux_5.10/commit/a60c6bd967bd)：为 FFRT 调整 Frame RTG 的 scale。

## 1. 社区公开说明到底承诺了什么

### 1.1 RTG 的公开定义

官方 RTG 文档把能力概括为：对一组关键线程单独进行负载统计和预测，设置优选 CPU cluster，并根据分组负载选择合适的 CPU 调频点。官方配置说明同时明确：`CONFIG_SCHED_RTG` 依赖 `CONFIG_SCHED_WALT`，Frame RTG 和 RT thread limit 是更上层的可选能力。

这意味着 RTG 的核心价值不是“给某个线程加一个固定优先级”，而是改变调度器观察和供给关键线程的方式：

1. 线程先被识别并加入相关线程组；
2. 组内负载被单独汇总；
3. 调度器用组负载参与 CPU/频率供给；
4. Frame RTG 再用帧边界和帧阶段把供给时机变成动态反馈。

官方文档给出的 `/proc/<pid>/sched_group_id` 示例，说明“加入组”是机制的基本操作；它并没有声称加入组本身就等价于帧率提升。

### 1.2 frame_aware_sched 的系统架构

`frame_aware_sched` README 将系统拆成两个执行侧：

- App 进程内的绘帧信息收集组件：负责帧事件、滑动场景策略和模型处理；
- 系统服务进程内的帧感知调度机制组件：负责事件处理、应用管控、调度参数和 RTG 分组管理。

这里有一个对我们实验非常重要的含义：社区方案不是“demo 线程调用几个 ioctl”这么简单，而是依赖系统生命周期和应用状态信息。至少包含：

- 应用前后台变化；
- 窗口焦点变化；
- UI 线程和 render 线程的发现/更新；
- RTG group 的创建、加线程、销毁；
- 帧阶段事件从应用侧同步送入调度策略。

### 1.3 社区没有在这些材料中给出的内容

在上述官方文档、README 和固定源码中，没有找到可复核的统一 A/B 性能数据、功耗数据或公平性预算。因此，不能把“社区采用了该机制”解释为“社区已经证明所有场景都能改善”。本项目的实验仍然需要自己证明：在哪个负载区间、哪个线程集合和哪个帧阶段协议下，改善是稳定且可重复的。

## 2. 内核源码：RTG、Frame RTG、LIMIT 的真实关系

### 2.1 Kconfig 关系

官方 Kconfig 给出的是一条明确的依赖链：

```text
SCHED_WALT
  └── SCHED_RTG
        └── SCHED_RTG_FRAME
              └── SCHED_RTG_RT_THREAD_LIMIT
```

具体语义是：

- `SCHED_RTG`：把相关线程设置到一个 group；
- `SCHED_RTG_FRAME`：支持 frame-based RTG，并按帧统计负载；
- `SCHED_RTG_RT_THREAD_LIMIT`：限制 Frame RTG 中 RT 线程的数量；
- `SCHED_RTG_DEBUG`：提供 debug 节点，主要用于观测，不是调度策略本身。

这正是我们把 LIMIT 放在 S4、作为 S3 的安全约束变体的依据。它不应被命名成独立的“LIMIT 调度器”。

### 2.2 RTG 的基本路径

从内核结构和控制入口看，RTG 至少承担三类工作：

1. **成员管理**：创建 group、向 group 加/移线程、销毁 group；
2. **组级负载**：以 WALT 的窗口为基础维护 group 的 runnable/执行负载；
3. **供给选择**：组负载参与 normalized util、优选 cluster 和频率更新。

因此 S2 的实验问题不是“帧优化有没有生效”，而是“RTG 这层基础分组/统计路径是否改变了 scheduler 行为”。S2→S3 才是在问“加入帧窗口和帧时序反馈后是否进一步改善”。

### 2.3 Frame RTG 的帧窗口语义

Frame RTG 的内核数据结构包含 frame rate、frame time、上一帧执行/负载、当前 frame util、frame vload、margin 和 min/max util 等字段。源码还定义了：

- 默认 frame rate 为 60，支持范围为 1–120；
- 默认 `max_rt_thread_num` 为 5；
- 全局 Frame RTG RT 线程上限为 20；
- margin 会影响 `max_vload_time`，即虚拟负载被提升的时间窗口。

从源码路径看，帧控制不是简单的“把线程永远设为 FIFO”：

1. frame sched state 开启时，开始记录当前帧窗口；
2. 帧开始时滚动上一帧负载并计算 frame util/vload；
3. margin 更新会改变虚拟负载时间线；
4. 帧结束时把计算出的 group util 强制更新给调频/调度路径；
5. 在需要 RT 优先级的情况下，才尝试把组内线程转为 `SCHED_FIFO | SCHED_RESET_ON_FORK`。

这解释了为什么实验必须同时观察 `frame_util`、`frame_vload`、`FRAME_MARGIN`、`FRAME_TIMESTAMP` 和 `rtg_rt_thread_num` 等机制内部证据。只看最终 submit latency，无法判断是帧反馈生效、线程 RT 提升生效，还是 VM 噪声造成了偶然变化。

### 2.4 LIMIT 的真实行为

`CONFIG_SCHED_RTG_RT_THREAD_LIMIT` 打开后，内核维护一个跨 Frame RTG 的 RT 线程计数。源码在把线程提升为 RT 时检查全局计数；达到 `RTG_MAX_RT_THREAD_NUM` 后，不再继续提升，并回退到非 RT 路径。计数超过阈值后还会重新遍历各 Frame RTG group 校正计数，避免线程退出或移组后的计数长期漂移。

所以 LIMIT 的首要目标是控制风险：

- 限制 RT 线程总量；
- 防止多个应用同时申请 Frame RTG 时 RT 优先级扩散；
- 用可观测的计数器支持诊断。

它可能改善系统公平性和稳定性，但在一个只有单个 GUI/render group、且线程数没有触碰上限的 testbench 中，S3 与 S4 可能几乎没有差异。这不是实验失败，而是说明场景没有触发 LIMIT 的机制边界。

## 3. 用户态 frame_aware_sched：社区策略的具体样子

### 3.1 线程和 group 生命周期

固定版本的 `IntelliSenseServer` 在应用进入前台时创建 RTG group，并把 UI 线程和 render 线程加入该 group；应用进入后台或进程死亡时调用 `EndScene` 并销毁 group。render TID 后到时也有单独的更新入口。

这给我们的 controlled gate 一个直接要求：不能只确认 `BeginFrameFreq` 返回成功，必须同时确认：

- RTG group 创建成功；
- GUI/UI 线程确实在目标 group；
- render 线程确实在目标 group；
- 前后台切换或进程退出后 group 能被回收。

### 3.2 帧阶段和 margin

固定版本的 `RmeCoreSched` 使用的策略很窄，但很有代表性：

| 用户态事件 | 固定版本动作 | 直观含义 |
|---|---|---|
| `BeginFlushAnimation` | `BeginFrameFreq` | 开启一帧的帧调度/负载反馈 |
| `BeginFlushBuild` | `SetMargin(-3)` | 进入 build 阶段，调整虚拟负载时间线 |
| `BeginFlushRender` | `SetMargin(-5)` | 进入 render 阶段 |
| `RenderStart` | `SetMargin(-13)` | 更接近提交/显示关键点，采用更激进的 margin |
| `SendCommandsStart` | `EndFrameFreq` | 结束本次帧频率反馈窗口 |

这和我们目前 controlled runner 的 Begin/Margin/End 结构是同一类思路，但不能因此认为两者完全等价。我们还需要逐项核对：

- 当前 demo 是否产生了与 OpenHarmony 相同的阶段顺序；
- margin 的单位和符号是否一致；
- End 的时点是否对应 `SendCommandsStart`，而不是任意的 frame end；
- GUI 和 render 是否共享同一个 RTG group；
- 帧窗口是否连续，还是中间存在大量未配对事件。

### 3.3 源码中的未完成/版本边界

固定版本不能直接当作完整产品实现：

- `frame_trace.cpp` 中部分跟踪接口是桩实现；
- 某些 frame stage 函数为空；
- `SetMaxUtil` 的用户态包装在该版本没有形成完整的参数下发闭环；
- README 的“模型处理/滑动策略/实时供给”是架构目标，不能自动等同于固定提交中每一条路径都已经启用。

这不是否定机制，而是提醒我们在迁移和实验时要区分三层证据：

```text
文档声称的能力
  ≠ 固定版本源码中存在的接口
  ≠ 本项目 openEuler 移植后实际执行到的路径
```

## 4. 对当前实验的直接修正

### 4.1 setup 解释保持五档，但补充“运行时状态”

编译 setup 与运行时 policy 必须分开写：

| 维度 | 当前定义 | 需要新增的验证 |
|---|---|---|
| 编译层 | S0–S4 | `/proc/config.gz`/image config 与实际启动 kernel 一致 |
| RTG 全局状态 | inactive / enabled | `GET_ENABLE`、控制日志和 trace |
| group 状态 | 无 group / 有 group | group id、成员 TID、销毁回收 |
| frame 状态 | 无 active frame / active frame | Begin/End 配对、frame sched state |
| RT 状态 | 无 RT 提升 / 有 RT 提升 | `rtg_rt_thread_num`、线程 policy、LIMIT 是否触发 |

因此我们现有的 `P0-inactive` 和 `P1-frame-controlled` 还不够描述机制是否真正走通。建议在 manifest 中增加以下 gate 字段：

```text
rtg_enabled
rtg_group_id
ui_tid_in_group
render_tid_in_group
begin_count
end_count
margin_count
active_frame_count
rt_thread_count
limit_rejection_count
cleanup_ok
```

### 4.2 testbench 必须覆盖“没有触发机制”和“触发机制”的两端

社区机制的工作区不是越重越好，而是存在一个临界区间：有足够竞争使调度供给成为瓶颈，但又没有完全过载到任何策略都只能连续 miss。

建议继续使用三类场景标签：

- **underloaded**：Vanilla on-time > 90%，机制没有太多可改善空间；
- **informative**：Vanilla on-time 约 40%–80%，适合观察 deadline、尾延迟和后台代价的权衡；
- **overloaded**：Vanilla on-time < 15%，适合验证连续 miss 和极端尾延迟，但不适合把 on-time 提升作为主要成功标准。

当前 `F2-steady-heavy + B3-continuous-4` 更接近 overloaded；`B0-none` 更接近 underloaded 且受 VM 时间漂移影响明显。下一轮应优先用 screening 找到 1–2 个 informative scene，再做完整 S0–S4 确认实验。

### 4.3 指标分成体验、机制、代价三组

#### 体验结果

- software submit-deadline miss rate / on-time ratio；
- request→submit p95、p99；
- frame lateness p95、p99；
- unsubmitted；
- late ≥ 2 periods；
- 最大连续 miss。

这里继续使用 `software submit-deadline miss`，不要把它直接写成真实 display/vsync 掉帧。

#### 机制是否生效

- frame begin/end 配对率；
- margin 更新次数和顺序；
- `frame_util` / `frame_vload`；
- preferred cluster 或 group normalized util 更新；
- RTG group 成员；
- RT 线程计数和 LIMIT 拒绝次数。

#### 系统代价

- background task/s；
- 后台线程 runnable wait / runtime（后续从 sched trace 分解）；
- 多应用时的 group 数、RT 线程数和清理情况；
- 具备真实设备条件后再加入频率、功耗、温升。

## 5. 对下一轮实验的建议

### Phase B-0：先做 testbench calibration

不改 kernel，先用少量重复筛选工作区：

- 前台：`F1-steady-light`、`F2-steady-heavy`、`F3-burst-ui`；
- 后台：`B0-none`、`B1-continuous-1`、`B2-continuous-2`、`B3-continuous-4`、`B4-burst-sync-2`、`B5-burst-stagger-2`；
- 优先组合：`F1 × B1/B2/B3`、`F2 × B1/B2/B3/B4/B5`、`F3 × B3/B4/B5`；
- 先跑 `S0 + default`、`S3 + controlled`、`S4 + controlled`，每项 3 轮；
- 目标是找到 baseline 在 informative 区间、且 controlled 有方向性改善的 1–2 个场景。

### Phase B-1：对候选场景做完整确认

对筛出的两个场景：

- S0–S4 全 setup；
- S3/S4 同时比较 default 与 controlled；
- 每条件 15 轮；
- 使用 paired permutation / sign permutation；
- 在 setup × scene 内对指标族做 Holm 校正，并报告效果量和置信区间；
- 同时保存机制 gate，任何 gate 失败的轮次不得并入正式结果。

### Phase B-2：专门验证 LIMIT 的边界

如果目标是说明 S4 的价值，必须设计会触发它的场景，而不是只在单个 GUI/render group 下比较：

- 两个或更多前台/渲染 group 同时 active；
- 增加多个可被提升的 RTG 线程；
- 记录 `rtg_rt_thread_num`、每个 group 的 `curr_rt_thread_num` 和被拒绝提升的次数；
- 主要评价公平性、后台吞吐和连续 miss，而不是期待 S4 比 S3 更快。

## 最终判断

OpenHarmony 原始材料支持我们继续做 testbench 改进，但它也明确提示了改进方向：

1. 先把“组成员和帧事件真的走通”作为机制 gate；
2. 再找处于临界负载区间的场景，而不是只测完全空闲或完全过载；
3. 把 Frame RTG 看成逐帧供给反馈，把 LIMIT 看成安全/公平性约束；
4. 以体验、机制、代价三组指标同时给结论。

如果 Phase B-0 找不到稳定的 informative scene，项目仍然可以形成有价值的机制验证结论：我们能明确指出 OpenHarmony 机制需要什么输入、在哪些负载区间才有发挥空间，以及在当前 openEuler + Parallels VM 环境中哪些效果无法被可靠观测。
