# Test bench、setup 与 metric：研究框架与实验口径

## 研究问题

本项目研究：在固定 UI 输入与后台负载场景下，User 层向 kernel 提供不同程度的任务信息时，不同 kernel 调度机制如何响应，以及这些响应能否更及时地完成 UI frame。

研究重点不是复刻 OpenHarmony 的完整系统服务，而是把 OH 帧调度的关键信息关系转化为受控实验：UI frame 是需要完成的任务；User 层可以标识关键线程/frame、报告执行阶段，并描述与 UI 有关的后台线程；kernel 根据收到的信息执行调度。

## 已有实验基础：继承，不重做

已有 VM 与机制工作是本研究的实验底座：

- 复用已验收的 Parallels runner VM 和 v2 黄金快照 `phase-a-v2-runner-golden-20261212-4c85e46`，固定 4 vCPU、4096 MiB RAM；继续使用已验证的恢复、启动身份校验和结果导出流程。若该快照或来宾状态发生变化，先按机器状态文档验收，不默认重装 VM。
- 复用现有 S0-matched、S1–S4 kernel bank、RTG 内核移植及 ioctl/trace 验证；它们帮助隔离 vanilla、WALT、RTG core、Frame RTG 和 LIMIT 的内核差异。它们是重要的机制基础，但需要与 User 层提示策略交叉定义，才能回答本阶段的问题。
- 复用现有 F2 连续 60 Hz waveform、后台 worker 及 runner/collector。既有 `B0-none`、`B3-continuous-4`、`B4-burst-sync-2` 等场景和 Phase A 数据继续作为基线。采用已确认的 `F3-burst-ui` 定义：每秒派发 10 个连续的 60 Hz 重负载 frame，随后空闲 50 个帧周期。
- 复用当前指标口径：以应用软件 `FRAME_SUBMIT` 作为提交观测点，deadline 为 `planned_ns + update_period_ns`，迟交或未提交均计入 deadline miss；同时报告提交时延和原始请求/提交/未提交计数。它不表示显示器实际 presentation。

所以本阶段不是从零搭 VM 或推翻旧实验，而是在已固定的环境和机制证据上，补齐 UI burst 场景及 User 信息维度，并确保相同 test bench 可跨 setup 重放。

## 三层实验结构

```text
Test bench：生成可重复的 UI 输入、frame 工作量和后台任务
    ↓ 任务及可选提示
User 层策略：决定给 kernel 哪些信息、何时提供
    ↓ kernel 接口调用
Kernel 策略：接收信息并选择调度响应
    ↓
Metric：按请求与提交记录判断 frame 是否及时完成、是否掉帧
```

### 1. Test bench：固定场景

前台工作量与后台竞争分开配置。第一轮固定以下六个核心场景：

| ID | UI/frame 输入 | 后台压力 | 要回答的问题 |
| --- | --- | --- | --- |
| `T1-light-idle` | F1：轻量 waveform，连续 60 Hz | B0：无 worker | 低压力下调度机制是否引入开销 |
| `T2-heavy-idle` | F2：重 waveform，连续 60 Hz | B0：无 worker | 前台自身重负载时的表现 |
| `T3-heavy-medium` | F2：重 waveform，连续 60 Hz | B2：2 个持续 worker | 中等持续竞争下的表现 |
| `T4-heavy-saturated` | F2：重 waveform，连续 60 Hz | B3：4 个持续 worker | 4 vCPU 上的饱和持续竞争 |
| `T5-ui-burst-idle` | F3：每秒 10 个连续的 60 Hz 重负载 frame，之后空闲 50 个周期 | B0：无 worker | 偶发 UI 操作自身的 frame 响应 |
| `T6-ui-burst-saturated` | 同 F3 | B3：4 个持续 worker | 偶发 UI 操作遇到饱和竞争时的表现 |

F1、F2 沿用现有 `e1-light`、`e1-heavy` 输入和 60 Hz 帧周期；F3 沿用 F2 单帧工作量。同步后台 burst `B4-burst-sync-2` 暂不进入六个核心场景，作为核心矩阵之后的补充压力形态。现有 `burst-sync` 是后台 burst，不得当成 UI burst。

场景配置还须固定 seed、worker 工作量、预热期、采样时长、输入计划时间和重复次数。跨 setup 必须重放同一 UI 请求序列和后台负载，不得因策略改变任务量或 deadline。UI burst 空闲的 50 个周期没有 UI 请求，不计入掉帧分母。

在仓库根目录运行 `python -m experiments.ui_bench T5-ui-burst-idle` 可以生成该场景的 runner JSON，其余场景使用上表 ID。F3 保留原有的 16,666,667 ns 槽周期；绝对槽号的每组 60 槽中前 10 槽有工作，后 50 槽不生成请求或跳过记录。固定 500 ms 预热和 3 s 采样时，F3 有 10 个预热计划槽、30 个采样计划槽。活动槽错过派发记为 `UPDATE_SKIPPED`，与空闲槽区分；掉帧率仍按实际发出的请求计算，并并列报告计划、请求和跳过数量。

