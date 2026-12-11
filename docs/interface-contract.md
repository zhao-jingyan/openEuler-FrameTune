# S0：共享数据与模块接口 v1

状态：现有测量/联调契约，版本 `1.0.0`。实现入口是 [JSON Schema](../schemas/contract-v1.schema.json) 与 [校验器](../tools/validate_run.py)。它是机制迁移的可复用基建，不等同于最终的服务 IPC 或调度控制 API。迁移工作见[执行 DAG](execution-dag.md)。

## 编码与兼容

- JSON、JSONL、CSV 均使用 UTF-8；CSV 第一行必须为 schema 中 `x-csv-files` 指定的表头，列顺序固定，空单元格表示 null，不表示零。CSV 整数使用十进制，不使用科学记数法。
- 每份 JSON、每条事件和控制消息携带 `schema_version`、`run_id`。同一目录的版本和 run_id 必须一致。run_id 是 runner 为一次完整运行分配的唯一标识，不在重复实验间复用。
- v1 采用严格字段检查，拒绝未知字段、重复 JSON 键和非有限数。新增字段或改变语义须同时更新 schema、契约、样例及消费者；升级版本后再联调。消费者遇到不支持版本应失败，不能静默猜测。
- JSON 中的纳秒和 starttime 必须作为 64 位整数读写；JavaScript 消费者须使用能保留大整数的解析方式，不能先转为浮点数再恢复。原始时间戳不截断至毫秒。
- schema 校验单条记录的形状；校验器检查运行目录内的关联与资格约束。它们均不证明时钟对齐、修订关联或性能收益真实成立。

## 时间、线程与编号

应用、runner、后台程序和控制器在目标机使用 `CLOCK_MONOTONIC`，所有 `*_ns` 为该时钟数轴上的整数纳秒；时长、预算也用纳秒。调度 CSV 的 timestamp_ns 保留 trace clock 数轴，**不在导出时静默换算**。

`metadata.clock` 记录实际 trace clock 及验证结果。验证后的换算约定为 `app_ns = trace_ns + offset_ns`，同时给出不确定度、有效 trace 时间区间和证据路径。名字相似或同为单调时钟不足以自动标为 verified；K2 负责跨 CPU 顺序和对齐的实测验证。时钟未验证时可输出应用阶段指标，禁止跨时钟精确调度归因。考虑偏移不确定度后，验证区间必须覆盖采样窗口；原始和归一化轨迹可保留边界外记录，归因不使用这些记录。

线程身份由 `metadata.environment.boot_id`、`pid`、`tid`、`starttime_ticks` 联合确定；starttime_ticks 是目标线程 `/proc/<pid>/task/<tid>/stat` 的启动时刻字段，保留原始 tick，并记录目标系统的 `clk_tck`。运行内使用唯一 `thread_key` 引用该身份。TID 被复用时分配新的 key，不能仅凭线程名或数值 TID 认领旧线程。

`roles` 是观察得到的 gui/render 角色。同一线程承担两种角色时写一个身份和两个角色；每轮重新确认实际身份，不把上一轮数值 TID 当成冻结目标。`registered_ns` 和 `exited_ns` 是观察到的应用线程生命周期边界；无法观测退出时 exited_ns=null。对实际目标的控制还须在操作前重新核验身份，离线 schema 不能消除运行时竞态。

编号在 run 内独立递增，均从 1 开始：

| 字段 | 语义 |
| --- | --- |
| seq | 一个输出文件中的记录序号；由该文件唯一写入者分配，多线程先缓冲再合并。文件序号不代表跨线程因果顺序。 |
| update_id | 绝对更新计划的槽位号，包括未实际请求的槽位。 |
| revision | 实际请求的场景修订号；每次 UPDATE_REQUEST 分配一个，不与 update_id 混用。 |
| frame_id | 实际观察到的帧编号，贯穿帧阶段与提交；不是显示器实际呈现编号。 |
| stage_id | 一次受控 CPU 工作阶段的编号，BEGIN/END 使用同一值；同一 revision 可有多个阶段。 |

计划起点为 `measurement.start_at_ns`，第 i 个槽位为 `start_at_ns + (i-1)*update_period_ns`。预热与采样共享这一绝对计划，不能在迟到后重置起点。槽位落在 `[start_at_ns, start_at_ns + warmup_ns + duration_ns)`；每个槽位必须输出 UPDATE_REQUEST 或 UPDATE_SKIPPED。事件循环迟到后如何补做/跳过必须固定，不能为各策略改变。采样窗口为 `[start_at_ns + warmup_ns, start_at_ns + warmup_ns + duration_ns)`。

