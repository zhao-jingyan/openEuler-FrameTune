# FrameTune 第一阶段路线

> 目的：让 setup 对比建立在干净、可追溯、可重复的实验基础上，得到可信结论。

## 主线

**验收可回滚的干净 VM → 冻结 setup、test bench 与 metrics → 跑稳 vanilla 基线 → 比较和调优 setup。**

按顺序过关；前一关没有证据，不进入下一关。

1. **VM 环境：**用固定安装介质重建客体，固定虚拟硬件；验收启动、网络、构建、显示和快照恢复；每次运行记录 VM/boot/kernel 身份。
2. **实验口径：**将五档 kernel setup、运行时 policy、三类 Phase A 场景、指标算法和统计方法写入版本化配置；配置、脚本和报告只认同一版本。
3. **基线与机制拆分：**先重复 Vanilla，再依次跑 WALT、RTG core、Frame RTG limit-off/on；每轮从同一 VM baseline 开始，失败轮隔离保留。
4. **分析与调优：**只在前三关通过后比较 setup；一次改变一个因素，同时看帧截止结果和后台吞吐代价。

## 本阶段交付

- VM 安装、硬件、快照、启动和运行身份说明：`docs/machine-state-plan.md`。
- 唯一 setup、bench、metric 与统计约定：`docs/experimental-protocol.md`。
- setup 启动期望值：`configs/boot-setup-manifest.json`。
- 单个 setup 的 fail-closed 可重复执行入口：`tools/run_phase_a_setup.py`。

当前 VM 的实机状态与尚未通过的验收项记在 `docs/machine-state-plan.md`。未安装完成、无快照、setup 校验失败时，不产生正式矩阵数据。
