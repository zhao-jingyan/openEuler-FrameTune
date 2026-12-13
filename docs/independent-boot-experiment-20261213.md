# Frame RTG 独立启动实验报告

**报告日期：** 2026-12-13
**冻结批次：** `frame-rtg-deps-independent-repro`
**实验结论：** 在当前 openEuler VM 和 Xvfb/llvmpipe 环境中，把参与软件提交的三个 `llvmpipe` worker 加入 Frame RTG，持续降低了软件提交截止错过率和提交 p95。方向稳定，绝对幅度仍受 VM 会话状态影响。

## 冻结信息

这份报告固定引用下面这批数据，不把后续实验拼入当前统计。

| 项目 | 值 |
| --- | --- |
| 设计 | `independent-boot` |
| 重复数 | 10 次 / 组 |
| 总启动数 | 30 |
| 唯一 boot ID | 30 |
| 原始批次 | `results/frame-rtg-deps-independent-repro/` |
| `recheck.json` SHA-256 | `50788f0680cd6ccc749f0ba6e2b8fe2dc2ba7c343fcd43e663870b2d3a961c8d` |
| `overlay.tar.gz` SHA-256 | `042fed48f47b3e1db26df06fb6d7bb248d73480555f3c94e70b3795dd085c2f0` |
| `frametune-demo` SHA-256 | `26968f67bd0fc4030226fb4f9ba177d45ee82294c27a85828fc682054554bb3b` |
| 渲染器 | `llvmpipe (LLVM 17.0.6, 128 bits)` |
| Qt | 6.5.2 |
| 图形后端 | `opengl`，线程化渲染 |

30 次启动的内核、配置和环境验收全部通过。每组 10 次启动、300 个计划槽。

## 研究问题

实验回答两个问题：

1. 只把 GUI、Render 加入 Frame RTG，能否改善饱和后台竞争下的软件帧提交？
2. 再把实际参与软件渲染提交的三个 `llvmpipe` worker 加入 Frame RTG，是否比只加入 GUI/Render 更好？

这里的“更好”以软件提交截止为准，不等同于屏幕没有掉帧。

## 关键名词

### 宿主机与来宾

**宿主机**是运行 Parallels 的 macOS。

**来宾**是 Parallels 中运行的 openEuler 虚拟机。

宿主机负责切换快照、部署文件、导出数据和分析结果。来宾负责实际 UI 负载、RTG 控制和原始事件采集。

### 基线快照

基线快照是已经验收的恢复点，包含：

- openEuler 系统；
- 两个内核镜像；
- Qt、Xvfb、编译器和 Python 环境；
- 冻结源码包；
- 实验依赖。

本轮使用三个快照：

| 快照 | 默认内核 | 用途 |
| --- | --- | --- |
| 基础快照 | stock | 实验结束后恢复环境 |
| Vanilla 快照 | `vanilla-kernel` | 运行 Vanilla |
| Frame RTG 快照 | `frame-rtg-kernel` | 运行 Frame RTG 和 Dependencies |

### 内核档位

| 内核档位 | 配置 |
| --- | --- |
| `vanilla-kernel` | WALT、RTG、Frame RTG 全部关闭 |
| `frame-rtg-kernel` | WALT + RTG + Frame RTG 开启 |

内核档位不是实验组。Frame RTG 和 Dependencies 使用同一个内核档位。

### 实验组

| 组 | 含义 |
| --- | --- |
| Vanilla | 不建立 RTG 组，不调用 RTG ioctl |
| Frame RTG | GUI 和 Render 加入 Frame RTG |
| Frame RTG + Dependencies | GUI、Render 和 `llvmpipe-1/2/3` 加入 Frame RTG |

Dependencies 不是另一套内核，它是在 Frame RTG 内核上扩大组成员。

### 槽

槽是一个预先排定的 UI 更新时间点。T6 使用 60 Hz：

```text
槽间隔 = 16.67 ms
```

T6 是突发 UI，每 60 个槽只有前 10 个槽需要更新：

```text
活动：槽 1～10
空闲：槽 11～60
活动：槽 61～70
```

3 秒正式采样窗口中共有 30 个活动槽。

### 请求与跳过

每个活动槽必须二选一：

```text
UPDATE_REQUEST
```

