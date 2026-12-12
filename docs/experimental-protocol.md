# FrameTune 实验方案

> **Phase A v2 执行规范。** 本文与 `configs/e1-heavy.json`、
> `configs/boot-setup-manifest.json`、`experiments/protocol.py` 和 `tools/run_phase_a_setup.py` 一起定义唯一口径。
> 本规范固定的是首轮机制拆分；Phase B/C 段落属于后续候选，未获准入前不得并入 Phase A。

## 固定的首轮实验

- **前台 bench：** `F2-steady-heavy`，Qt Quick 4096 点波形、64 次变换、60 Hz，
  500 ms warmup，3000 ms 采样；配置 SHA-256 写入每轮 manifest。
- **后台场景：** `B0-none`（无后台）、`B3-continuous-4`（4 个持续 worker）、
  `B4-burst-sync-2`（2 个 worker，同步 20 ms 工作 / 80 ms 空闲）。
- **重复：** 每个 setup×policy×scene 9 轮；每轮重新启动测试进程，按固定方案交替条件；
  失败轮单独保留，不补写已有目录。
- **setup 梯：** `S0-matched` 匹配基线，`S1` WALT，`S2` WALT+RTG core，
  `S3` Frame RTG limit-off，`S4` Frame RTG limit-on。
- **平台参考：** `S0-vanilla` 是发行版 stock kernel，仅描述平台参考，不参与 setup 梯因果比较。
  `S0-matched` 与 S1–S4 使用同一源码 revision、同一 localmodconfig 基础配置和构建流程，
  唯一机制差异为 WALT/RTG 系列选项关闭。
- **policy：** S0–S2 只跑 default；S3/S4 各跑 default 与 controlled。
  `controlled` 是相同内核上的增量策略比较，不是另一档 kernel。
- **有效性前提：** 从指定 VM baseline 启动，setup 启动校验通过，采集环境检查通过；
  任一项失败则结果状态为 failed，不参与性能统计。

| setup | WALT | RTG core | Frame RTG | RT thread limit | policy |
| --- | --- | --- | --- | --- | --- |
| `S0-matched` | off | off | off | off | default |
| `S1-walt` | on | off | off | off | default |
| `S2-rtg-core` | on | on | off | off | default |
| `S3-frame-rtg` | on | on | on | off | default / controlled |
| `S4-frame-rtg-limit` | on | on | on | on | default / controlled |

`SCHED_RTG_DEBUG` 在性能 setup 中统一关闭。旧批次 `phase-a-20261212-clean` 的 S0 是发行版
stock kernel，而不是与 S1–S4 共用基础配置构建的匹配基线；该批次仅作平台参考和探索性历史记录，
不得用于 S0→S1 的 WALT 因果比较，也不得与 v2 新批次拼接。S0-matched 必须重建并通过启动验收，
manifest 记录真实配置摘要后才能运行。

## 指标和判定

| 类别 | 指标 | 口径 |
| --- | --- | --- |
| 主指标 | `frame_deadline_miss_rate` | `(requested - on_time) / requested`；未提交请求算 miss |
| 主指标 | `frame_on_time_ratio` | `on_time / requested`，与 miss rate 互补 |
| 尾部 | `frame_lateness_p95/p99_ns` | 已提交帧超过计划截止的时间；按时帧记 0 |
| 严重程度 | `frame_late_2plus_rate`、`frame_max_consecutive_miss` | 晚至少两周期的比例、连续 miss 最长串 |
| 完整性 | `frame_unsubmitted_rate`、事件丢失、RTG 错误 | 不合格轮只记失败，不进性能汇总 |
| 成本 | `background_tasks_per_s` | 同场景后台吞吐；需与帧收益同时报告 |
| 辅助 | `request_to_submit_p95/p99`、`stage_p95/p99`、提交间隔 | 软件帧路径延迟，不代替主指标 |

每轮先计算指标，再跨轮报告中位数、IQR 和区间；帧级样本不得跨轮拼接计算 headline p99。
setup 梯使用独立重复的置换检验；同 setup 的 default/controlled 使用同序号配对检验；
预先定义指标族内做 Holm 校正。统计信号与工程收益分开报告。
`FRAME_SUBMIT` 是软件提交截止，不是实际显示 presentation feedback。

