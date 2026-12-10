# 参考资料与调研边界

整理日期：2026-12-10。本文件保留已有调研的来源与限制，没有运行时兼容性或性能验证结论。

## 已确认的实现约束

- 所审阅 openEuler 内核提交 `c94b22a989b44b8bc8139a597df0ff8b79fcc5d2` 的 x86/ARM64 defconfig 都未开启 `CONFIG_UCLAMP_TASK`。同一提交的 `CONFIG_SCHED_CLASS_EXT` 在 ARM64 开启、x86 未开启。不能仅凭主线内核版本推断发行版扩展能力，也不能把源码 defconfig 当成实际安装配置。
- OpenHarmony 的帧接口包含动画、构建、布局、渲染等阶段及线程/焦点信息；RTG 包装层调用 `/proc/self/sched_rtg_ctrl`，不能假定 openEuler 有兼容节点。该版本 `SetMaxUtil()` 还是返回 0 的占位实现。
- FangTian 的所审阅代码存在 QoS VSync 回调与动态加载资源调度客户端的路径。代码入口存在，不代表目标桌面已启用同样的服务；VSync 控制也不能直接等同于 CPU 帧调度。
- oeAware 所审阅执行器有周期调度和消息处理，线程识别与实时调优插件也已存在；其逐帧控制延迟尚未实测。第一版不把整个控制闭环依赖于插件框架。
- Qt `frameSwapped` 表示排队等待呈现，不等于实际显示。渲染相关回调的线程语义需要按实际 Qt 版本核实。
- Linux nice 可以针对线程设置，但要处理权限与组调度条件。提高优先级不会提供帧截止时间保证。

这些结论只覆盖下面列出的资料与源码样本，不能证明社区没有更接近的现成方案。应用语义辅助资源调优已有 OpenHarmony、Android 等先例。本项目的贡献需要通过实现和对照实验建立。

## 官方文档与项目来源

原始抓取校验值见 [sources.json](sources.json)。仓库不附带第三方源码或网页快照；下列链接用于追溯依据。固定源码提交可用于复核，滚动文档可能发生变化。


- [openeuler-mirror/kernel — arch/x86/configs/openeuler_defconfig](https://raw.githubusercontent.com/openeuler-mirror/kernel/c94b22a989b44b8bc8139a597df0ff8b79fcc5d2/arch/x86/configs/openeuler_defconfig)
- [openeuler-mirror/kernel — arch/arm64/configs/openeuler_defconfig](https://raw.githubusercontent.com/openeuler-mirror/kernel/c94b22a989b44b8bc8139a597df0ff8b79fcc5d2/arch/arm64/configs/openeuler_defconfig)
- [openeuler-mirror/ft_engine — display_server/rosen/modules/render_service/core/pipeline/rs_qos_thread.cpp](https://raw.githubusercontent.com/openeuler-mirror/ft_engine/5727ca4fde622254f6272320fe23ea124d4dcc08/display_server/rosen/modules/render_service/core/pipeline/rs_qos_thread.cpp)
- [openeuler-mirror/ft_engine — window_manager/wmserver/src/zidl/ressched_report.cpp](https://raw.githubusercontent.com/openeuler-mirror/ft_engine/5727ca4fde622254f6272320fe23ea124d4dcc08/window_manager/wmserver/src/zidl/ressched_report.cpp)
- [openeuler-mirror/oeAware-manager — include/oeaware/interface.h](https://raw.githubusercontent.com/openeuler-mirror/oeAware-manager/b8cc46de9aa06ea36c24ac96434289c1e84cea65/include/oeaware/interface.h)
- [openeuler-mirror/oeAware-manager — src/plugin_mgr/instance_run_handler.cpp](https://raw.githubusercontent.com/openeuler-mirror/oeAware-manager/b8cc46de9aa06ea36c24ac96434289c1e84cea65/src/plugin_mgr/instance_run_handler.cpp)
- [openeuler-mirror/oeAware-manager — src/plugin/tune/system/realtime/realtime_tune.cpp](https://raw.githubusercontent.com/openeuler-mirror/oeAware-manager/b8cc46de9aa06ea36c24ac96434289c1e84cea65/src/plugin/tune/system/realtime/realtime_tune.cpp)
- [openeuler-mirror/oeAware-manager — src/plugin/scenario/thread_aware/thread_aware.cpp](https://raw.githubusercontent.com/openeuler-mirror/oeAware-manager/b8cc46de9aa06ea36c24ac96434289c1e84cea65/src/plugin/scenario/thread_aware/thread_aware.cpp)
- [openharmony/frame_aware_sched — README_zh.md](https://raw.githubusercontent.com/openharmony/frame_aware_sched/30a8af7c06770211690c1f44a522a530279cc542/README_zh.md)
- [openharmony/frame_aware_sched — interfaces/innerkits/frameintf/rtg_interface.cpp](https://raw.githubusercontent.com/openharmony/frame_aware_sched/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/rtg_interface.cpp)
- [openharmony/frame_aware_sched — interfaces/innerkits/frameintf/frame_msg_intf.h](https://raw.githubusercontent.com/openharmony/frame_aware_sched/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/frame_msg_intf.h)
- [openharmony/frame_aware_sched — interfaces/innerkits/frameintf/frame_ui_intf.h](https://raw.githubusercontent.com/openharmony/frame_aware_sched/30a8af7c06770211690c1f44a522a530279cc542/interfaces/innerkits/frameintf/frame_ui_intf.h)
- [openharmony/frame_aware_sched — bundle.json](https://raw.githubusercontent.com/openharmony/frame_aware_sched/30a8af7c06770211690c1f44a522a530279cc542/bundle.json)
- [linux-uclamp](https://docs.kernel.org/scheduler/sched-util-clamp.html)
- [linux-cgroup-v2](https://docs.kernel.org/admin-guide/cgroup-v2.html)
- [linux-setpriority](https://man7.org/linux/man-pages/man2/setpriority.2.html)
- [qt-qquickwindow](https://doc.qt.io/qt-6/qquickwindow.html)
- [qt-scenegraph](https://doc.qt.io/qt-6/qtquick-visualcanvas-scenegraph.html)
- [android-hints](https://source.android.com/docs/core/perf/performance-hint-api)
- [gamemode](https://raw.githubusercontent.com/FeralInteractive/gamemode/master/README.md)
- [wayland-presentation](https://raw.githubusercontent.com/wayland-mirror/wayland-protocols/main/stable/presentation-time/presentation-time.xml)
- [linux-sched-ext](https://docs.kernel.org/scheduler/sched-ext.html)

补充实验实现入口：

- [ftrace 文档与时钟配置](https://docs.kernel.org/trace/ftrace.html)