表示应用开始处理该槽，并生成 revision。

```text
UPDATE_SKIPPED
```

表示应用已经来不及开始该槽，不生成 revision。

因此每轮应满足：

```text
请求数 + 跳过数 = 30
```

### 软件提交

`FRAME_SUBMIT` 记录 Qt 软件提交点。实验不记录显示器真正呈现的时间。

一个请求可能：

```text
截止前提交  → 按时
截止后提交  → 晚交
没有提交    → 请求后未提交
```

### 截止时间与错过率

每个请求的截止时间为：

```text
deadline = planned_ns + 16.67 ms
```

主指标：

```text
frame_deadline_miss_rate
= (实际请求 - 按时提交) / 实际请求
```

跳过槽没有实际请求，因此不进入这个分母；跳过槽单列报告。按全部计划槽计算时，跳过会被算作没有按时完成。

### 独立启动

本轮每一次 trial 只运行一个实验组，并单独启动 VM。30 个 trial 对应 30 个不同 boot ID。

Frame RTG 和 Dependencies 来自不同 boot，只按 repetition 编号进行匹配，不声称共享同一 VM 会话。

## 三套配置

```mermaid
flowchart LR
    subgraph V["Vanilla"]
        VG["GUI"]
        VR["Render"]
        VC["不建立 RTG"]
        VG -.-> VC
        VR -.-> VC
    end

    subgraph F["Frame RTG"]
        FG["GUI"]
        FR["Render"]
        FM["Frame RTG 组"]
        FG --> FM
        FR --> FM
    end

    subgraph D["Frame RTG + Dependencies"]
        DG["GUI"]
        DR["Render"]
        DW["llvmpipe-1/2/3"]
        DM["Frame RTG 组"]
        DG --> DM
        DR --> DM
        DW --> DM
    end
```

| 条件 | 组成员 | 内核 | 用户态控制 |
| --- | --- | --- | --- |
| Vanilla | 无 | `vanilla-kernel` | 不发 RTG ioctl |
| Frame RTG | GUI、Render | `frame-rtg-kernel` | `enable`、`createGroup`、`addThread` |
| Dependencies | GUI、Render、`llvmpipe-1/2/3` | `frame-rtg-kernel` | 在 Frame RTG 基础上继续加 worker |

正式实验不发送逐帧提示。RTG ioctl 主要用于建立组、加入成员和最后销毁组。

## 实验架构

```mermaid
flowchart TB
    subgraph MAC["macOS 宿主机"]
        S["批次脚本"]
        R["原始批次目录"]
        A["外部校验与分析"]
        S --> R
        R --> A
    end

    subgraph VM["openEuler VM"]
        K["来宾内核"]
        U["来宾用户态"]
        K --> U
    end

    subgraph GUEST["单次 trial"]
        RUN["runner"]
        DEMO["frametune-demo"]
        BG["background"]
        OUT["run 目录"]
        RUN --> DEMO
        RUN --> BG
        DEMO --> OUT
        BG --> OUT
    end

    S -->|"snapshot-switch + start"| VM
    S -->|"SSH / SCP"| GUEST
    DEMO -->|"ioctl：仅两个 Frame RTG 组"| K
    OUT -->|"SCP"| R
```

更完整的模块和内核改动地图见 [架构说明](architecture.md)。

## 实验流程

```mermaid
sequenceDiagram
    participant H as macOS
    participant V as Parallels 快照
    participant K as 来宾内核
    participant U as 来宾用户态
    participant A as 宿主机分析器

    H->>V: 选择 Vanilla 或 Frame RTG 快照
    V->>K: 启动快照默认内核
    K->>U: 启动 openEuler
    H->>U: 部署 source + overlay
    U->>U: 编译 demo
    U->>U: 运行一个 arm
    U->>K: Frame RTG 两组发送 ioctl
    U->>U: 写出 app_events/background/lifecycle
    U-->>H: SCP 导出 trial
    H->>A: 校验、修订关联、指标计算
    A-->>H: summary/recheck
```

每个 repetition 的三组使用六种顺序循环：

