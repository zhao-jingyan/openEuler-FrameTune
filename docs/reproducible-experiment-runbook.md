# 可重复、clean 的实验执行流程

本文把实验拆成四个不可混淆的阶段：源码冻结、内核冻结、VM 启动冻结、用户态矩阵运行。每一阶段都产生可检查的证据；任何检查失败都停止，不在半成品上继续追加数据。

## 1. Clean 的定义

实验 VM 的无状态回滚方案见 [实验机器无状态方案](machine-state-plan.md)。正式矩阵
只能从经过验收的黄金快照启动；当前 VM 上的历史 kernel 和 GRUB 入口不能自动被视为
canonical setup。

一次正式实验必须同时满足：

1. 源码来自一个 clean Git revision。源码包由 `tools/make-experiment-bundle.py` 生成，不能直接把工作区目录复制到 VM。
2. 内核来自一个明确的 setup 配置。启动后必须同时记录 `uname -r`、`/boot/config-$(uname -r)` 的摘要和 setup ID。
3. demo、配置文件和 Python 代码来自同一个源码包。它们的 SHA-256 写入结果目录的 `manifest.json`。
4. 每个结果目录只创建一次。目录存在时程序直接退出，不覆盖、不续跑、不把新旧轮次混在一起。
5. 每个正式条件先通过 1 轮 smoke，再运行完整重复次数。smoke 结果不能并入正式统计。
6. `manifest.json` 状态为 `completed`，且所有子场景都有 `comparison.json` 和完整的运行目录；`failed` 或 `running` 只能作为故障记录，不能进入汇总。

注意：VM 目前没有 `.git`，因此 VM 端不能靠 `git rev-parse` 证明来源。必须使用源码包的摘要；matrix 仍会记录本地 Git 信息，但在 VM 上以 `git_available: false` 为正常情况。

## 2. 阶段 A：冻结源码

先在宿主机完成实验相关改动，并单独提交。不要把其他工作区改动混进实验包：

```bash
git status --short
git diff --check
git log -1 --oneline
```

工作区必须 clean 后才能生成源码包：

```bash
python3 tools/make-experiment-bundle.py \
  --revision HEAD \
  --output-dir artifacts/experiment-bundles
```

工具会拒绝 dirty tree、拒绝覆盖已有归档，并生成：

- `frametune-experiment-<revision>.tar.gz`：由 `git archive` 产生的源码包；
- `frametune-experiment-<revision>.json`：revision、归档文件名和 SHA-256。

同一个 revision 的归档使用 `gzip -n`，不把生成时间写进压缩头，便于重建和核对。

## 3. 阶段 B：部署到 VM 并冻结内核

上传归档后解压到新的、带 revision 的目录。不要复用上一次实验目录：

```bash
scp -i "$VM_KEY" \
  artifacts/experiment-bundles/frametune-experiment-<revision>.tar.gz \
  "frametune@$VM_IP:/home/frametune/"

ssh -i "$VM_KEY" "frametune@$VM_IP" \
  'mkdir /home/frametune/src-<revision> && \
   tar -xzf /home/frametune/frametune-experiment-<revision>.tar.gz \
       -C /home/frametune/src-<revision> --strip-components=1'
```

在内核源码目录执行干净构建。`Sx` 的配置必须来自协议和
[`configs/boot-setup-manifest.json`](../configs/boot-setup-manifest.json)，不允许在
`.config` 上手工临时改一个选项后继续跑：

```bash
cd /home/frametune/openeuler-kernel-rtg
make mrproper
cp /home/frametune/configs/<setup-id>.config .config
make olddefconfig
sha256sum .config > /home/frametune/kernel-<setup-id>.config.sha256
make -j4 Image modules
```

安装后必须保留 stock kernel 作为恢复入口。每个 setup 的安装记录至少包含：

```bash
uname -r
sha256sum /boot/config-"$(uname -r)"
grep -E 'CONFIG_SCHED_(WALT|RTG|RTG_FRAME|RTG_RT_THREAD_LIMIT)=' \
  /boot/config-"$(uname -r)"
```

如果内核启动失败，先回到 stock，再修复 GRUB；不要在无法确认内核身份时开始实验。
GRUB 选择只使用 manifest 中的完整 title，不使用数字 index。GRUB 自定义 entry 必须
包含 boot 分区、root UUID 和 `--unrestricted`，具体恢复流程见
[VM 环境与登录恢复流程](environment-setup.md)。

## 4. 阶段 C：VM 登录和运行前检查

每次重启后动态读取 IP，不使用历史固定地址：

```bash
VM_IP=$(prlctl list -i --vm-name openEuler-FrameTune \
  | awk '/IP Addresses/ {print $3; exit}')
VM_USER=frametune
VM_KEY="$HOME/.ssh/frametune_vm_20261210_ed25519"

ssh -o BatchMode=yes -o PreferredAuthentications=publickey \
  -o IdentitiesOnly=yes -i "$VM_KEY" "$VM_USER@$VM_IP" \
  'hostname; whoami; uname -r; ip -br addr'
```

在 VM 内确认源码、demo、配置和显示服务来自同一份输入：

```bash
cd /home/frametune/src-<revision>
sha256sum configs/e1-heavy.json build/root/demo/frametune-demo
test -x build/root/demo/frametune-demo
test -e /tmp/.X11-unix/X99 || \
  (Xvfb :99 -screen 0 1024x768x24 -nolisten tcp \
    >/tmp/frametune-xvfb.log 2>&1 &)
test -e /tmp/.X11-unix/X99
export DISPLAY=:99
export QT_QPA_PLATFORM=xcb
```