## 每轮目录与文件所有权

```text
runs/<run_id>/
  config.json             runner：启动配置，开始前写入；握手后只填共同 start_at_ns 并冻结
  metadata.json           runner：汇总环境与模块证据、线程身份
  status.json             runner：运行状态、退出码、丢失数与失败原因
  app_events.csv          demo：异步导出的应用记录
  sched_trace.*           collector：保留原始轨迹；路径和格式写 metadata
  sched_events.csv        collector：规范化调度记录，保留原始 trace 时间
  control_events.csv      controller：调用、回读及恢复记录
  background.csv          background：各 worker 不重叠区间的任务完成数
  lifecycle.jsonl         runner：聚合各子进程的就绪/结束/失败消息
  logs/<module>.log       runner：各模块 stderr；分析器也不覆盖原始事件
  summary.json            runner 初始化、analyze 原子更新：指标与可用性
```

写入采用临时文件加原子替换，CSV 由指定模块单写；runner 等模块退出并完成导出后再运行目录校验。模块禁用时，完整运行仍应保留对应 CSV 表头，元数据写明未启用。失败/中断运行至少保存 config 和 status；已经产生的记录照常保留，不能伪造缺失输出。完整运行必须具备四份 JSON 与四份 CSV，调度开启时还必须有原始轨迹。

`config` 是意图，`metadata` 是实际环境与验证证据，`status` 是执行结果，`summary` 是分析结果；四者不能互相替代。所有策略共用同一工作量、目标角色、CPU 范围和采集配置。`frozen` 三项分别表示工作量、目标集合、正式协议已完成冻结，候选参数和探索运行不得标成已冻结。初版策略只有 default/fixed；BEGIN/END 控制协议在 B 后扩展，S0 不预先实现动态服务。

## 应用事件

完整列定义见 schema 的 `app_event`；各行均保留所有列，无关字段为 null。

| event | 必填关联字段 | 时间与用途 |
| --- | --- | --- |
| THREAD_START / THREAD_END | thread_key | 身份登记与观察到的退出；与 metadata 边界相符。 |
| UPDATE_REQUEST | thread_key、update_id、revision、planned_ns | timestamp_ns 是实际请求时刻；和 planned_ns 的差是迟到。 |
| UPDATE_SKIPPED | thread_key、update_id、planned_ns | 明确标记没有发生请求的计划槽位；revision=null。 |
| STAGE_BEGIN / STAGE_END | thread_key、stage_id、revision | 受控数据变换的入口/出口墙钟时刻；不包含入口前排队。 |
| FRAME_BEGIN | thread_key、frame_id | 实际帧开始回调的观察时刻。 |
| SYNC_CONSUME | thread_key、frame_id、revision | 同步阶段真正被消费的修订；不能使用“最近请求”猜测。 |
| RENDER_BEGIN / RENDER_END | thread_key、frame_id | 实际渲染阶段边界，按实际 Qt 回调语义接入。 |
| FRAME_SUBMIT | thread_key、frame_id、revision | frameSwapped 的提交标记；revision 必须来自该帧的同步消费关联。不是实际呈现反馈。 |
| LOSS | dropped_count | 应用记录缓冲溢出等已知丢失；不伪造未知的关联编号。 |

同一文件按分配 seq 的导出顺序存储，线程内时间不能倒退，跨线程行不要求按 timestamp 排序。阶段可跨线程并行，但单个 stage 的 BEGIN/END 必须属于同一身份与修订。应用线程在热路径只写有界缓冲，不逐帧刷文件或等待服务；缓冲满时计数并最终导出 LOSS，退出异常时无法确认的丢失量写 null。

修订可能被多个帧重复提交。请求时延只取该修订的首次对应提交；从未被消费但在后续消费前被较新请求覆盖的修订计为合并；其余已请求但截止结束仍未提交的修订计为未提交，二者互斥并保留数量。跳过槽位另计，不伪装成合并。K1 未验证关联或应用记录丢失时，请求时延为 null，不影响可用的阶段与提交间隔指标。

## 调度、固定控制和后台记录

