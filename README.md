# Agent Task Inbox

> **跨工具、跨项目的 AI 对话收件箱（Antigravity + Codex + WorkBuddy）**  
> 彻底把「点进去瞄了一眼（原生红点消失）」与「真正验收完结（手动 ✓）」解耦，支持 Antigravity 原生侧边栏 + 独立 macOS 悬浮小圆球常驻桌面。

---

## 为什么做这个？

当你同时开着 3~5 个项目、在 Antigravity / Codex / WorkBuddy 里并发跑一堆 Agent 任务时：
- 来回翻每个项目找哪个跑完了非常割裂；
- 不小心点进某个对话，原生小红点就消了，其实还没验收完，转头就忘；
- 忙完一天，不清楚自己今天问过哪些、哪些已解决、哪些还在等拍板。

**Agent Task Inbox** 引入类似 Superhuman / Linear Inbox 的**显式分诊（Triage）状态机**：

- **`🔐 need（等待授权 / 需介入）`** → **`⚡ 执行中`** → **`🔴 待看 / 需验收`** → **`📌 已看 · 需跟进`** → **`✅ 今日已完结`**
- 只要任意对话卡在等待你点「允许」或回答问题，立刻置顶进 **`need`** 并显示具体卡住的工具/命令；
- 桌面悬浮小圆球**默认折叠**：无需干预时显示**蓝色球**，一旦有 **`need`** 立刻变**橙色球**并在菜单栏亮起 `🔐`；
- 只要你没手动点 **`✓ 完结`**，任务永远留在「待看」里；
- 即使点了 **`✓ 完结`**，今天处理过的依然保留在「今日已完结」供随时复盘；
- 一旦已完结的对话有新追问或新产出，自动重新弹回 **`🔴 待看`**。

---

## 核心特性

- **三端统一聚合（自动探测，装了哪个接哪个）**：
  - **Antigravity**：只读融合 `~/.gemini/antigravity/conversation_summaries.db` + 生命周期 `hooks.json`（`SessionStart` / `PreInvocation` / `Stop`）实时追踪
  - **Codex**：只读融合 `~/.codex/state_5.sqlite` + `rollout-*.jsonl`，支持**面板内原地续聊**（调用 `codex exec resume` 直接写回原对话，回 Codex 项目下完全连贯！）
  - **WorkBuddy / WorkBuddy AI**：只读融合 `~/.workbuddy/workbuddy.db` + `projects/*/*.jsonl`，自动过滤后台定时巡检任务（`is_background_automation = 1`）
- **三种打开形态，共用同一份 SQLite 状态**：
  1. **原生 macOS 悬浮小圆球**：平时只留一颗贴边可拖拽的蓝色小圆球（带红色待看角标 + 绿色运行光环），点击展开悬浮板，切桌面/全屏也常驻，同时带顶部菜单栏数字角标。
  2. **Antigravity 原生 MCP App**：同时注册左侧导航栏 `global` 全屏视图 + 任意对话右侧 `+` 菜单 `aux_pane` 辅助栏。
  3. **对话内 `/inbox` 指令**：一键输出带 `conversation://<id>` 原生可点击直跳链接的 Markdown 清单。
- **展开直读结论 & 快捷定位**：
  - 点卡片直接展开最近提问、最新完整回复、工作区未提交 `git` 变动文件与内联备注框；
  - 支持一键打开项目目录、一键切回对应客户端并自动复制标题 / 纯会话 ID（悬浮板自动收起交还键盘焦点）。

---

## 一键安装

### 方式一：一行命令安装（推荐）

```bash
curl -fsSL https://raw.githubusercontent.com/zmotong/agent-task-inbox/main/install.sh | bash
```

### 方式二：克隆到本地安装

```bash
git clone https://github.com/zmotong/agent-task-inbox.git
cd agent-task-inbox
./install.sh
```

### 安装可选参数