| repetition | 顺序 |
| ---: | --- |
| 1 | Vanilla → Frame RTG → Dependencies |
| 2 | Vanilla → Dependencies → Frame RTG |
| 3 | Frame RTG → Vanilla → Dependencies |
| 4 | Frame RTG → Dependencies → Vanilla |
| 5 | Dependencies → Vanilla → Frame RTG |
| 6 | Dependencies → Frame RTG → Vanilla |
| 7～10 | 从前四种顺序继续 |

每组每次启动都重新从快照开始。每组 10 次启动，共 30 次。

## 结果

### 主结果

| 指标 | Vanilla | Frame RTG | Dependencies |
| --- | ---: | ---: | ---: |
| 截止错过率中位数 | 88.33% | 69.48% | **23.33%** |
| 计划到提交 p50 | 21.65 ms | 19.58 ms | **15.67 ms** |
| 计划到提交 p95 | 30.88 ms | 25.63 ms | **18.53 ms** |
| 按时帧数中位数 / 30 | 3.5 | 9 | **23** |
| 后台吞吐中位数 | 56,748 task/s | 57,279 task/s | 55,501 task/s |

```mermaid
xychart-beta
    title "截止错过率中位数（%）"
    x-axis ["Vanilla", "Frame RTG", "Dependencies"]
    y-axis "percent" 0 --> 100
    bar [88.33, 69.48, 23.33]
```

```mermaid
xychart-beta
    title "计划到提交 p95（ms）"
    x-axis ["Vanilla", "Frame RTG", "Dependencies"]
    y-axis "ms" 0 --> 35
    bar [30.88, 25.63, 18.53]
```

### 逐次启动结果

| repetition | Vanilla miss | Frame RTG miss | Deps miss | Vanilla p95 | Frame RTG p95 | Deps p95 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 90.00% | 76.67% | 13.33% | 23.80 ms | 27.93 ms | 17.92 ms |
| 2 | 80.00% | 50.00% | 23.33% | 30.27 ms | 24.91 ms | 17.44 ms |
| 3 | 76.67% | 86.67% | 53.33% | 27.21 ms | 23.55 ms | 20.77 ms |
| 4 | 90.00% | 93.33% | 23.33% | 26.10 ms | 38.80 ms | 18.81 ms |
| 5 | 86.67% | 68.97% | 33.33% | 35.91 ms | 47.27 ms | 18.20 ms |
| 6 | 96.67% | 56.67% | 43.33% | 47.80 ms | 25.37 ms | 19.54 ms |
| 7 | 66.67% | 70.00% | 20.00% | 26.00 ms | 25.75 ms | 19.85 ms |
| 8 | 96.67% | 36.67% | 53.33% | 32.57 ms | 30.86 ms | 20.35 ms |
| 9 | 93.33% | 83.33% | 23.33% | 31.50 ms | 25.51 ms | 18.26 ms |
| 10 | 86.21% | 43.33% | 13.33% | 54.37 ms | 22.39 ms | 17.52 ms |

## 稳定性

| 组 | miss 范围 | p95 范围 | 按时帧数范围 |
| --- | ---: | ---: | ---: |
| Vanilla | 66.67%～96.67% | 23.80～54.37 ms | 1～10 |
| Frame RTG | 36.67%～93.33% | 22.39～47.27 ms | 2～19 |
| Dependencies | 13.33%～53.33% | 17.44～20.77 ms | 14～26 |

Dependencies 的 p95 分布最窄，范围约 17.44～20.77 ms。Frame RTG 的启动间波动最大。

在 10 个 repetition 中：

- Frame RTG → Dependencies 的 miss 有 9 次改善、1 次退化；
- 提交 p95 有 10 次改善；
- 按时帧数有 9 次增加、1 次减少。

唯一一次 miss 反向出现在 repetition 8。该次 Dependencies 的 miss 比 Frame RTG 高 16.67 个百分点，但 p95 仍低约 10.51 ms。

## 匹配比较

三组来自独立 boot，下表只按 repetition 编号匹配，不表示同一次 VM 会话。

| 比较 | miss 中位差 | 改善/退化 | p95 中位差 | 改善/退化 |
| --- | ---: | ---: | ---: | ---: |
| Vanilla → Frame RTG | −15.52 pp | 7 / 3 | −2.69 ms | 7 / 3 |
| Vanilla → Dependencies | **−55.00 pp** | **10 / 0** | **−12.52 ms** | **10 / 0** |
| Frame RTG → Dependencies | **−34.48 pp** | **9 / 1** | **−7.36 ms** | **10 / 0** |

