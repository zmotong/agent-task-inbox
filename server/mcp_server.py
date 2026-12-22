#!/usr/bin/env python3
"""MCP App server for Antigravity + Codex Task Inbox (global sidebar + aux_pane)."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

SERVER_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SERVER_DIR.parent
sys.path.insert(0, str(SERVER_DIR))

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

from store import TaskInboxStore

APP_URI = "ui://task-inbox/app.html"

PANE_META = {
    "ui": {"resourceUri": APP_URI},
    "com.google.antigravity/ui": {
        "entrypoints": [
            {"type": "aux_pane", "title": "Task Inbox"},
            {"type": "global", "title": "Task Inbox"},
        ]
    },
}

APP_ONLY_META = {"ui": {"visibility": ["app"]}}

_store: TaskInboxStore | None = None


def get_store() -> TaskInboxStore:
    global _store
    if _store is None:
        _store = TaskInboxStore()
    return _store


def load_app_html() -> str:
    override = os.environ.get("TASK_INBOX_APP_HTML")
    html_path = Path(override) if override else (PLUGIN_ROOT / "ui" / "dist" / "app.html")
    if html_path.is_file():
        return html_path.read_text(encoding="utf-8")
    return (
        "<!doctype html><html><body style='font-family:sans-serif;padding:24px'>"
        "<h3>Task Inbox UI bundle not found</h3>"
        f"<p>Expected: {html_path}</p></body></html>"
    )


def format_markdown_brief(data: dict[str, Any]) -> str:
    counts = data["counts"]
    src_counts = data.get("source_counts", {})
    fed = bool(data.get("federation_enabled"))
    items = data["items"]
    nodes_hdr = ""
    if fed:
        nodes_st = data.get("nodes_status") or []
        nodes_hdr = " | 节点: " + ", ".join(
            f"{n['name']}({'在线' if n.get('online') else '离线'})" for n in nodes_st
        )
    lines = [
        f"## Task Inbox ({data['range']} · AGY {src_counts.get('antigravity', 0)} / Codex {src_counts.get('codex', 0)} / WB {src_counts.get('workbuddy', 0)}{nodes_hdr})",
        f"- **🔐 need**: {counts.get('need', 0)}  |  **待看**: {counts['pending_total']}  |  **执行中**: {counts['running']}  |  **需跟进**: {counts['follow_up']}  |  **已完结**: {counts['done']}",
        "",
    ]

    groups = [
        ("need", "🔐 need（等待授权 / 需介入）"),
        ("running", "⚡ 执行中"),
        ("needs_review", "🔴 待看"),
        ("follow_up", "📌 已看 · 需跟进"),
        ("done", "✅ 今日已完结"),
    ]
    for state_key, heading in groups:
        grp = [x for x in items if x["effective_state"] == state_key]
        if not grp:
            continue
        lines.append(f"### {heading} ({len(grp)})")
        for x in grp[:25]:
            star = "★ " if x["starred"] else ""
            dirty = f" · `{x['git_dirty_count']}改动`" if x["git_dirty_count"] > 0 else ""
            need_txt = f" · **🔐 {x['need_reason']}**" if x.get("need_reason") else ""
            note = f" — _{x['note']}_" if x["note"] else ""
            node_tag = f"[{x['node_name']}]" if fed and x.get("node_name") else ""
            tag = f"{node_tag}[{x['source_label']}]"
            if x["source"] == "antigravity" and not x.get("is_remote"):
                label = f"{tag} [{x['project_name']} · {x['title']}](conversation://{x['conversation_id']})"
            elif x["source"] == "codex":
                label = f"{tag} **{x['project_name']} · {x['title']}** (`{x['conversation_id']}`)"
            else:
                label = f"{tag} **{x['project_name']} · {x['title']}**"
            lines.append(f"- {star}{label} ({x['last_activity_display']}{dirty}){need_txt}{note}")
        lines.append("")

    if len(items) == 0:
        lines.append("_当前筛选条件下没有对话。_")

    return "\n".join(lines).strip()


mcp = FastMCP("task_inbox")


@mcp.resource(
    APP_URI,
    name="Task Inbox App",
    description="Interactive cross-project Antigravity + Codex conversation triage inbox UI",
    mime_type="text/html;profile=mcp-app",
    meta={"ui": {"prefersBorder": False}},
)
def task_inbox_app_html() -> str:
    return load_app_html()


@mcp.tool(
    name="open_task_inbox",
    title="Task Inbox",
    description=(
        "Open the cross-project Task Inbox UI (Antigravity + Codex + WorkBuddy, optional multi-machine federation) "
        "and return a clickable Markdown summary of need, running, pending-review, follow-up, and done conversations."
    ),
    meta=PANE_META,
)
def open_task_inbox(
    range_filter: str = "today",
    project_filter: str = "",
    state_filter: str = "all",
    source_filter: str = "all",
    node_filter: str = "all",
    query: str = "",
) -> CallToolResult:
    data = get_store().list_tasks(
        range_filter=range_filter or "today",
        project_filter=project_filter or "",
        state_filter=state_filter or "all",
        source_filter=source_filter or "all",
        node_filter=node_filter or "all",
        query=query or "",
    )
    summary_md = format_markdown_brief(data)
    return CallToolResult(
        content=[TextContent(type="text", text=summary_md)],
        structuredContent=data,
    )


@mcp.tool(
    name="mark_task_status",
    title="Update task triage status",
    description=(
        "Update a conversation's triage state ('needs_review', 'follow_up', 'done', 'muted'), "
        "optional follow-up note, or starred flag (supports remote node_id)."
    ),
)
def mark_task_status(
    conversation_id: str,
    triage_state: str | None = None,
    note: str | None = None,
    starred: bool | None = None,
    node_id: str = "",
) -> dict[str, Any]:
    return get_store().update_task(
        conversation_id=conversation_id,
        triage_state=triage_state,
        note=note,
        starred=starred,
        node_id=node_id,
    )


@mcp.tool(name="app_list_tasks", meta=APP_ONLY_META)
def app_list_tasks(
    range_filter: str = "today",
    project_filter: str = "",
    state_filter: str = "all",
    source_filter: str = "all",
    node_filter: str = "all",
    query: str = "",
    include_muted: bool = False,
) -> dict[str, Any]:
    return get_store().list_tasks(
        range_filter=range_filter or "today",
        project_filter=project_filter or "",
        state_filter=state_filter or "all",
        source_filter=source_filter or "all",
        node_filter=node_filter or "all",
        query=query or "",
        include_muted=bool(include_muted),
    )


@mcp.tool(name="app_update_task", meta=APP_ONLY_META)
def app_update_task(
    conversation_id: str,
    triage_state: str | None = None,
    note: str | None = None,
    starred: bool | None = None,
    title_override: str | None = None,
    node_id: str = "",
) -> dict[str, Any]:
    return get_store().update_task(
        conversation_id=conversation_id,
        triage_state=triage_state,
        note=note,
        starred=starred,
        title_override=title_override,
        node_id=node_id,
    )


@mcp.tool(name="app_bulk_mark_done", meta=APP_ONLY_META)
def app_bulk_mark_done(conversation_ids: list[Any]) -> dict[str, Any]:
    return get_store().bulk_mark_done(conversation_ids)


@mcp.tool(name="app_get_task_detail", meta=APP_ONLY_META)
def app_get_task_detail(conversation_id: str, node_id: str = "") -> dict[str, Any]:
    return get_store().get_task_detail(conversation_id, node_id=node_id)


@mcp.tool(name="app_open_project", meta=APP_ONLY_META)
def app_open_project(workspace_path: str) -> dict[str, Any]:
    return get_store().open_project(workspace_path)


@mcp.tool(name="app_focus_app", meta=APP_ONLY_META)
def app_focus_app(source: str, title: str = "", conversation_id: str = "") -> dict[str, Any]:
    return get_store().focus_app(source=source, title=title, conversation_id=conversation_id)


@mcp.tool(name="app_focus_remote", meta=APP_ONLY_META)
def app_focus_remote(
    node_id: str,
    source: str = "antigravity",
    title: str = "",
    conversation_id: str = "",
    preferred_app: str = "",
) -> dict[str, Any]:
    return get_store().focus_remote(
        node_id=node_id,
        source=source,
        title=title,
        conversation_id=conversation_id,
        preferred_app=preferred_app,
    )


@mcp.tool(name="app_reply_codex", meta=APP_ONLY_META)
def app_reply_codex(conversation_id: str, prompt: str, node_id: str = "") -> dict[str, Any]:
    return get_store().start_codex_reply(conversation_id=conversation_id, prompt=prompt, node_id=node_id)


def main() -> None:
    parser = argparse.ArgumentParser(description="Task Inbox MCP App Server")
    parser.add_argument("--data_dir", default="", help="Persistent data directory for SQLite DB")
    args, _ = parser.parse_known_args()
    if args.data_dir:
        os.environ["PLUGIN_DATA"] = args.data_dir
    global _store
    _store = TaskInboxStore(args.data_dir or None)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