### 2. Setup：分开 User 信息和 Kernel 响应

第一轮固定六级策略梯。每级都运行相同 Test bench；相邻级只增加一类 User 信息或控制。

| ID | Kernel 能力 | User 提供的信息/控制 | 识别的增量 |
| --- | --- | --- | --- |
| `U0-vanilla` | 匹配基线，不启用 WALT/RTG/Frame RTG | 不调用增强接口；同一任务原样交给 kernel | Vanilla 基线 |
| `U1-frame-capability-idle` | 启用 WALT、RTG core、Frame RTG；无 RT 线程限制 | 不建活动组，不发帧提示 | 仅编入 kernel 能力的影响 |
| `U2-ui-thread-group` | 同 U1 | 建 RTG 组并标识 UI/Render 关键线程；不发送 Begin/End 或阶段 margin | UI 线程身份/组成员信息增量 |
| `U3-frame-window` | 同 U1 | 同 U2，并按每帧固定边界发送 Begin/End | frame 窗口信息增量 |
| `U4-frame-stages` | 同 U1 | 同 U3，并按固定帧阶段发送阶段事件和预登记 margin | frame 阶段信息增量 |
| `U5-related-workers` | 同 U1 | 同 U4，并将真正为当帧提供结果的辅助线程加入同一 RTG 组；独立竞争 worker 保持不变 | 相关任务关系信息及其前台/后台代价 |

U0 与 U1 使用匹配内核构建和 Frame RTG 内核构建，比较的是内核能力整体增量；U1→U2→U3→U4→U5 用同一 Frame RTG kernel，逐级隔离 User 提示增量。既有 S0–S4 继续作为 WALT/RTG/LIMIT 的内核机制拆分证据，不因新矩阵而丢弃，也不与这组六级 User 策略梯混为同一编号。首轮使用 RT thread limit-off；LIMIT 保留为后续独立内核因素。

U5 的关系语义固定为“测试定义的相关 worker 与 UI/Render 线程被放入同一 RTG 组”，不声称 kernel 接收了独立的依赖图。现有 Linux RTG ABI 提供按 TID 加入组的操作，具备表达组成员关系的接口；正式实现前仍须核对加入 worker 后其优先级/帧负载反馈的实际语义，并记录每个目标 TID、组号和调度类。

本矩阵是固定实验策略，不做运行时自适应。若某一级因 ABI 或现有 bench 线程生命周期无法实现，先保留该级为 blocked 并报告具体缺口，不偷偷跳过或用不同语义替代。

### 3. Metric：以 frame 请求到提交闭环为准

主指标回答 kernel 是否帮助任务按时完成，沿用现有 `experimental-protocol.md` 口径：

- **提交时延：** 对每个有唯一 ID 的 UI frame，记录计划输入/请求时间和实际提交时间；提交时延为提交时间减计划时间。
- **掉帧率：** 迟交或未提交请求数除以实际发出的请求数；迟交后最终提交仍计 miss。跳过的计划槽单独报告，不纳入请求分母。
- **按时提交率：** 截止内提交的请求数除以应提交请求数，与掉帧率互为补充，报告原始分子/分母。

时延分布（至少中位数、p95；样本量足够时报告 p99）用于解释长尾，但不能替代掉帧率。报告请求数、未提交数和跳过/丢失的输入；若测量点是应用软件提交而非显示器实际呈现，结果必须称为“提交”，不得称为实际显示完成。

## 现有实现对照：首轮可行性审计

| 项目 | 现有基础 | 缺口/边界 |
| --- | --- | --- |
| F1/F2 连续 UI | `e1-light.json`、`e1-heavy.json` 和 Qt waveform 已支持固定 60 Hz、seed、工作量、预热与采样窗 | 可以沿用；需生成六个场景的独立冻结配置和 setup manifest |
| B0/B2/B3 后台 | runner 支持 worker 数及持续负载；已有 B0/B2/B3 语义与数据 | 沿用相同配置摘要和 worker 时间线 |
| F3 UI burst | bench 分支已接通 demo、runner、校验器和 analyzer 的活动槽规则 | 待在 Linux/Qt 来宾用真实提交记录做端到端验收 |
| U2 UI/Render group | Linux RTG ABI 支持 create group 和按 TID add thread；当前 demo 会创建 VIP 组并添加 GUI/Render TID | 需增加可选“只建组/加线程、不 Begin/End、不设阶段 margin”策略；创建组本身的 RTG 调度影响属于该策略响应的一部分 |
| U3 Frame window | ABI 支持调用线程当前 RTG 组上的 Begin/End | 可用固定 Begin(0)/End 表达窗口，不发送阶段 margin；需验证跨 GUI/Render 调用的帧配对和目标组一致 |
| U4 Frame stages | demo 已有 Build、Render、Submit margin 调用 | 需把它冻结成策略 profile，核对 OH 阶段语义及时点；Submit margin 当前发生在软件提交记录之后，不能解释同一帧提交结果 |
| U5 related workers | ABI 可按 TID 入组，帧依赖变体已独立登记辅助线程 | 不将只抢 CPU 的原后台 worker 入组；同一 Frame RTG 内核上仅改变辅助 TID 是否入组，须验证入组的调度类及组负载 |
| 提交与掉帧指标 | analyzer 按活动槽计算计划数，迟交或未提交计入实际请求的 deadline miss，跳过单列 | 来宾验收须证明 `planned = requested + skipped`，同时报告计划到软件提交时延和后台吞吐 |