调度 CSV 的 `event` 为 wakeup/wakeup_new/switch/migrate/exit/loss。switch 行的 tid 是切出者，other_tid 是切入者，prev_state 规范为 runnable/blocked/exited/unknown；其他行 tid 是事件主体，迁移目标为 target_cpu。CPU 空闲线程 tid=0 合法。保留影响目标线程的切换对端，不能只导出目标线程的首次唤醒。原始状态保存在 trace 中，无法确定的映射使用 unknown，不能算成阻塞证据。

collector 合并跨 CPU 记录后分配文件 seq，timestamp 保留原始时钟；分析器结合每 CPU 顺序和验证证据重建状态，处理 wakeup 后等待、runnable 切出后的抢占等待和迁移。丢事件或初始状态未知区间不得被默认为零等待。S0 的汇总资格采用保守规则：有调度或应用丢失时不启用整轮精确调度指标，区间级恢复精度留给后续版本。

control 每次 read/set/restore 记录 thread_key、旧值 previous_nice、请求值 requested_nice、回读 observed_nice、request_ns/call_start_ns/call_end_ns、outcome 与 errno；timestamp_ns=call_end_ns。旧值是调用前实际读值；成功 set/restore 必须回读一致。read 的 requested_nice=null。调用失败即使改变了部分目标，也须保留失败和恢复尝试，不能进入有效性能表。权限失败、目标消失、身份不符、系统调用失败、回读失败和恢复失败分别编码，不合并成“成功退出”。request_ns 在 S0 是控制操作请求进入控制器的时刻，不是未来 BEGIN 消息的发送时刻。

background 每行表示一个 worker 的 `[interval_start_ns,timestamp_ns)` 区间，completed_tasks 是该区间完成的任务数而非累计数；task_iterations 在配置中固定，checksum 是已完成结果的 64 位校验累加值，十六进制 16 位小写表示。具体任务算法由 B0 定义并记录版本，禁止按墙钟忙等。各 worker 的区间不得重叠，吞吐总量按共同采样窗口计算，不能简单把不同时间窗的任务率相加。

## 状态、完整性与指标

`status.state` 生命周期：created → running → completed/failed/interrupted。初始化失败允许 created → failed。completed 表示启用模块按协议结束、文件导出完成，不表示分析完成、数据精确或关口通过。reason 在失败/中断时必填；启用模块退出码必须记录，禁用模块为 null。

丢失量按 app/scheduler/control/background 分流记录。0 表示已确认没有丢失，null 表示无法确认，正数表示已知丢失。seq 缺口、LOSS 行和最终总量必须一致；已记录数量不能大于总量。被 SIGKILL 的模块不能凭“没有 LOSS 行”推定零丢失。status.issues 保留不完整、恢复失败等可定位原因。

summary.analysis_state 初始为 not_run，metrics=null，三个 eligibility 均为 false。分析后按以下规则分别启用：

| 资格 | 必要条件 |
| --- | --- |
| performance_comparison | measurement 来源、完整运行及分析、冻结三项完成、无丢失或未知量、无控制/恢复失败、无组件异常及 issues；性能比较资格仍需基于对应实现和实验方案审查。 |
| request_latency | 分析完成、K1 关联已验证、应用事件完整。 |
| scheduler_attribution | 分析完成、采集开启、K2 时钟验证区间覆盖采样窗口、调度与应用事件完整。 |

`data_origin=synthetic` 永远禁止 performance_comparison；它可以用于验证分析算法，但不能证明 K1/K2 实测已通过。资格关闭时 reasons 列出原因，相关指标为 null，不能用零代替缺失。线程统计保留各自覆盖区间，不把并行线程时间相加当作帧总时长。

schema 中指标带有 `x-unit`。分析约定：阶段 p95/p99 使用入口落在采样窗口内、且有完整出口的阶段墙钟时长，按最近秩法 `ceil(p*n)` 取样；超预算定义为 duration>B，分母 stage_count；出口可在排空期，但无法配对的阶段必须报告完整性问题，不能静默丢弃。迟到为实际请求晚于计划的槽位数；计数同时保留 planned/requested/skipped/coalesced/unsubmitted。提交间隔按采样窗口内相邻提交求差。请求时延只用首个匹配提交并同时报告合并/未提交分母；没有有效样本时分位数为 null。controller_cpu_ns 是进程 CPU 时间，不是墙钟；control_call_count 包含 read/set/restore 调用，failure_count 是非 ok 数。background tasks/s 使用有效共同时间窗，不能计入预热任务。

## 模块 CLI 与就绪协议