对 10 个匹配 repetition 做精确符号置换检验：

| 比较 | miss p | p95 p |
| --- | ---: | ---: |
| Vanilla → Frame RTG | 0.0293 | 0.3770 |
| Vanilla → Dependencies | 0.0020 | 0.0020 |
| Frame RTG → Dependencies | 0.0059 | 0.0020 |

这些 p 值只描述当前 10 个顺序匹配 repetition 的统计证据，不等同于跨机器或跨场景的普遍显著性。

对差值中位数做 bootstrap 重采样，95% 区间为：

| Frame RTG → Dependencies | 中位差 | 95% 区间 |
| --- | ---: | ---: |
| miss rate | −34.48 pp | −60.00 ～ −21.67 pp |
| 提交 p95 | −7.36 ms | −15.00 ～ −5.38 ms |
| 后台吞吐 | −1,480 task/s | −7,666 ～ +7,076 task/s |

后台吞吐中位差没有稳定方向。10 次启动中 6 次下降、4 次上升；当前数据不能证明 Dependencies 造成持续吞吐损失，也不能排除短时公平性或尾延迟代价。

## 与历史结果的关系

| 指标 | 历史配对批次 | 本独立启动批次 |
| --- | ---: | ---: |
| Vanilla miss | 95.00% | 88.33% |
| Frame RTG miss | 83.33% | 69.48% |
| Dependencies miss | 23.33% | **23.33%** |
| Frame RTG p95 | 26.76 ms | 25.63 ms |
| Dependencies p95 | 19.48 ms | **18.53 ms** |

历史批次中，Frame RTG 与 Dependencies 共享 boot。本批次三组全部独立启动。两批数据不能合并为一组样本，但可以对照结论方向。

Dependencies 的 miss 中位数完全保持在 23.33%，p95 略有下降。Vanilla 和 Frame RTG 的绝对结果变化较大，说明跨启动状态仍会改变对照组的绝对水平。

## 可以得出的结论

1. Dependencies 相对 Frame RTG 的收益方向稳定，主要是更多请求能在原截止前完成。
2. 提交 p95 的改善比 miss rate 更一致。
3. Dependencies 的 miss 和 p95 中位数优于 Vanilla 与 Frame RTG。
4. 本批次没有观察到稳定的后台平均吞吐损失。

## 不能得出的结论

1. 这不是屏幕实际掉帧率。实验只记录 Qt 软件提交。
2. 不能外推到真机 GPU、VBlank 或完整 OpenHarmony UI 栈。
3. 没有隔离“加入 RTG 组”和“成员获得 RT 调度优先级”的内部贡献。
4. 没有测量后台尾延迟、长期公平性或线程退出后的系统状态。
5. 10 个 repetition 没有完整执行两轮六种排列，运行位置没有完全平衡。
6. 本轮没有逐 trial 记录 macOS 宿主负载，绝对数值仍可能受宿主状态影响。

## 后续实验

优先补两项，而不是继续增加完全相同条件下的轮次：

1. 把 repetition 增加到 12 次，刚好完成两轮六种顺序，使三组在每个运行位置各出现 4 次。
2. 在每个 trial 前后记录宿主 load average、CPU idle、磁盘吞吐和内存压力。

如果要继续解释机制，再增加独立 boot 的调度 trace，并限制为短诊断批次，不与正式统计混合。

## 复现

完整流程：

```bash
bash tools/run_parallels_frame_rtg_deps.sh \
  frame-rtg-deps-independent-repro
```

短流程验证：

```bash
bash tools/run_parallels_frame_rtg_deps.sh \
  frame-rtg-deps-independent-smoke \
  --repetitions 1
```

离线复算：

```bash
python -m tools.analyze_frame_rtg_deps_recheck \
  results/frame-rtg-deps-independent-repro
```

## 证据边界

本报告固定的是当前 VM、Xvfb、Mesa llvmpipe、T6 突发 UI 和四路持续 CPU 竞争。实际项目集成前，还需要验证真机图形路径、真实 UI 负载、后台公平性和 presentation feedback。