运行前还要清理旧的用户态残留：确认没有上一次的 demo、background worker 或 collector 进程；确认本轮结果目录不存在。不要删除历史结果，改用新的日期和 setup 名称：

```bash
pgrep -af 'frametune-demo|runner|frametune-background' || true
test ! -e /home/frametune/frametune-results/phase-a-S2-20261212
```

## 5. 阶段 D：先 smoke，再正式矩阵

### 5.1 Smoke

每个 setup、scene、policy 先单独跑 1 轮，输出目录带 `smoke` 后缀：

```bash
python3 -m experiments.mechanism.matrix \
  --config configs/e1-heavy.json \
  --output /home/frametune/frametune-results/phase-a-S2-smoke-20261212 \
  --demo-bin build/root/demo/frametune-demo \
  --setup-id S2-rtg-core \
  --phase-id phase-a \
  --foreground-id F2-steady-heavy \
  --scenario no-background \
  --repetitions 1 \
  --conditions default
```

smoke 必须检查：`manifest.json` 已生成、`config.json` 中的 `setup_id`、`policy_id`、`scene_id` 正确，运行状态为 `completed`，并且帧事件和后台结果能被校验器接受。smoke 不作为正式结果。

### 5.2 Phase A 正式矩阵

Phase A 固定 `F2-steady-heavy`，先跑最有信息量的三类后台场景：无后台、4 worker 持续竞争、2 worker 同步 burst。S0、S1、S2 只跑 `default`；S3、S4 跑 `default controlled`。

```bash
# S0/S1/S2
python3 -m experiments.mechanism.matrix \
  --config configs/e1-heavy.json \
  --output /home/frametune/frametune-results/phase-a-<setup>-<date> \
  --demo-bin build/root/demo/frametune-demo \
  --setup-id <setup-id> \
  --phase-id phase-a \
  --foreground-id F2-steady-heavy \
  --scenario no-background \
  --scenario continuous-4 \
  --scenario burst-sync \
  --repetitions 9 \
  --conditions default

# S3/S4
python3 -m experiments.mechanism.matrix \
  --config configs/e1-heavy.json \
  --output /home/frametune/frametune-results/phase-a-<setup>-<date> \
  --demo-bin build/root/demo/frametune-demo \
  --setup-id <setup-id> \
  --phase-id phase-a \
  --foreground-id F2-steady-heavy \
  --scenario no-background \
  --scenario continuous-4 \
  --scenario burst-sync \
  --repetitions 9 \
  --conditions default controlled
```

`matrix.py` 会在第一个子场景启动前写入 `manifest.json`，记录源码 Git 状态、宿主 kernel、Python、DISPLAY、配置摘要、demo 摘要、setup、scene、policy、重复次数和条件顺序。奇数轮按命令行顺序运行，偶数轮反转条件顺序，避免固定的系统漂移总是落在同一条件上。

输出目录存在时直接失败；如果中途失败，保留 `manifest.json` 的 `failed` 状态和已完成的子目录，另起新目录重跑，不续写旧目录。

## 6. 结果验收和提交

正式结果只在以下条件全部满足后进入汇总：

```bash
python3 -m experiments.mechanism.report \
  --vanilla <S0>/matrix.json \
  --modified <setup>/matrix.json \
  --output <summary>/frame-tables.md

git diff --check
git status --short
```

每完成一个 setup 或一个结果文档，就立即精确暂存本轮文件并提交。不要使用 `git add -A`，不要把 VM 临时文件、smoke 结果和其他工作区改动混入提交。提交信息使用中文 Conventional Commit，例如：

```text
test(实验): 记录 S2 RTG core 阶段A结果
```

## 7. 当前实验的迁移动作

现有的 `phase-a-S0`、`phase-a-S3`、`phase-a-S4` 是历史结果，保留用于比较，但它们是在本 runbook 完全落地前运行的，不能假设已经包含 `manifest.json`。从 S2 开始按本文流程执行；如果需要重跑 S0/S3/S4，也使用新的结果目录，不覆盖旧记录。

## 8. 本轮遇到的环境阻碍与处理

2026-12-12 重建 S3 clean kernel 时发现，旧的 debug-on S3 kernel 与新的 debug-off
kernel 使用了相同的 `CONFIG_LOCALVERSION`，所以 `make install` 复用了同名的
`/boot/config-6.6.0-framertg-limitoff+`。内核镜像内嵌配置已经是 debug-off，但
boot 分区上的 config 文件仍显示 `CONFIG_SCHED_RTG_DEBUG=y`，不能直接作为启动证据。

处理步骤：

1. 用 `scripts/extract-ikconfig` 检查实际安装的 kernel image，确认镜像内嵌配置中
   没有 `CONFIG_SCHED_RTG_DEBUG`。
2. 将本次构建目录中的 `.config` 显式复制到对应的 `/boot/config-$(make -s
   kernelrelease)`，并核对两个文件 SHA-256 相同。
3. 以后如果同一个 VM 上存在相同 release 的旧 kernel，必须在安装后同时检查 kernel
   image、`/boot/config-*` 和 `uname -r`；更稳妥的做法是为不同实验构建使用唯一的
   `CONFIG_LOCALVERSION`，避免 boot 文件互相覆盖。

同一次重启后 Xvfb 也不会自动恢复。正式实验前必须重新执行：

```bash
test -e /tmp/.X11-unix/X99 || \
  (Xvfb :99 -screen 0 1024x768x24 -nolisten tcp \
    >/tmp/frametune-xvfb.log 2>&1 &)
test -e /tmp/.X11-unix/X99
```

这两类问题都属于“运行前阻断条件”：不能用未确认的 boot config 或缺失的 DISPLAY
继续采集正式数据。