下表定义命令契约。当前 demo 与 runner 支持 E1 默认策略、无竞争且关闭调度采集的组合，runner 先做契约检查，summary 保持 `not_run`；可随后单独运行分析器更新 summary。各模块提供同名入口；公共 --help/--version 必须可用，--version 输出组件版本与契约版本。

| 模块 | 入口与参数 |
| --- | --- |
| demo | `frametune-demo --run-dir DIR` |
| collector | `frametune-collector --run-dir DIR` |
| background | `frametune-background --run-dir DIR` |
| controller | `frametune-controller --run-dir DIR` |
| runner | `frametune-runner --config FILE --output-root DIR` |
| analyze | `frametune-analyze --run-dir DIR` |
| 契约检查 | `python tools/validate_run.py DIR` |

worker 四个入口读取 DIR/config.json；配置无 start_at_ns 时等待握手，不能自行开始负载。runner 创建全新目录（存在则拒绝覆盖），写配置和初始 status，初始化空 summary，启动模块。stdout 只输出 lifecycle JSONL（ready/drained/done/error），stderr 用于诊断，stdin 接收每行一条 command JSON；消息定义均在 schema。runner 的常规 stdout 可输出最终目录，不能混入 worker 协议。

1. collector 配好采集但尚不计正式窗口；background 创建 worker 并等待；demo 初始化并输出实际 Qt/后端/render loop 和线程身份。各进程向 runner 发送 ready。若 render 线程需要首帧才出现，可在 ready 前执行初始化帧；不计入重放序列和实验窗口。
2. runner 汇总身份。通过 A-R 且冻结目标与协议后，在 fixed 策略中由 runner 调用进程内的 `FixedNice`，根据登记身份完成设置和回读，并记下 controller 的 ready。各模块就绪后才开始采样。
3. runner 选择留有启动余量的共同 start_at_ns，原子更新 config，将 command=start/start_at_ns 广播给所有启用 worker。worker 不得早于该时刻执行正式重放或竞争任务；共同 start_at_ns 已错过则报错终止，不能各自平移起点。start 消息与最终 config 必须一致。
4. 预热加采样窗口结束后，demo 停止新更新、排空当前帧记录并输出 drained，保持线程存活等待 stop；background 输出最后区间并结束。runner 收到 drained 后调用 `FixedNice` 恢复原值，再通知 demo stop 退出，最后停止 collector 并汇总丢事件。停止 drain 时间不属于采样窗口。
5. worker 导出完成输出 done；异常输出 error 并以非零码退出。runner 等待退出、生成 metadata/status 与原始文件，调用分析和校验。分析失败保留原始运行，summary 标 failed；不能把分析失败伪装成没有慢帧。

stop 的 start_at_ns=null。SIGINT/SIGTERM 或 stdin 关闭均触发停止和恢复；清理完成前不输出 done。普通退出清理不能代替未来动态服务的异常恢复设计。stdout ready/error 的 details 包含模块事实与具体错误，runner 按模块写入正式 metadata/status；threads 仅在报告身份时非空。

退出码：0 正常导出；2 配置/版本/参数错误；3 环境或权限不可用；4 身份或设置回读不一致；5 采集/导出失败；6 清理或恢复失败；收到信号并完成清理后使用 130/143。模块日志与非零结果均保留；runner 遇到任何必需模块失败就停止当前运行。契约校验 CLI 使用 0 有效、1 无效、2 参数错误；失败运行如实记录也能通过契约检查，这不授予性能资格。

## 联调样例与验证

[valid-run](../fixtures/s0/valid-run/config.json) 是完整的**合成格式样例**，包含正常阶段、一次抢占及迁移、合并修订与未提交修订；控制 CSV 仅表头表示 default 策略。summary 故意保持 not_run，不伪装成已经实现分析器。lifecycle 展示 demo 的 ready/done；原始轨迹占位文件也明确标注合成来源。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python tools/validate_run.py fixtures/s0/valid-run
.venv/bin/python -m unittest discover -s tests -v
```

分析器可用 `--timeline PATH` 另存已对齐的逐线程区间；未覆盖或无法重建的区间标为 `unknown`。样本窗内的更新计数以绝对计划槽位为分母，消费和首次提交可以延伸到排空期。背景吞吐要求各 worker 的采样区间完整覆盖共同窗口，不按比例拆分跨界任务数。

改变 schema 时必须同时更新样例和边界测试。S0 验收是这些文件与命令能为 D0/C0/B0/N0/R0/Y0 提供共同接口；真实线程识别、修订关联、时钟与测量开销仍分别等待 E1、K1、K2、K3。