## 重复执行入口

每档内核启动后，在 VM 内从唯一源码包目录运行：

```sh
.venv/bin/python tools/run_phase_a_setup.py \
  --setup-id S0-matched \
  --vm-baseline-id <已验收快照ID> \
  --vm-uuid <Parallels-VM-UUID> \
  --source-bundle /home/frametune/frametune-experiment-<revision>.tar.gz \
  --output /home/frametune/results/<同批次ID>/S0-matched
```

按 setup ID 逐一执行；每档目录名固定为 `S0-matched`、`S1-walt`、`S2-rtg-core`、`S3-frame-rtg`、`S4-frame-rtg-limit`，父目录用唯一批次 ID。入口先校验启动内核和环境，再运行固定三场景、每格 9 轮的矩阵，写出启动证据、
环境探针、原始矩阵及摘要 manifest。S2 未重建、输入不齐、输出目录已存在时会停止。
单 setup 完成后，使用 `tools/analyze_phase_a.py` 汇总五个 setup 的结果；报告须明确
指出缺失或失效 setup，不得静默跳过。

---


## 1. 先把三个概念分开

本项目后续统一使用下面的定义：

- **setup**：内核编译配置、是否启用运行时 Frame RTG 策略，以及采集配置。setup 回答“系统用了什么机制”。
- **scene**：前台 UI 工作负载和后台竞争负载的组合。scene 回答“系统在什么压力下运行”。
- **metric**：帧结果、延迟、后台成本和调度归因指标。metric 回答“好不好、好在哪里、代价是什么”。

不能再把 `WALT`、`RTG`、`LIMIT` 和 `continuous-4` 放在同一层比较：前三者是机制或内核选项，后者是场景。

## 2. 当前实验到底测了什么

当前 `frame-matrix` 的三张表不是五档 setup，而是以下三种条件：

| 当前条件 | 实际含义 | 能回答的问题 |
| --- | --- | --- |
| `vanilla` | stock openEuler，WALT/RTG 均未编译 | 普通内核基线是多少 |
| `modified kernel` | WALT、RTG、Frame RTG、`RT_THREAD_LIMIT` 全部编译，但应用没有活动 RTG 组 | 整套修改内核在无活动组时是否产生全局影响 |
| `RTG policy` | 与上一行相同的内核，GUI/Render 建立活动 Frame RTG 组并执行 Begin/Margin/End | 在该修改内核上启用 Frame RTG 后是否有额外收益 |

因此当前结果**不能**单独归因于 WALT、RTG core、Frame RTG 或 `RT_THREAD_LIMIT`。当前内核的 `modified kernel` 与 `RTG policy` 还使用了 `CONFIG_SCHED_RTG_RT_THREAD_LIMIT=y`，没有 LIMIT 关闭的对照。

当前已有的结果可以作为工程基线，但不能作为机制拆分后的最终结论。

## 3. Setup 定义

### 3.1 内核能力层

Kconfig 依赖关系是：

```text
SCHED_WALT
  └── SCHED_RTG
        └── SCHED_RTG_FRAME
              └── SCHED_RTG_RT_THREAD_LIMIT
```

因此建议建立五个可复现的内核档位。`SCHED_RTG_DEBUG` 是调试/观测选项，不作为性能机制档位；所有正式性能档位必须保持相同取值。

| setup | WALT | RTG core | Frame RTG | RT thread limit | 目的 |
| --- | ---: | ---: | ---: | ---: | --- |
| `S0-vanilla` | off | off | off | off | Vanilla Euler 基线 |
| `S1-walt` | on | off | off | off | 只测 WALT 的影响 |
| `S2-rtg-core` | on | on | off | off | 测 RTG core 编译/调度路径的影响，不启用帧策略 |
| `S3-frame-rtg` | on | on | on | off | 测 Frame RTG，不含线程数限制 |
| `S4-frame-rtg-limit` | on | on | on | on | 测完整 Frame RTG，包含 `RT_THREAD_LIMIT` |

其中：

- `S0` 就是用户说的 Vanilla Euler。
- `S1` 是 WALT-only，不是 RTG。
- `S2` 是 RTG core，但不包含 Frame RTG。
- `S3` 和 `S4` 才是可以运行 Frame RTG policy 的档位。
- `LIMIT` 不是独立的第五种调度策略，而是 Frame RTG 上的一个编译期开关；它必须通过 `S3` 与 `S4` 成对比较。

