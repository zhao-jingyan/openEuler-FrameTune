# OpenHarmony 帧感知调度机制拆解

## 目的与边界

本文为 M0 的只读源码拆解，供 M2 讨论在 openEuler 上选择用户态接入、复用现有 OS 能力或扩展系统接口时使用。结论只描述固定上游提交中的职责、调用关系和可见证据；不判断 openEuler 是否已有相同接口，也不将 README 的架构描述等同于该提交中每条路径都完整实现。

固定来源：`openharmony/frame_aware_sched` 提交 [`30a8af7c06770211690c1f44a522a530279cc542`](https://github.com/openharmony/frame_aware_sched/tree/30a8af7c06770211690c1f44a522a530279cc542)。源码链接均固定到该提交，行号便于复核。

## 架构概览

README 将部件划分为两个执行侧：运行于应用进程的绘帧信息收集组件，以及运行于系统服务进程的帧感知调度机制组件。前者包含绘帧事件处理、滑动场景策略和模型处理；后者包含系统事件处理、应用管控、调度参数管控和 RTG 分组管理。README 还明确图示了系统事件由全局资源调度管控子系统送入机制组件，以及调度特性接口向内核下发命令。证据：[README_zh.md「框架」](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/README_zh.md#L35-L59)。

源码可见的数据与控制主链可概括为：

```text
绘帧调用点
  → FrameUiIntf
  → FrameMsgMgr（事件映射与场景分发）
  → RmeSceneSched / RmeCoreSched
  → RTG ioctl 包装
  → /proc/self/sched_rtg_ctrl

系统侧调用方
  → FrameMsgIntf（EventRunner 异步投递）
  → IntelliSenseServer（应用状态、焦点、线程、配置）
  → RTG 分组与授权/QoS 接口
```

这里的“系统侧调用方”是根据 `FrameMsgIntf` 暴露的报告入口描述；此仓库样本显示入口如何排队并交给 `IntelliSenseServer`，但没有在这些文件中完整展示系统服务如何订阅或产生每一种上游事件。

## 按职责拆解

| 图中职责 | 源码路径与关键符号 | 源码证据与实际边界 |
|---|---|---|
| 绘帧信息采集 | `interfaces/innerkits/frameintf/frame_ui_intf.h`：`FrameUiIntf`；`frame_ui_intf.cpp`：`Init`、`BeginFlushAnimation`、`BeginFlushBuild`、`BeginFlushLayout`、`BeginFlushRender`、`BeginFlushRenderFinish`、`BeginListFling`、`EndListFling`；`common/include/frame_info_const.h`：`FrameEvent` | UI 接口把动画、构建、布局、渲染及滑动开始/结束转换成 `FrameEvent` 并交给 `FrameMsgMgr::EventUpdate`；事件枚举还包括 post-flush、commands、animate、render、send-commands 阶段。[头文件](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/frame_ui_intf.h#L21-L53)；[实现](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/frame_ui_intf.cpp#L33-L52)；[事件枚举](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/common/include/frame_info_const.h#L21-L50)。README 描述了模型处理和按阶段调节的目标，但本提交里 `frame_trace.cpp` 的跟踪 API 是空实现；不能据此认为 README 所述的完整模型/帧时长闭环都在此样本中落地。[README_zh.md](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/README_zh.md#L63-L73)；[frame_trace.cpp](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/frame_trace.cpp#L20-L93) |
| 系统事件 | `interfaces/innerkits/frameintf/frame_msg_intf.h/.cpp`：`ReportAppInfo`、`ReportProcessInfo`、`ReportCgroupChange`、`ReportWindowFocus`、`ReportRenderThread`；`frameworks/core/frame_aware_policy/src/intellisense_server.cpp` 对应同名处理函数 | `FrameMsgIntf` 创建 `EventRunner`/`EventHandler`，各 `Report*` 将参数捕获后 `PostTask` 到 `IntelliSenseServer`。接口覆盖进程创建/退出、前后台相关 cgroup 变化、焦点状态和 render TID 报告。[接口声明](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/frame_msg_intf.h#L25-L44)；[初始化与投递](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/frame_msg_intf.cpp#L31-L60)；[报告入口](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/frame_msg_intf.cpp#L62-L124)。README 将这些事件归因于全局资源调度管控子系统；本仓库内的接口实现没有证明上游订阅注册位置、传输协议和每种事件的真实生产者。 |
| 事件/API 流程 | 应用侧 `FrameUiIntf → FrameMsgMgr → FrameSceneSched → RmeSceneSched → RmeCoreSched`；系统侧 `FrameMsgIntf → IntelliSenseServer` | `FrameMsgMgr::FrameMapKeyToFunc` 将逐帧事件映射到处理方法，再由场景策略对象转发；`EVENT_SET_PARAM` 单独进入 `SetSchedParam`。[映射与分发](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_collector/src/frame_msg_mgr.cpp#L54-L115)；[抽象阶段接口](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_collector/include/frame_scene_sched.h#L23-L45)。`FrameUiIntf::Init` 初始化收集链路；系统侧 `FrameMsgIntf::Init` 异步初始化 `IntelliSenseServer`。[应用侧初始化](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/frame_ui_intf.cpp#L33-L45)；[系统侧初始化](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/frame_msg_intf.cpp#L31-L42)。 |
| 应用管控 | `frameworks/core/frame_aware_policy/include/app_info.h`、`src/app_info.cpp`：`AppInfo`；`src/intellisense_server.cpp`：`NewAppRecord`、`NewForeground`、`NewBackground`、`NewDiedProcess`、`ReportProcessInfo`、`ReportCgroupChange` | `AppInfo` 保存 PID、UID、UI/render TID、焦点、RTG ID 和应用状态。[字段与访问器](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_policy/include/app_info.h#L21-L70)。`IntelliSenseServer` 按进程/UID 维护历史记录；前台时尝试建组，后台或进程死亡时结束场景并销毁组。[建组及线程加入](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_policy/src/intellisense_server.cpp#L88-L131)；[退出前台](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_policy/src/intellisense_server.cpp#L133-L179)。焦点回调在此实现里只记录焦点变化日志，没有看到它改变 RTG 或策略状态。[ReportWindowFocus](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_policy/src/intellisense_server.cpp#L217-L234)。 |
| 参数管控 | `frameworks/core/frame_aware_policy/src/para_config.cpp`：`ParaConfig::IsXmlPrepared` 等；`include/para_config.h`；`profiles/hwrme.xml`；`IntelliSenseServer::ReadXml`、`SetPara` | 启动读取 XML 中 enable、SOC、reset count、FPS 列表、render type 和 framedetect 配置；示例 profile 包含 enable、60/90 FPS、render type 和 default_util。[解析入口](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_policy/src/para_config.cpp#L35-L75)；[配置样例](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/profiles/hwrme.xml#L15-L28)；[服务读取与开关](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_policy/src/intellisense_server.cpp#L42-L85)。需注意，`SetPara` 在本提交仅按 render type/FPS 查找 map 并记录大小，没有在该函数里将查得参数写入内核。[SetPara](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_policy/src/intellisense_server.cpp#L309-L318)。 |
| RTG 分组管理 | `interfaces/innerkits/frameintf/rtg_interface.cpp` 与 `common/include/rtg_interface.h`：`EnableRtg`、`CreateNewRtgGrp`、`AddThreadToRtg`、`RemoveRtgThread`、`ClearRtgGrp`、`DestroyRtgGrp`、`SetFrameRateAndPrioType`、`BeginFrameFreq`、`EndFrameFreq`、`EndScene`、`SetMinUtil`、`SetMargin`、查询接口 | 包装层将分组创建、线程增删、组销毁、帧频阶段和组属性操作封装成 ioctl。`IntelliSenseServer::TryCreateRtgForApp` 将 UI/PID 线程及已知 render TID 加入新组；后续 `ReportRenderThread` 可把迟到上报的渲染线程加入前台组。[RTG API 声明](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/common/include/rtg_interface.h#L42-L106)；[建组包装](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/rtg_interface.cpp#L96-L139)；[生命周期管理调用](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_policy/src/intellisense_server.cpp#L109-L148)；[render TID 后续加入](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_policy/src/intellisense_server.cpp#L191-L215)。 |
| 内核接口 | `interfaces/innerkits/frameintf/rtg_interface.cpp`；`common/include/rtg_interface.h`；`qos_manager/src/qos_common.cpp`、`qos_manager/include/qos_common.h` | RTG 包装打开 `/proc/self/sched_rtg_ctrl`，用 `_IOWR` 定义的命令执行 ioctl；命令族覆盖 enable、组操作、帧频、scene、min/max util、margin 和查询。[节点与 ioctl 命令](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/rtg_interface.cpp#L37-L73)。QoS/授权包装另用 `/proc/thread-self/sched_qos_ctrl` 和 `/dev/auth_ctrl`，包含 `AuthEnable`、`AuthPause`、`AuthDelete` 等接口。[节点打开和授权调用](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/qos_manager/src/qos_common.cpp#L30-L68)。此仓库包含用户态 ioctl ABI 包装，不包含这些 proc/device 节点对应的内核实现；因此其命令语义、权限校验与内核端资源恢复仍需外部内核源码佐证。另，`SetMaxUtil` 在该版本直接返回 0，是占位实现，并未下发 ioctl。[SetMaxUtil](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/rtg_interface.cpp#L336-L360)。 |
| 生命周期与清理 | `IntelliSenseServer::NewBackground`、`NewDiedProcess`；`RmeCoreSched::~RmeCoreSched`；`FrameMsgIntf::Stop`；`FrameMsgMgr::~FrameMsgMgr`；`RmeSceneSched::~RmeSceneSched` | 应用切后台或进程退出时，若存在正数 RTG ID，则执行 `EndScene` 后 `DestroyRtgGrp`；死亡记录随后从应用历史表删除。[后台/死亡清理](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_policy/src/intellisense_server.cpp#L133-L179)。应用侧场景结束重置工作状态；`RmeCoreSched` 析构调用 `EnableRtg(false)`。[场景结束](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_collector/src/rme_scene_sched.cpp#L161-L170)；[核心调度析构](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_collector/src/rme_core_sched.cpp#L32-L38)。`FrameMsgIntf::Stop` 移除 handler 中的事件并停止 runner；收集端管理器析构释放场景对象。[消息线程停止](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/frame_msg_intf.cpp#L126-L137)；[收集端对象析构](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_collector/src/frame_msg_mgr.cpp#L27-L48)。 |

## 关键时序与行为细节

1. **帧阶段控制是应用进程内的同步调用链。** `FrameUiIntf` 对每个阶段调用 `FrameMsgMgr::EventUpdate`；`FrameMsgMgr` 通过成员函数映射分派给场景对象。`RmeSceneSched` 仅在 `curWorkingStatus == 1` 时向 `RmeCoreSched` 转发阶段事件；begin/end frame 维护该状态。[事件映射](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_collector/src/frame_msg_mgr.cpp#L79-L98)；[场景门控和开始](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_collector/src/rme_scene_sched.cpp#L47-L61)；[场景结束](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_collector/src/rme_scene_sched.cpp#L161-L170)。
2. **该提交中的具体逐帧策略较窄。** `RmeCoreSched::BeginFlushAnimation` 查询当前进程已有 RTG 组并开始 frame frequency；`BeginFlushBuild`、`BeginFlushRender`、`RenderStart` 分别设置 margin；`SendCommandsStart` 调用 `EndFrameFreq`。多个阶段函数为空，`HandleEndScene` 也未实际调用 `EndScene`（只留下 trace 文本）。[具体实现](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_collector/src/rme_core_sched.cpp#L53-L150)。这与 README 的总体机制介绍应分别看待。
3. **应用状态事件和逐帧事件运行在不同处理路径。** `FrameMsgIntf` 将应用/系统报告排入独立 `EventRunner`；逐帧 UI 接口直接进入收集器对象。M2 需要决定目标系统上两类来源分别从哪里获得、是否跨进程传递，以及逐帧路径是否允许异步化。
4. **配置能力与有效策略不是一回事。** profile 有 FPS/render type/default_util 配置，服务也保存对应表；但此提交里 `SetPara` 只查表，`SetSchedParam` 仅打印日志，不能据此认定这些配置已完整驱动内核参数。[SetSchedParam](https://github.com/openharmony/frame_aware_sched/blob/30a8af7c06770211690c1f44a522a530279cc542/frameworks/core/frame_aware_collector/src/frame_msg_mgr.cpp#L287-L290)。

## 供 M2 选型使用的机制要素

从该提交可以把待迁移机制拆成以下独立接口面，M2 可逐项选择“用户态接入已有能力”“用户态兼容层”或“新增/扩展 OS 接口”，但本节不替 openEuler 作可用性判断：

- **帧语义来源：** 关键线程标识，以及动画、构建、布局、渲染、提交等阶段边界；上游以应用内 API 直接报告。
- **系统状态来源：** 进程创建/退出、前后台状态、焦点、render TID；上游机制侧提供报告 API，并通过 handler 串行投递给策略服务。
- **策略状态：** 按 PID/UID 维护应用记录、前后台状态和 RTG 组标识；处理新线程迟到注册及进程生命周期清理。
- **调度动作：** 对线程分组、设置组属性、逐帧开始/结束资源供给阶段，并在阶段边界设置参数。
- **配置与开关：** 启用开关、FPS/render type 选择及调度参数配置；应区分“配置被解析”与“配置确实作用于内核”。
- **权限与恢复：** 授权、后台暂停/撤销、组销毁、调度功能开关和服务退出清理；这部分必须与目标 OS 接口语义一起选型。

## 未决问题与证据限制

- 该仓库样本没有提供 `sched_rtg_ctrl`、`sched_qos_ctrl`、`auth_ctrl` 对应内核代码，因而无法从本仓库确定 ioctl 的内核端语义、权限模型、调度效果和异常恢复保证。
- `FrameMsgIntf` 展示了接收报告后的异步分发，但没有完整展示全局资源管控子系统如何注册/订阅事件、消息的来源实现及投递失败语义。
- README 提及模型处理、滑动策略和更广泛的帧感知目标；此提交中能直接验证的执行逻辑有限，且 `frame_trace.cpp` 为桩实现、`SetMaxUtil` 为桩、`SetPara`/`SetSchedParam` 未形成完整参数下发链。
- 当前证据没有覆盖厂商平台差异、设备配置覆盖、运行时权限、接口兼容版本或性能收益；这些不属于 M0 的结论。

## M0 交付判断

**材料足以作为 M2 的机制选型输入。**图中职责已逐项映射到固定提交里的源码路径、关键符号和可复核证据；同时标出了 README 架构与本提交可验证实现之间的差异，以及仓库未包含的内核端和事件生产端证据。M2 可以据此讨论每个接口面采用用户态接入还是 OS 扩展，而 openEuler 能力盘点及具体实现选择仍需由后续任务单独验证。
