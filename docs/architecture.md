# FrameTune 架构

本文按一次实验的执行顺序说明：

- 哪些代码在 macOS 宿主机运行；
- 哪些代码在 openEuler 来宾用户态运行；
- 哪些代码进入 Linux 内核；
- 各模块之间通过什么接口连接；
- RTG 补丁具体改了内核的哪些位置。

## 总体架构

```mermaid
flowchart TB
    subgraph MAC["macOS 宿主机"]
        HOST["批次入口<br/>snapshot-switch / start"]
        SV["vanilla 快照<br/>saved_entry = vanilla-kernel"]
        SF["Frame RTG 快照<br/>saved_entry = frame-rtg-kernel"]
        RAW["results/<批次><br/>原始运行目录"]
        EXT["外部校验与复算<br/>validate / audit / analyze"]

        HOST --> SV
        HOST --> SF
        RAW --> EXT
    end

    subgraph BOOT["Parallels VM 启动结果"]
        KV["vanilla-kernel<br/>WALT / RTG / Frame RTG off"]
        KF["frame-rtg-kernel<br/>WALT + RTG + Frame RTG on"]
        SV -->|"默认启动"| KV
        SF -->|"默认启动"| KF
    end

    subgraph USER["openEuler 来宾用户态"]
        R["runner<br/>编排"]
        D["frametune-demo<br/>T6 UI / 三组实验条件"]
        B["frametune-background<br/>4 个竞争 worker"]
        RUN["单轮 run 目录<br/>app_events / background<br/>metadata / status / lifecycle"]

        R -->|"start / stop JSON"| D
        R -->|"start / stop JSON"| B
        D -->|"应用事件与 lifecycle"| RUN
        B -->|"后台样本与 lifecycle"| RUN
        R -->|"统一窗口与状态"| RUN
    end

    subgraph KERNEL["openEuler 来宾内核"]
        P["procfs 控制入口<br/>/proc/self/sched_rtg_ctrl"]
        C["rtg_ctrl.c<br/>ioctl 分发"]
        G["rtg.c<br/>成员关系与组状态"]
        F["frame_rtg.c<br/>帧窗口 / vload / util"]
        S["调度接入<br/>core / fair / rt / WALT / cpufreq"]

        P --> C
        C --> G
        C --> F
        G --> S
        F --> S
    end

    KV -->|"启动用户态"| USER
    KF -->|"启动用户态"| USER
    HOST -->|"SSH 部署并启动 runner"| R
    D -->|"仅 Frame RTG 两组：ioctl"| P
    RUN -->|"SCP 导出原始数据"| RAW
```

正式流程中，来宾只负责运行和写原始数据。运行目录导出到 macOS 后，宿主机再执行
`validate_run.py`、`analyze/main.py` 和批量复算。这两个工具本身与 Linux 无关，但当前
主流程不再在来宾中生成最终分析结果。

## 一次独立 trial 的数据流

```mermaid
sequenceDiagram
    participant H as macOS 宿主机
    participant P as Parallels 快照
    participant K as 来宾内核
    participant U as 来宾用户态
    participant A as 宿主机分析器

    H->>P: snapshot-switch + start
    P->>K: 按 saved_entry 启动默认内核
    K->>U: 启动 openEuler 用户态
    H->>U: SSH 部署 overlay 并启动 runner
    U->>U: runner 启动 demo 与 background（每 boot 只跑一个 arm）
    U->>K: Frame RTG 或 Dependencies 发送 ioctl
    K-->>U: 调度组成员并返回执行结果
    U->>U: 写入本 trial 的 run 目录
    U-->>H: SCP 导出完整原始批次
    H->>A: 校验、修订关联、逐轮分析
    A-->>H: summary.json 与 recheck.json
```

## 三组实验

| 实验组 | 用户态行为 | 内核条件 |
| --- | --- | --- |
| Vanilla | 不建立 RTG，不调用 RTG ioctl | `vanilla-kernel` |
| Frame RTG | GUI、Render 加入 Frame RTG | `frame-rtg-kernel` |
| Frame RTG + Dependencies | GUI、Render 和 `llvmpipe-1/2/3` 加入 Frame RTG | `frame-rtg-kernel` |

`frame-rtg-kernel` 是内核构建档位，不是第三组实验。

## 模块职责