`SCHED_RTG_DEBUG` 建议分两种构建：

1. 主性能实验统一关闭调试节点，避免调试代码影响结果。
2. 调度归因小样本统一打开调试和 trace，单独标记为 attribution run，不能与主性能结果混用。

### 3.2 运行时策略层

对于 `S3`、`S4`，还要区分运行时是否真的建立活动组：

| policy | 含义 | 用途 |
| --- | --- | --- |
| `P0-inactive` | RTG 内核存在，但应用不建活动 RTG 组 | 测内核全局影响 |
| `P1-frame-controlled` | GUI/Render 加入 Frame RTG，执行 Begin/Margin/End | 测策略带来的增量收益 |

最终可运行的条件不是简单的“七种算法”，而是：

| 条件 | 组合 | 作用 |
| --- | --- | --- |
| `C0` | `S0 + P0` | Vanilla 基线 |
| `C1` | `S1 + P0` | `C0 → C1` 得到 WALT 增量 |
| `C2` | `S2 + P0` | `C1 → C2` 得到 RTG core 增量 |
| `C3` | `S3 + P0` | `C2 → C3` 得到 Frame RTG 内核增量 |
| `C4` | `S3 + P1` | `C3 → C4` 得到不含 LIMIT 的 Frame RTG policy 增量 |
| `C5` | `S4 + P0` | `C3 → C5` 得到 LIMIT 的无活动组影响 |
| `C6` | `S4 + P1` | `C4 → C6` 得到 LIMIT 对活动 Frame RTG 的影响 |

当前正式结果大致覆盖 `C0`、`C5`、`C6`，缺少 `C1` 到 `C4`，所以应先补齐这四个条件。

## 4. Scene 定义

### 4.1 前台 UI 维度

前台和后台要分别描述时间形态与计算密度。前台先固定 60 Hz，避免把刷新率变化和调度机制混在一起。

| 前台 ID | 定义 | 用途 |
| --- | --- | --- |
| `F0-idle` | 不提交帧，只保留进程和窗口 | 测空闲开销、验证无 UI 时的全局回归 |
| `F1-steady-light` | 连续 60 Hz，轻量 waveform，当前 `e1-light` | 测有余量时是否引入额外开销 |
| `F2-steady-heavy` | 连续 60 Hz，重 waveform，当前 `e1-heavy` | 主机制场景，制造稳定的帧截止压力 |
| `F3-burst-ui` | 每秒只激活一段 60 Hz 帧序列，其余时间不提交帧 | 模拟点击、滚动、列表刷新等前台突发 |

`F3-burst-ui` 第一版固定为每秒 10 个连续帧、随后 50 个帧周期空闲；每个活动帧沿用 `F2` 的重计算量。这样 burst 的总周期仍是 1 秒，结果容易复现。

当前 demo 只有连续 waveform，因此现有 `burst-sync` 和 `burst-stagger` 是**后台 burst**，不是 UI burst。实现 `F3` 前不能把它们称为“bursted UI”。

### 4.2 后台竞争维度

后台工作量、worker 数量和时间形态必须同时冻结：

| 后台 ID | 定义 | 密度/用途 |
| --- | --- | --- |
| `B0-none` | 无后台 worker | 无竞争基线 |
| `B1-continuous-1` | 1 个持续 CPU worker | 低密度持续竞争 |
| `B2-continuous-2` | 2 个持续 CPU worker | 中密度持续竞争 |
| `B3-continuous-4` | 4 个持续 CPU worker | 4 vCPU 上的饱和竞争 |
| `B4-burst-sync-2` | 2 个 worker，20 ms work / 80 ms idle，同相 | 突发峰值重叠 |
| `B5-burst-stagger-2` | 同上，worker 相差 40 ms 起始相位 | 突发峰值错开 |

这六个后台场景已经覆盖：无后台、低/中/饱和持续密度、同步 burst、错峰 burst。第一轮不要同时改变 worker 数、单次 work 时间和 burst 周期，否则无法判断收益来自哪里。

### 4.3 推荐场景矩阵

