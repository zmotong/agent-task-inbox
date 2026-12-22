# Agent Task Inbox

> **跨工具、跨项目、可选跨机器联邦的 AI 对话收件箱（Antigravity + Codex + WorkBuddy）**  
> 彻底把「点进去瞄了一眼（原生红点消失）」与「真正验收完结（手动 ✓）」解耦，支持 Antigravity 原生侧边栏 + 独立 macOS 悬浮小圆球 + 可选 Tailscale 多机联邦（Mac 主控 + Windows 远端节点）。

---

## 单机 vs 多机：渐进式零入侵设计

- **单机用户（默认，零额外配置）**：直接一行命令安装，不配 `nodes.json` 时**完全隐藏**所有多机 UI 元素，与 `v2.2.0` 纯单机版体验完全一致。
- **多机联邦用户（按需启用）**：在另一台 Windows / Mac / Linux 上装好节点后，用 `peer_ctl.py add` 绑定 Tailscale 地址 + Token，主控端立刻浮现机器筛选条、跨机 `🔐 need` 授权预警和一键拉起 `Windows App` / `RustDesk`。
- **随时一键回退纯单机旧版 (`v2.2.0`)**：仓库永久保留了 `v2.2.0` Tag 与 `release/v2.2-standalone` 分支（见下方「版本回退」）。

---

## 核心特性

- **显式分诊状态机（不随原生红点消失）**：
  - **`🔐 need（等待授权 / 需介入）`** → **`⚡ 执行中`** → **`🔴 待看 / 需验收`** → **`📌 已看 · 需跟进`** → **`✅ 今日已完结`**
  - 任意对话卡在等待你点「允许」或回答问题，立刻置顶进 **`need`** 并显示具体卡住的工具/命令；
  - 桌面悬浮小圆球**默认折叠**：无需干预时显示**蓝色球**，一旦任意机器有 **`need`** 立刻变**橙色球**并在菜单栏亮起 `🔐`。
- **三端统一聚合（自动探测，装了哪个接哪个）**：
  - **Antigravity**：只读融合 `conversation_summaries.db` + 生命周期 `hooks.json`（`SessionStart` / `PreInvocation` / `PreToolUse` / `PostToolUse` / `Stop`）
  - **Codex**：只读融合 `~/.codex/state_5.sqlite` + `PermissionRequest` Hook，支持**面板内原地续聊**（`codex exec resume` 写回原对话）
  - **WorkBuddy / WorkBuddy AI**：只读融合 `workbuddy.db` + `projects/*/*.jsonl`，自动过滤后台定时任务与云端幽灵同步项
- **多机联邦（可选，通过 Tailscale 加密私网 + Bearer Token）**：
  - 主力机并行拉取远端节点（1.4s 超时，远端关机/断网 0 阻塞）；
  - **同账号防重**：两台电脑登录同一 Antigravity / WorkBuddy 账号也不会产生重复卡片；
  - **状态透明写回远端**：在主力机勾完结、写备注自动转发落盘到远端机器的 `inbox.db`；
  - **一键拉起远程桌面**：远端任务卡片自动复制标题/ID，优先拉起 **`Windows App`**，未安装时自动回退 **`RustDesk`**（详情抽屉同时提供两者的快捷切换）。

---

## 一键安装

### 1. 单机安装（macOS / Linux，默认开箱即用）

```bash
curl -fsSL https://raw.githubusercontent.com/zmotong/agent-task-inbox/main/install.sh | bash
```

**可选参数**：`--no-macos-app`（跳过悬浮球）、`--no-autostart`（不配开机自启）、`--no-codex`（跳过 Codex 配置）、`--python <path>`。

### 2. 接入 Windows 远端电脑（可选多机联邦）

**第 1 步：在 Windows PowerShell 中运行一行命令**（自动建 `.venv`、配 Antigravity Hooks、仅绑定 Tailscale 私网 IP + 生成随机 Token、注册开机静默计划任务）：

```powershell
irm https://raw.githubusercontent.com/zmotong/agent-task-inbox/main/install.ps1 | iex
```

**第 2 步：把 Windows 安装结束时打印的接入命令，复制到主力 Mac 终端回车即可**：

```bash
~/.gemini/config/plugins/task-inbox/.venv/bin/python3 \
  ~/.gemini/config/plugins/task-inbox/server/peer_ctl.py add \
  --id win --name "Windows" \
  --url "http://100.x.y.z:18499" \
  --token "<WINDOWS_TOKEN>" \
  --remote-apps "Windows App,RustDesk"
```

查看/移除远端节点：

```bash
# 查看在线状态与延迟
~/.gemini/config/plugins/task-inbox/.venv/bin/python3 \
  ~/.gemini/config/plugins/task-inbox/server/peer_ctl.py list

# 移除远端节点（立刻恢复纯单机界面）
~/.gemini/config/plugins/task-inbox/.venv/bin/python3 \
  ~/.gemini/config/plugins/task-inbox/server/peer_ctl.py remove --id win
```

---

## 版本回退（保留旧版单机方案）

如果只想使用纯单机历史版本 `v2.2.0`（不含联邦模块），一行命令即可切换回退，**本地 SQLite 备注与状态数据完全保留**：

```bash
TASK_INBOX_REF=v2.2.0 curl -fsSL https://raw.githubusercontent.com/zmotong/agent-task-inbox/v2.2.0/install.sh | bash
```

---

## 架构概览

```text
[主力 Mac]                                          [远端 Windows (Tailscale 100.x.y.z)]
  悬浮小圆球 (蓝/橙) / AGY 侧栏 / 手机 PWA
          │
          ▼
    server/store.py (联邦聚合 + 同账号去重)
     ├─ 读本机 AGY / Codex / WB
     └─ 并行 HTTP (Bearer Token, 1.4s 超时) ───────► server/http_server.py (:18499)
                                                        ├─ 读 Windows AGY / WB + Hooks
                                                        └─ 透明落盘状态到 Windows inbox.db
```

---

## 卸载

```bash
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/zmotong/agent-task-inbox/main/uninstall.sh | bash

# Windows PowerShell
irm https://raw.githubusercontent.com/zmotong/agent-task-inbox/main/uninstall.ps1 | iex
```

---

## License

MIT