| 模块 | 运行位置 | 职责 |
| --- | --- | --- |
| `tools/run_parallels_frame_rtg_deps.sh` | macOS 宿主机 | 恢复快照、切换内核、部署实验文件、调用来宾入口 |
| `tools/lib/parallels_vm.sh` | macOS 宿主机 | Parallels VM 生命周期和 SSH/SCP 封装 |
| `runner/main.py` | 来宾用户态 | 创建 run 目录、启动 demo/background、同步开始时间、收集结束状态 |
| `demo/main.cpp` | 来宾用户态 | 生成 T6 UI 负载、执行三组条件、导出应用事件 |
| `src/frametune/backend/linux_rtg.cpp` | 来宾用户态 | 把内核 RTG ioctl ABI 包装为 C++ 接口 |
| `runner/background/main.py` | 来宾用户态 | 创建固定 CPU 竞争 worker，记录完成数 |
| `tools/validate_run.py` | 宿主机分析阶段 | 按 schema 校验运行目录结构和跨文件约束 |
| `analyze/main.py` | 宿主机分析阶段 | 计算截止错过率、提交时延和后台吞吐 |
| `tools/analyze_frame_rtg_deps_recheck.py` | 宿主机 | 审核四个启动块并复算三组结果 |

## 主要接口

### 1. 宿主机到来宾

```text
prlctl snapshot-switch / start
SSH
SCP
```

用途：

- 切换到默认启动 `vanilla-kernel` 或 `frame-rtg-kernel` 的快照；
- 部署当前源码 overlay；
- 执行来宾侧 runner。

### 2. Runner 到 demo / background

生命周期消息通过 stdout 以 JSONL 发送，控制消息通过 stdin 发送 JSON。

```text
runner -> demo/background: {"command":"start","start_at_ns":...}
runner -> demo/background: {"command":"stop","start_at_ns":null}
demo/background -> runner: ready
demo/background -> runner: drained
demo/background -> runner: done / error
```

`start_at_ns` 是共同起点，保证 UI 更新和后台负载使用同一测量窗口。

### 3. Demo 到内核

Demo 打开：

```text
/proc/self/sched_rtg_ctrl
```

然后通过 `ioctl` 发出 RTG 请求：

| C++ 接口 | 内核动作 |
| --- | --- |
| `enable()` / `disable()` | 启用或关闭 RTG |
| `createGroup()` | 创建 Frame RTG 组 |
| `addThread()` | 将 GUI、Render 或 `llvmpipe` worker 加入组 |
| `setFrameAttributes()` | 设置组对应的帧率和优先级类型 |
| `beginFrame()` / `setMargin()` / `endFrame()` | 帧窗口和阶段裕量控制 |
| `searchGroup()` | 查询线程当前所属组 |
| `destroyGroup()` | 销毁实验组 |

当前三组主实验不发送逐帧提示，因此 Frame RTG 两组主要使用：

```text
enable
createGroup
addThread
setFrameAttributes
searchGroup
destroyGroup
```

### 4. 模块到运行目录

一次运行生成：

```text
config.json
metadata.json
status.json
summary.json
app_events.csv
background.csv
lifecycle.jsonl
logs/
```

接口由 [contract-v1.schema.json](../schemas/contract-v1.schema.json) 定义，由 [validate_run.py](../tools/validate_run.py) 校验。

## 内核改动边界

内核补丁位于 [openEuler-frame-rtg.patch](../kernel/rtg/patches/openEuler-frame-rtg.patch)。

### 控制面

| 文件 | 改动 |
| --- | --- |
| `fs/proc/base.c` | 暴露 `/proc/<pid>/sched_group_id` 和 `/proc/self/sched_rtg_ctrl` |
| `kernel/sched/rtg/rtg_ctrl.c` | 实现 ioctl 命令分发、创建组、加线程、帧状态、margin 查询等 |
| `kernel/sched/rtg/rtg_ctrl.h` | 定义控制接口使用的内部结构 |

用户态和内核共享的控制 ABI 固定在 `linux_rtg.cpp`：

```text
ioctl magic = 0xAB
max tids = 5
group structure = 40 bytes
```

### RTG 核心