不建议一开始做完整的 `4 × 6 × 7` 全因子矩阵。先用分阶段矩阵：

#### 后续候选：机制拆分扩展矩阵

固定 `F2-steady-heavy`，运行全部七个条件：

```text
F2 × {B0, B3, B4}
```

这三个后台场景分别代表无竞争、持续饱和、同步突发，足以先回答 WALT/RTG/LIMIT 的机制增量。每格先做 9 轮工程筛选。

#### 后续候选：场景覆盖矩阵

只保留 `C0`、通过 Phase A 的最佳 RTG 条件和对应的 LIMIT 对照，运行：

```text
F1 × {B0, B2, B4}
F2 × {B0, B1, B2, B3, B4, B5}
F3 × {B0, B2, B4, B5}
F0 × {B0, B3}
```

这一步覆盖轻/重前台、持续/突发前台、持续/突发后台和空闲态。候选 setup 每格做 15 轮正式验收。

#### 后续候选：调度归因矩阵

只在下面四个高价值场景打开 scheduler trace：

```text
F2+B0、F2+B3、F2+B4、F3+B4
```

trace 会带来采集开销，不能把 Phase C 的延迟数值与无 trace 的 Phase A/B 直接拼接。它只用于解释 runnable wait、运行时间、迁移和抢占。

## 5. 指标定义

### 5.1 数据完整性：先判能不能用

以下项目任一失败，该轮只能作为故障证据，不能进入性能汇总：

- 应用事件、后台事件和 scheduler trace 的丢失数为 0，或有明确的允许范围。
- 每个 `UPDATE_REQUEST` 至多且恰好匹配一个 `FRAME_SUBMIT`；RTG 控制模式下 `BEGIN_FRAME == END_FRAME`。
- warmup 与正式采样窗口完整，所有 worker 覆盖同一窗口。
- 进程退出码、RTG 错误、采集器状态和 schema 校验均正常。

完整性不是“结果好坏”，而是结果是否有资格参与比较。

### 5.2 一级主指标：帧截止结果

统一令：

```text
deadline_ns = planned_ns + update_period_ns
lateness_ns = max(0, submit_ns - deadline_ns)
```

每轮先计算，再跨轮汇总；不能把所有帧样本混在一起再算一个 p99。

| 指标 | 定义 | 解释 |
| --- | --- | --- |
| `frame_deadline_miss_rate` | `(late + unsubmitted) / requested` | 最主要的失败率，未提交也算失败 |
| `frame_on_time_ratio` | `on_time / requested` | `1 - miss_rate`，适合直观展示 |
| `frame_unsubmitted_rate` | `unsubmitted / requested` | 区分“晚到”与“根本没提交” |
| `frame_lateness_p95` | 所有已提交帧的 `lateness_ns` 第 95 百分位 | 常态尾部；包含按时帧的 0 |
| `frame_lateness_p99` | 所有已提交帧的 `lateness_ns` 第 99 百分位 | 严重尾部；不能代替 miss rate |
| `late_2plus_rate` | 晚至少 2 个周期的帧 / requested | 反映连续错过显示机会的严重程度 |
| `frame_max_consecutive_miss` | 连续失败帧的最大长度 | 反映卡顿是否成串出现 |

当前分析器中的 `frame_lateness_p95/p99` 不包含未提交请求，因此必须与 `frame_unsubmitted_rate` 一起报告。`frame_deadline_miss_count` 已把未提交请求算入失败数，后续建议统一新增显式的 `frame_deadline_miss_rate` 和 `frame_unsubmitted_rate`，避免读表时误解。

主结论优先看：

1. `frame_deadline_miss_rate`；
2. `frame_lateness_p99`；
3. `frame_max_consecutive_miss`。

`frame_on_time_ratio` 是 miss rate 的展示形式，不应当再被当成一个独立显著性检验。

### 5.3 二级指标：帧路径延迟和工作成本

| 指标 | 用途 |
| --- | --- |
| `request_to_submit_p95/p99` | 从请求到软件提交的端到端尾延迟 |
| `stage_p95/p99` | GUI/Render 阶段自身的计算尾延迟，判断机制是否增加执行成本 |
| `submit_interval_p95/p99` | 提交节奏是否抖动；不能直接等同于显示掉帧 |
| `update_late_count` | 应用更新阶段超过预设预算的次数 |
| `update_skipped_count` | 应用主动跳过或未完成的更新次数 |

