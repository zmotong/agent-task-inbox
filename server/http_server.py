#!/usr/bin/env python3
"""Localhost / Tailscale HTTP bridge serving Task Inbox UI & federated peer API."""

from __future__ import annotations

import argparse
import hmac
import json
import os
import platform
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SERVER_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SERVER_DIR.parent
sys.path.insert(0, str(SERVER_DIR))

from store import TaskInboxStore, load_nodes_config

DEFAULT_PORT = int(os.environ.get("TASK_INBOX_PORT", "18499"))
DEFAULT_HOST = os.environ.get("TASK_INBOX_HOST", "127.0.0.1")

_store: TaskInboxStore | None = None
_auth_token: str = ""
_data_dir: str = ""


def get_store() -> TaskInboxStore:
    global _store
    if _store is None:
        _store = TaskInboxStore(_data_dir or None)
    return _store


def get_expected_token() -> str:
    if _auth_token:
        return _auth_token
    env_tok = os.environ.get("TASK_INBOX_AUTH_TOKEN", "").strip()
    if env_tok:
        return env_tok
    return str(load_nodes_config(_data_dir or None).get("auth_token") or "").strip()


def dispatch_tool(name: str, args: dict[str, Any], from_peer: bool = False) -> Any:
    s = get_store()
    if name == "app_list_tasks":
        return s.list_tasks(
            range_filter=args.get("range_filter") or "today",
            project_filter=args.get("project_filter") or "",
            state_filter=args.get("state_filter") or "all",
            source_filter=args.get("source_filter") or "all",
            node_filter=args.get("node_filter") or "all",
            query=args.get("query") or "",
            include_muted=bool(args.get("include_muted", False)),
            local_only=bool(args.get("local_only", False)) or from_peer,
        )
    if name == "app_update_task":
        return s.update_task(
            conversation_id=args.get("conversation_id", ""),
            triage_state=args.get("triage_state"),
            note=args.get("note"),
            starred=args.get("starred"),
            title_override=args.get("title_override"),
            node_id="" if from_peer else str(args.get("node_id") or ""),
        )
    if name == "app_bulk_mark_done":
        return s.bulk_mark_done(args.get("conversation_ids") or [])
    if name == "app_get_task_detail":
        return s.get_task_detail(
            args.get("conversation_id", ""),
            node_id="" if from_peer else str(args.get("node_id") or ""),
        )
    if name == "app_open_project":
        return s.open_project(args.get("workspace_path", ""))
    if name == "app_focus_app":
        return s.focus_app(
            source=args.get("source", "antigravity"),
            title=args.get("title", ""),
            conversation_id=args.get("conversation_id", ""),
        )
    if name == "app_focus_remote":
        return s.focus_remote(
            node_id=args.get("node_id", ""),
            source=args.get("source", "antigravity"),
            title=args.get("title", ""),
            conversation_id=args.get("conversation_id", ""),
            preferred_app=args.get("preferred_app", ""),
        )
    if name == "app_reply_codex":
        return s.start_codex_reply(
            conversation_id=args.get("conversation_id", ""),
            prompt=args.get("prompt", ""),
            node_id="" if from_peer else str(args.get("node_id") or ""),
        )
    raise ValueError(f"Unknown tool: {name}")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _is_loopback_client(self) -> bool:
        ip = str(self.client_address[0] or "")
        return ip in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _check_auth(self) -> bool:
        expected = get_expected_token()
        # Allow local floating bubble / local browser on 127.0.0.1 without token friction
        # unless the caller explicitly identifies as a peer request
        is_peer_req = self.headers.get("X-Task-Inbox-Peer") == "1"
        if self._is_loopback_client() and not is_peer_req:
            return True
        if not expected:
            # Fail-closed for any non-loopback caller if no auth token is configured
            return self._is_loopback_client()
        auth_header = self.headers.get("Authorization") or ""
        if not auth_header.startswith("Bearer "):
            return False
        supplied = auth_header[7:].strip()
        return hmac.compare_digest(supplied, expected)

    def _send_json(self, code: int, obj: Any) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path.startswith("/api/health"):
            if not self._check_auth():
                self._send_json(401, {"ok": False, "error": "Unauthorized"})
                return
            cfg = load_nodes_config(_data_dir or None)
            self._send_json(
                200,
                {
                    "ok": True,
                    "node_name": cfg["self_name"],
                    "platform": platform.system(),
                    "version": "3.0.0",
                },
            )
            return

        if self.path == "/" or self.path.startswith("/?"):
            if not self._is_loopback_client() and not self._check_auth():
                self._send_json(401, {"ok": False, "error": "Unauthorized"})
                return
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
            if not self._check_auth():
                self._send_json(401, {"ok": False, "error": "Unauthorized"})
                return
            try:
                from_peer = self.headers.get("X-Task-Inbox-Peer") == "1"
                data = get_store().list_tasks(range_filter="today", local_only=from_peer)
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
        if not self._check_auth():
            self._send_json(401, {"ok": False, "error": "Unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            req = json.loads(body)
            name = str(req.get("name") or "")
            args = req.get("arguments") or {}
            from_peer = self.headers.get("X-Task-Inbox-Peer") == "1"
            res = dispatch_tool(name, args, from_peer=from_peer)
            self._send_json(200, res)
        except Exception as e:
            self._send_json(500, {"ok": False, "error": str(e)})


def main() -> None:
    parser = argparse.ArgumentParser(description="Task Inbox Local / Federated HTTP Server")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Bind address (default 127.0.0.1; use Tailscale IP for remote node)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--data_dir", default="")
    parser.add_argument("--token", default="", help="Bearer auth token required for non-loopback peer callers")
    args, _ = parser.parse_known_args()

    global _store, _auth_token, _data_dir
    _data_dir = args.data_dir or ""
    if _data_dir:
        os.environ["PLUGIN_DATA"] = _data_dir
    _auth_token = args.token or ""
    _store = TaskInboxStore(_data_dir or None)

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