这个审计表用于限定实现工作：先让 F3 事件计划、校验和分析形成完整闭环，再接入 U2–U5 策略；不重做 VM，也不重跑已经有效的 Phase A 条件。

## 帧依赖扩展：三组配对场景

在独立分支 `experiment/ui-frame-dependency` 扩展，不改原 T1–T6 和 Phase A 结果。正式扩展有三组配对（各一半）：

| 原场景形态 | 无依赖对照 | 帧依赖 |
| --- | --- | --- |
| T3 重 UI、2 路连续竞争 | `T3-helper-detached` | `T3-helper-required` |
| T4 重 UI、4 路连续竞争 | `T4-helper-detached` | `T4-helper-required` |
| T6 UI burst、4 路连续竞争 | `T6-helper-detached` | `T6-helper-required` |

每次实际派发的 UI 请求同时派发一次固定辅助计算，跳过和空闲的槽都不派发。配对两边的 GUI 工作、辅助任务、独立后台 worker 和计划槽相同；同一槽位得到相同的辅助计算结果。无依赖侧不会等待或读取结果，依赖侧必须在 GUI 发布该修订前消费它。实际派发与跳过数允许受到调度影响，不能视作相同，必须各自报告。原 T1/T2/T5 是纯 UI 对照，不计入 50/50；也不拿完全没有辅助负载的原 T3/T4/T6 冒充配对对照。

先在匹配 vanilla 内核验收六场景及依赖证据；再在同一个 Frame RTG 内核、同一套阶段提示下对比 U4/U5。U5 只把帧辅助 TID 纳入组，**独立竞争 worker 始终不入组**。主要指标和后台吞吐护栏不变；辅助任务结束与消费的时间戳只用于验收依赖，不替代提交指标。

实现约定：每个辅助任务使用固定 262,144 轮变换，由 `seed` 和绝对槽号确定输入。依赖侧用结果写入本帧最后一个波形点，绘制点数不变；无依赖侧保留原波形点。`frame_helper.csv` 记录修订、槽位、任务执行时间、消费时刻和结果；结束时逐帧校验，并对配对中相同槽位核对辅助计算结果。使用 `python -m experiments.ui_bench <场景 ID>` 生成配置；VM 单轮验收入口为 `python -m tools.run_ui_dependency_smoke --output <新目录> --demo-bin <来宾构建产物> --source-bundle <候选源码归档> --source-revision <提交>`，要求从黄金快照启动经验证的 `S0-matched`。单轮验收不用于输出调度收益结论。

### 单轮来宾验收

黄金快照 `phase-a-v2-runner-golden-20261212-4c85e46` → `S0-matched`，boot ID `f38d175f-3908-42d9-8cc3-b0033366f690`，候选源码 `2e2911cf24f293e28bb78ea75acb11406d405a6a`，Linux/Qt `RelWithDebInfo` 构建通过。两组原场景回归和六个配对场景均通过 K1 绘制/软件提交关联校验；所有依赖侧都在发布前消费同修订的辅助结果，无依赖侧没有消费记录。配对共同派发槽（含预热）中，T3 的 210 槽、T4 的 206 槽、T6 的 39 槽辅助结果均一致。

| 场景 | 每侧采样计划 / 派发 / 跳过 | 错过截止（无依赖 → 依赖） |
| --- | ---: | ---: |
| T3 配对 | 180 / 180 / 0 | 1 → 1 |
| T4 配对 | 180 / 180 / 0 | 171 → 173 |
| T6 配对 | 30 / 30 / 0 | 29 → 24 |
| 原 T2 / 原 T5 | T2：180 / 180 / 0；T5：30 / 30 / 0 | T2：139；T5：23 |