`FRAME_SUBMIT` 是软件提交点，不是 presentation feedback。因此当前结果只能命名为“软件帧截止 miss”，不能称为真实显示掉帧率。接入 presentation timestamp 后，再增加真正的 displayed/missed frame 指标。

### 5.4 代价和归因指标

| 指标 | 用途 |
| --- | --- |
| `background_tasks_per_s` | 后台吞吐成本；对同场景 `C0` 归一化 |
| 每 worker 吞吐和公平性 | 防止总吞吐掩盖某个 worker 被饿死 |
| runnable wait p95/p99 | 解释帧尾延迟是否来自排队等待 |
| runtime、preemption、migration | 解释 RTG/WALT 改变了什么调度行为 |
| RTG 控制调用次数、错误数、调用延迟 | 验证 policy 本身是否稳定、有无高开销 |
| CPU 利用率/频率/功耗/温度 | 仅在真实设备上使用；当前 VM 不作结论 |

后台吞吐必须作为 guardrail，而不是只报告帧收益。若帧 miss 降低但后台吞吐被显著压低，应标记为“帧收益伴随公平性成本”，不能直接称为整体优化。

## 6. p95、p99 和跨轮汇总口径

本项目统一采用三层统计口径：

1. **单轮**：在正式采样窗口内计算该轮的 frame miss rate、p95、p99、最大连续 miss 和后台吞吐。
2. **同一 setup × scene 的跨轮**：报告中位数、IQR 和每轮原始值。p95/p99 指标的主汇总值是“每轮 p95/p99 的中位数”，不是所有帧拼起来的 p99。
3. **setup 比较**：用相同 seed、相同 scene、相同 duration 的配对差值，报告中位差和 95% bootstrap CI。

只有当正式窗口至少包含 100 个已提交帧时才把 p99 作为稳定尾部指标；样本不足时仍报告 p99，但标记为低置信度，并优先看 miss rate 和 max consecutive miss。

## 7. 什么叫“显著优化”

### 7.1 统计显著性

每个 setup 与其对照使用配对检验，默认：

- 9 轮用于 Phase A 工程筛选；
- 15 轮用于 Phase B 正式验收；
- 使用配对置换检验或 Wilcoxon signed-rank，并报告 95% CI；
- 同一批次的多场景、多 setup 比较使用 Holm 校正；
- 不能只因为单个 p99 数字下降就宣布成功。

### 7.2 实际显著性

一个 setup 只有同时满足以下条件，才称为“帧质量有实际收益”：

1. 主指标 `frame_deadline_miss_rate` 相对目标对照至少下降 10%，且绝对下降至少 2 个百分点；如果基线为 0，则改看 `frame_lateness_p99` 和 `frame_max_consecutive_miss`。
2. 主指标的 95% CI 不跨 0，且经过多重比较校正后 `p < 0.05`。
3. `frame_lateness_p99` 和 `frame_max_consecutive_miss` 不出现方向相反的明显恶化；若只改善一个指标，结论只能写成局部收益。
4. `stage_p95`、`request_to_submit_p99` 相对基线的退化不超过 `max(10%, 0.25 ms)`。
5. 后台总吞吐相对同场景对照下降不超过 10%；超过时必须显式报告公平性成本。

若统计显著但没有达到实际阈值，结论写“有统计信号但工程收益不足”；若达到实际阈值但 CI 跨 0，结论写“方向性收益，证据不足”。

## 8. 执行顺序

### 第一步：重建 setup

1. 固定同一个 openEuler 基线、编译器、Qt、VM vCPU、CPU affinity 和 Xvfb 参数。
2. 从同一内核树生成 `S0` 到 `S4` 五个配置，并保存每个 setup 的 `.config`、内核 commit、patch digest 和启动参数。
3. 对每个内核先做接口 smoke：WALT 状态、`sched_rtg_ctrl` 是否存在、RTG 建组/加线程/Begin/Margin/End/销毁是否成功。
4. 确认主性能采集关闭 scheduler trace；归因实验另开 trace 构建或采集模式。

### 第二步：补齐机制拆分