| 参数 | 说明 |
| :--- | :--- |
| `--no-macos-app` | 跳过编译 macOS 悬浮小圆球（仅安装 Antigravity 插件与 Web 服务） |
| `--no-autostart` | 安装悬浮小圆球，但不配置登录开机自启（LaunchAgent） |
| `--no-codex` | 跳过向 `~/.codex/config.toml` 注册 MCP server 与 `/inbox` 技能 |
| `--python <path>` | 手动指定 Python 3.10+ 解释器路径 |

**环境要求**：
- Python `>= 3.10`（安装脚本会自动在插件内创建隔离 `.venv` 并安装 `mcp`，无需污染全局 Python）
- **无需 Node.js**（仓库已包含预构建单文件 `ui/dist/app.html`）
- 若启用 macOS 悬浮小圆球：需 Xcode Command Line Tools（`xcode-select --install` 提供 `swiftc`）

---

## 使用方式

| 入口 | 操作方式 |
| :--- | :--- |
| **macOS 悬浮小圆球** | 点击屏幕边缘蓝色圆球展开/收起；按住拖动吸附左右边缘；右键圆球或菜单栏图标管理置顶/退出；Spotlight 搜 `Task Inbox` 启动 |
| **Antigravity 左侧栏** | 点击左侧栏 `Task Inbox` 打开跨项目全屏看板 |
| **Antigravity 右侧辅栏** | 任意对话右上角 `+` → `Task Inbox`，边聊边勾待办，点 `↗ 直跳原对话` 发送可点直跳链接 |
| **对话快捷指令** | 在 Antigravity 或 Codex 中输入 `/inbox` |
| **独立浏览器模式** | 运行 `~/.gemini/config/plugins/task-inbox/.venv/bin/python3 ~/.gemini/config/plugins/task-inbox/server/http_server.py` 后访问 `http://127.0.0.1:18499/` |

---

## 三端能力与平台边界说明

| 能力 | Antigravity | Codex | WorkBuddy |
| :--- | :---: | :---: | :---: |
| 实时拉取对话 & 展开看最新结论 | ✅ | ✅ | ✅ |
| 独立「待看 / 跟进 / 今日已结」状态机 & 备注 | ✅ | ✅ | ✅ |
| 面板内直接原地续聊并写回原对话 | ⚠️ 桌面端未开放外部写入 API | ✅（`codex exec resume` 原生写回） | ⚠️ 无独立 CLI |
| 切回原对话定位 | 右侧辅栏支持 `conversation://` 一键直跳；悬浮球点击 `↗ 去 AGY` 自动复制标题并切前台（`Cmd+K → Cmd+V → 回车`） | 点击 `↗ 去 Codex` 自动复制纯会话 ID 并切前台，搜索框粘贴即精准唯一命中 | 点击 `↗ 去 WB` 自动复制标题并切前台 |

---

## 架构概览

```text
Antigravity DB + Hooks ──┐
Codex state_5.sqlite  ───┼──► server/store.py ◄──► ~/.gemini/antigravity/plugin_data/task-inbox/inbox.db
WorkBuddy workbuddy.db ──┘          │
                      ┌─────────────┴─────────────┐
                      ▼                           ▼
            server/mcp_server.py        server/http_server.py (127.0.0.1:18499)
           (Antigravity & Codex)                  │
            ui://task-inbox/app.html              ▼
                                        macos/TaskInboxFloat.app
                                      (Swift NSPanel + WKWebView)
```

- **完全本地运行**：零云端上报，所有原生数据库均以 SQLite `?mode=ro` 只读打开，独立写入自己的 `inbox.db`。

---

## 二次开发（修改 UI）

```bash
cd ui
npm install
npm run build   # 使用 esbuild 打包为自包含单文件 ui/dist/app.html 并做语法校验
```

修改 macOS 悬浮小圆球后重新编译：

```bash
./macos/build_app.sh
```

---

## 卸载

```bash
curl -fsSL https://raw.githubusercontent.com/zmotong/agent-task-inbox/main/uninstall.sh | bash
# 如需连同本地备注与状态 SQLite 一并删除：
curl -fsSL https://raw.githubusercontent.com/zmotong/agent-task-inbox/main/uninstall.sh | bash -s -- --purge-data
```

---

## License

MIT