原始摘要及每轮日志保存在本地 `results/ui-frame-dependency-smoke-2e2911cf24f2/`。采样槽全部派发不代表全部按时提交；预热仍可能跳过槽。单轮数据中 T4/T6 多数请求错过截止，原 T2/T5 也出现较高的 miss；这只证明采用相同口径可以观测，并不能证明帧依赖改善或恶化调度，也不能归因于 RTG。这轮没有开启 RTG；下一关是实现并核对 U4/U5 的相同阶段提示和唯一成员差异，再做重复比较。先不根据验收数据更改已冻结的负载或指标。

## 正式矩阵的原执行计划（已完成）

以下保留当时的验收顺序和条件。实际执行与结果见[分级 RTG 正式矩阵](ui-frame-rtg-results.md)，后续 LP3 单因素复验见 [U2-LP3 报告](u2-llvmpipe-membership.md)。

### 阶段 1：实现并验收已确认的 Test bench 与 Metric 契约

1. 将六个已确认场景写成机器可读配置，沿用现有 F1/F2、B0/B2/B3 参数，并新增 F3 UI burst。
2. 核对 UI burst 每秒 10 个 frame、随后空闲 50 个周期的计划时间、任务 ID 和截止行为；保持单帧工作量与 F2 一致。
3. 固定 frame ID、计划时间、软件提交时间、deadline、掉帧分母、排空窗口、预热、重复数和跨轮统计规则。
4. 验收同场景跨 setup 的请求计划、输入 seed、后台 worker 时间线与任务量一致。

**阶段门：** 同一场景可重复生成同样的 UI 请求序列和工作量；vanilla 下请求、提交和掉帧可完整闭环。

### 阶段 2：实现并验收六级 User + Kernel Setup

1. 按 U0–U5 核对 kernel ABI 和 demo 当前能力，重点验证 U2 的“仅建组不发帧提示”和 U5 的相关 worker 入组语义。
2. 实现固定策略配置及每轮 manifest，记录内核身份、活动组、成员 TID、阶段调用、margin 和 Begin/End 配对。
3. 保证 U1→U5 在同一 Frame RTG kernel 上比较，关闭 RT_THREAD_LIMIT，避免额外配置因素混入。
4. 固定每级启动方式、运行时状态检查和失败条件；接口语义不符时先报告，不以相似名称代替。

**阶段门：** 每个 setup 都能明确回答“User 给了什么、kernel 开了什么、唯一差异是什么”。

### 阶段 3：实现或修正测试程序

只补齐阶段 1 和阶段 2 识别出的缺口：可重放场景、固定提示序列、事件/任务 ID、提交/掉帧记录和 setup manifest。测试程序不加入依据即时剩余预算动态选策略的逻辑。

**阶段门：** 所有 setup 可在同一场景契约下运行，记录可以验证负载一致、提示调用正确、提交闭环完整。

### 阶段 4：运行固定矩阵并分析

先运行 vanilla 和最小优化 setup 的筛选轮；确认数据完整后再按预定重复数运行正式矩阵。按场景报告提交时延和掉帧率，并分别比较 User 信息增量与 Kernel 能力增量。结果只支持对应场景、setup 和观测指标的结论。

执行分支 `experiment/ui-frame-rtg-setups`。U0 在 `S0-matched`；U1–U5 在不带 LIMIT 的 `S3-frame-rtg`。每场景／setup 9 轮，RTG 矩阵相邻重复正反顺序交替；三组配对均跑 U0–U4，U5 只跑实际依赖侧。另起筛选轮核对 GUI、Render、辅助线程实际分组、调度类及时序，筛选数据不并入正式矩阵。共 297 轮正式数据，见[结论和完整表格](ui-frame-rtg-results.md)。

U2 只建组；U3 从发出请求后开启逐修订窗口；U4/U5 使用完全相同的 `Begin(0)`、Build `-3`、渲染前 `-5`、渲染后且软件提交前 `-13`，同修订软件提交时结束。若尚未结束便派发下一请求，先关闭旧窗口；排空时关闭仍活动的窗口。Qt 回调是合成 bench 的映射，不等同于 OH 服务事件。原 `--rtg` 路径保留给历史复现，新矩阵使用 `--rtg-profile`。复跑入口为 `python -m tools.run_ui_rtg_matrix`；`screen` 用于验收，`vanilla` 和 `full` 生成正式矩阵。

## 对既有工作的定位

VM 配置、黄金快照、内核移植、RTG ioctl smoke、trace 和 Phase A 性能测量都保留为重要实验基础。Phase A 结果回答了既有 bench 下内核 setup 的总体差异；新阶段在此基础上实现 F3 UI burst，并增加 User 信息策略维度。S0–S4 继续用于辨认内核能力差异，但须与 U0–U5 策略梯分别记录。只对新场景或缺失的策略对照补测；不因研究框架更新而重跑已经有效的历史条件。