先运行 Phase A，补齐 `C1`、`C2`、`C3`、`C4`，并复跑现有 `C0`、`C5`、`C6` 作为同协议对照。每格 9 轮，随机化 scene 顺序和条件顺序，任何不完整轮次独立复跑。

Phase A 的输出必须能回答：

- WALT 是否已经改变无 RTG 场景的帧截止结果？
- RTG core 在不启用 Frame RTG 时是否有独立影响？
- Frame RTG 的收益是否来自活动 policy，而不是仅来自编译进内核？
- `RT_THREAD_LIMIT` 对无活动组和活动组分别有什么影响？

### 第三步：扩展 test bench

机制拆分没有明显回归后，按 Phase B 加入 `F1-steady-light` 和 `F3-burst-ui`。此时才回答“在什么前台/后台密度和时间形态上收益成立”。

### 第四步：调度归因

对 Phase A/B 中收益最大、退化最大和无差异的场景各选一个，运行 Phase C trace。归因结论只能用于解释性能结果，不能把 trace run 的数值直接替代主性能 run。

### 第五步：形成结论

最终报告按下面的三维表组织，而不是只给一张 setup 排名表：

```text
setup × scene → primary frame metrics + cost guardrails + confidence
```

结论模板：

> 在 `[setup]`、`[scene]` 上，`[metric]` 相对 `[control]` 的中位数变化为 `[delta]`，95% CI 为 `[CI]`，校正后 p 值为 `[p]`；后台吞吐变化为 `[delta]`。因此结论为 `[收益/无差异/回归/证据不足]`。

## 9. 这份方案对当前仓库的直接影响

后续重构优先级如下：

1. 把 setup ID、kernel config digest、policy ID 写入每轮 `config.json` 和汇总结果。
2. 把 `F0` 到 `F3`、`B0` 到 `B5` 作为显式 scene ID，不再只用 worker 数和 mode 隐含表达场景。
3. 在分析器中增加 `frame_deadline_miss_rate`、`frame_unsubmitted_rate`、`late_2plus_rate`，并保留现有原始计数。
4. 汇总器按“每轮先算分位数、跨轮取中位数/IQR”输出，禁止跨轮拼接帧样本计算 headline p99。
5. 增加配对差值、bootstrap CI、置换/Wilcoxon 检验和 Holm 校正；把“统计显著”和“工程显著”分开。
6. 把 scheduler trace 的结果放到 attribution 报告，不与主性能表混合。

这套方案完成后，才能从“当前整套 RTG 有局部正向信号”推进到“明确哪一个 setup、哪一个 scene、哪一个 metric 上有可重复且可接受代价的优化”。

## 执行命令

每个 setup 在启动对应 kernel 后，均使用 `tools/run_phase_a_setup.py`。每批次先创建唯一
目录，再依次运行下列 setup；S2 必须先重建为 debug-off 并更新 manifest 中的准确摘要：

```sh
BATCH=/home/frametune/results/phase-a-20261212-a
COMMON="--vm-baseline-id <黄金快照ID> --vm-uuid <Parallels-VM-UUID> --source-bundle /home/frametune/frametune-experiment-<revision>.tar.gz"

.venv/bin/python tools/run_phase_a_setup.py --setup-id S0-matched         $COMMON --output "$BATCH/S0-matched"
.venv/bin/python tools/run_phase_a_setup.py --setup-id S1-walt             $COMMON --output "$BATCH/S1-walt"
.venv/bin/python tools/run_phase_a_setup.py --setup-id S2-rtg-core         $COMMON --output "$BATCH/S2-rtg-core"
.venv/bin/python tools/run_phase_a_setup.py --setup-id S3-frame-rtg        $COMMON --output "$BATCH/S3-frame-rtg"
.venv/bin/python tools/run_phase_a_setup.py --setup-id S4-frame-rtg-limit  $COMMON --output "$BATCH/S4-frame-rtg-limit"

.venv/bin/python tools/analyze_phase_a.py --results-root "$BATCH" --output "$BATCH/summary.md"
```

每次切换 setup 都必须从相同黄金快照恢复并重新启动目标 kernel；不能在同一个累积运行态
上连续切换。汇总器会拒绝 VM baseline、源码包、bench 配置、重复次数或启动证据不一致的批次。
