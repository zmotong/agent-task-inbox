#!/usr/bin/env python3
"""Localhost HTTP bridge serving Task Inbox UI & API for the standalone macOS floating window."""

from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SERVER_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SERVER_DIR.parent
sys.path.insert(0, str(SERVER_DIR))

from store import TaskInboxStore

DEFAULT_PORT = int(os.environ.get("TASK_INBOX_PORT", "18499"))
_store: TaskInboxStore | None = None


def get_store() -> TaskInboxStore:
    global _store
    if _store is None:
        _store = TaskInboxStore()
    return _store


def dispatch_tool(name: str, args: dict[str, Any]) -> Any:
    s = get_store()
    if name == "app_list_tasks":
        return s.list_tasks(
            range_filter=args.get("range_filter") or "today",
            project_filter=args.get("project_filter") or "",
            state_filter=args.get("state_filter") or "all",
            source_filter=args.get("source_filter") or "all",
            query=args.get("query") or "",
            include_muted=bool(args.get("include_muted", False)),
        )
    if name == "app_update_task":
        return s.update_task(
            conversation_id=args.get("conversation_id", ""),
            triage_state=args.get("triage_state"),
            note=args.get("note"),
            starred=args.get("starred"),
            title_override=args.get("title_override"),
        )
    if name == "app_bulk_mark_done":
        return s.bulk_mark_done(args.get("conversation_ids") or [])
    if name == "app_get_task_detail":
        return s.get_task_detail(args.get("conversation_id", ""))
    if name == "app_open_project":
        return s.open_project(args.get("workspace_path", ""))
    if name == "app_focus_app":
        return s.focus_app(
            source=args.get("source", "antigravity"),
            title=args.get("title", ""),
            conversation_id=args.get("conversation_id", ""),
        )
    if name == "app_reply_codex":
        return s.start_codex_reply(
            conversation_id=args.get("conversation_id", ""),
            prompt=args.get("prompt", ""),
        )
    raise ValueError(f"Unknown tool: {name}")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return  # Keep stdout/stderr quiet

    def _send_json(self, code: int, obj: Any) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/" or self.path.startswith("/?"):
            html_path = PLUGIN_ROOT / "ui" / "dist" / "app.html"
            if not html_path.is_file():
                self.send_error(404, "app.html not built")
                return
            raw = html_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
            return

        if self.path.startswith("/api/badge"):
            try:
                data = get_store().list_tasks(range_filter="today")
                c = data["counts"]
                self._send_json(
                    200,
                    {
                        "need": c["need"],
                        "pending": c["pending_total"],
                        "running": c["running"],
                        "follow_up": c["follow_up"],
                        "done": c["done"],
                    },
                )
            except Exception as e:
                self._send_json(500, {"error": str(e)})
            return

        self.send_error(404, "Not found")

    def do_POST(self) -> None:
        if self.path != "/api/tool":
            self.send_error(404, "Not found")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            req = json.loads(body)
            name = str(req.get("name") or "")
            args = req.get("arguments") or {}
            res = dispatch_tool(name, args)
            self._send_json(200, res)
        except Exception as e:
            self._send_json(500, {"ok": False, "error": str(e)})


def main() -> None:
    parser = argparse.ArgumentParser(description="Task Inbox Local HTTP Server")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--data_dir", default="")
    args, _ = parser.parse_known_args()
    if args.data_dir:
        os.environ["PLUGIN_DATA"] = args.data_dir
    global _store
    _store = TaskInboxStore(args.data_dir or None)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
