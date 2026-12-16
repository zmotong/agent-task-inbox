---
name: inbox
description: 打开跨项目 Task Inbox 看板，并在当前对话输出带 conversation:// 可点击直跳链接的今日任务清单（执行中、待看、需跟进、今日已完结）。
---

# Task Inbox

当用户触发 `/inbox` 或询问今天有哪些待看/进行中/已完成的跨项目对话时：

1. 调用 `task-inbox_task_inbox` MCP 服务器的 `open_task_inbox` 工具（默认 `range_filter="today"`；若用户指定范围如近3天/7天/全部或特定项目，传入对应参数）。
2. 直接把工具返回的可点击 Markdown 清单（保留 `[项目名 · 标题](conversation://<id>)` 链接）简洁呈现给用户，方便一键点击跳转。
3. 若用户要求标记某个对话为「已完结」「需跟进」「待看」或添加备注，调用 `mark_task_status` 工具完成更新。