| 文件 | 改动 |
| --- | --- |
| `kernel/sched/rtg/rtg.c` | 实现 RTG 组、成员关系、组查找、任务加入/移除 |
| `kernel/sched/rtg/rtg.h` | 定义 RTG 核心数据结构 |
| `include/linux/sched/rtg.h` | 向调度器公开 RTG 类型和接口 |
| `include/linux/sched.h` | 在 `task_struct` 中维护 RTG 深度等状态 |
| `kernel/fork.c` / `kernel/exit.c` | fork 初始化和退出时清理 RTG 归属 |

这一层回答：

```text
任务属于哪个 RTG？
如何加入、移除和查找成员？
调度器在哪些路径调用 RTG 回调？
```

### Frame RTG

| 文件 | 改动 |
| --- | --- |
| `kernel/sched/rtg/frame_rtg.c` | 帧窗口、帧率、vload/util、margin、线程优先级状态 |
| `kernel/sched/rtg/frame_rtg.h` | Frame RTG 内部接口 |
| `include/linux/sched/frame_rtg.h` | 定义 `frame_info` 和公开 Frame RTG 接口 |

这一层回答：

```text
当前是哪一帧？
这一帧的负载和紧急程度是多少？
任务应使用什么优先级类型？
帧开始、margin 变化和帧结束时如何更新组状态？
```

### 调度器接入点

| 文件组 | 改动 |
| --- | --- |
| `kernel/sched/core.c` | 调度主路径、任务组切换、唤醒和节拍更新 |
| `kernel/sched/fair.c` | CFS 入队、出队、选核和迁移路径 |
| `kernel/sched/rt.c` | RT 入队、出队和实时任务路径 |
| `kernel/sched/sched.h` | 扩展调度器内部结构 |
| `kernel/sched/deadline.c` / `stop_task.c` | 调度类一致性处理 |
| `kernel/sched/sched_avg.c` / `walt.c` / `walt.h` | WALT 窗口负载、组负载和 CPU 能力反馈 |
| `kernel/sched/core_ctl.c` / `core_ctl.h` | 集群和 CPU 供给 |
| `kernel/sched/cpufreq_schedutil.c` | 调度负载到调频决策 |
| `kernel/sched/cputime.c` | 任务 CPU 时间归类 |

核心链路可以概括为：

```text
ioctl 创建/更新 RTG
    -> RTG 成员关系
    -> Frame RTG 计算当前窗口需求
    -> WALT/调度器读取组需求
    -> 任务放置、抢占、CPU 供给和调频发生变化
```

### 观测与调试

| 文件 | 改动 |
| --- | --- |
| `include/trace/events/rtg.h` | RTG/Frame RTG tracepoint |
| `include/trace/events/walt.h` | WALT tracepoint 扩展 |
| `kernel/sched/debug.c` | 调度器调试输出 |
| `kernel/sched/rtg/Kconfig` | RTG/Frame RTG 编译选项 |

当前三组主实验不采集调度 trace；这些接口用于内核调试和后续归因。

## 一次实验的调用顺序

```text
1. macOS 切换到对应内核快照并启动
2. SCP 部署源码 overlay
3. Python runner 创建 run 目录
4. runner 启动 C++ demo 和 Python background
5. runner 广播共同 start_at_ns
6. demo 执行 T6 UI 负载
   - Vanilla：不调用 RTG
   - Frame RTG：GUI + Render 入组
   - Frame RTG + Dependencies：再加 llvmpipe-1/2/3
7. demo 通过 ioctl 控制内核 RTG
8. 内核调度器按 RTG/Frame RTG 状态调度任务
9. demo/background 导出 CSV 和 lifecycle
10. runner 导出 metadata/status
11. 宿主机通过 SCP 导出本 trial 的原始数据
12. 重复三组独立 trial，再执行契约校验、修订关联和统计
```

## 推荐阅读顺序

1. [README](../README.md)：先看三组定义和最终表格。
2. 本文：理解宿主、来宾用户态和内核的边界。
3. [run_parallels_frame_rtg_deps.sh](../tools/run_parallels_frame_rtg_deps.sh)：看实验如何启动。
4. [runner/main.py](../runner/main.py)：看进程编排和输出目录。
5. [demo/main.cpp](../demo/main.cpp)：看三组条件如何执行。
6. [linux_rtg.cpp](../src/frametune/backend/linux_rtg.cpp)：看用户态如何调用内核。
7. [kernel patch](../kernel/rtg/patches/openEuler-frame-rtg.patch)：从 `rtg_ctrl.c`、`rtg.c`、`frame_rtg.c` 向调度器路径阅读。
