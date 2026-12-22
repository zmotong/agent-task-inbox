#!/usr/bin/env python3
"""Core SQLite store merging Antigravity + Codex + WorkBuddy conversations, triage state, and Codex inline resume."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

APP_DATA_DIR = Path.home() / ".gemini" / "antigravity"
SUMMARIES_DB_PATH = APP_DATA_DIR / "conversation_summaries.db"
BRAIN_DIR = APP_DATA_DIR / "brain"

CODEX_DIR = Path.home() / ".codex"
CODEX_STATE_DB_PATH = CODEX_DIR / "state_5.sqlite"

WORKBUDDY_DIRS: list[tuple[Path, str]] = [
    (Path.home() / ".workbuddy", "WorkBuddy"),
    (Path.home() / ".workbuddy-ai", "WorkBuddy AI"),
]

VALID_TRIAGE_STATES = {"needs_review", "follow_up", "done", "muted"}

# Tools that commonly trigger user approval prompts in Antigravity / Codex
APPROVAL_SENSITIVE_TOOLS = {
    "run_command",
    "write_file",
    "edit_file",
    "call_mcp_tool",
    "Bash",
    "shell",
    "exec_command",
    "apply_patch",
    "write_stdin",
}

CONFIRM_QUESTION_TOOLS = {
    "ask_question",
    "request_user_input",
    "AskUserQuestion",
}

PENDING_TOOL_NEED_DELAY_SEC = int(os.environ.get("TASK_INBOX_NEED_DELAY_SEC", "12"))
PEER_TIMEOUT_SEC = float(os.environ.get("TASK_INBOX_PEER_TIMEOUT", "2.5"))
LOCAL_NODE_ID = "local"
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get_nodes_config_path(data_dir: str | None = None) -> Path:
    return get_data_dir(data_dir) / "nodes.json"


def load_nodes_config(data_dir: str | None = None) -> dict[str, Any]:
    default_self = "Mac" if platform.system() == "Darwin" else ("Win" if platform.system() == "Windows" else platform.node().split(".")[0] or "Local")
    cfg_path = get_nodes_config_path(data_dir)
    if not cfg_path.is_file():
        return {"self_name": default_self, "auth_token": "", "peers": []}
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            return {"self_name": default_self, "auth_token": "", "peers": []}
        peers = raw.get("peers") if isinstance(raw.get("peers"), list) else []
        clean_peers = [p for p in peers if isinstance(p, dict) and p.get("id") and p.get("url")]
        return {
            "self_name": str(raw.get("self_name") or default_self),
            "auth_token": str(raw.get("auth_token") or ""),
            "peers": clean_peers,
        }
    except Exception:
        return {"self_name": default_self, "auth_token": "", "peers": []}


def call_peer_api(peer: dict[str, Any], name: str, arguments: dict[str, Any], timeout: float = PEER_TIMEOUT_SEC) -> dict[str, Any]:
    base_url = str(peer.get("url") or "").rstrip("/")
    token = str(peer.get("token") or "")
    body = json.dumps({"name": name, "arguments": arguments}, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Task-Inbox-Peer": "1",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{base_url}/api/tool", data=body, headers=headers, method="POST")
    with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def find_codex_bin() -> str | None:
    override = os.environ.get("TASK_INBOX_CODEX_BIN", "").strip()
    if override and os.path.isfile(override):
        return override
    found = shutil.which("codex")
    if found:
        return found
    candidates = [
        Path.home() / ".local" / "bin" / "codex",
        Path("/opt/homebrew/bin/codex"),
        Path("/usr/local/bin/codex"),
        Path("/Applications/Codex.app/Contents/Resources/codex-cli/bin/codex"),
        Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"),
    ]
    for p in candidates:
        if p.is_file():
            return str(p)
    return None

_ACTIVE_JOBS_LOCK = threading.Lock()
_ACTIVE_CONVS: set[str] = set()


def get_data_dir(explicit_dir: str | None = None) -> Path:
    base = explicit_dir or os.environ.get("PLUGIN_DATA") or str(APP_DATA_DIR / "plugin_data" / "task-inbox")
    p = Path(base)
    p.mkdir(parents=True, exist_ok=True)
    return p


def get_db_path(data_dir: str | None = None) -> Path:
    return get_data_dir(data_dir) / "inbox.db"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_dt(val: str | int | float | None) -> datetime | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        ts = float(val)
        if ts <= 0:
            return None
        if ts > 1e12:
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=timezone.utc)

    s = str(val).strip()
    if not s or s.startswith("0001-01-01"):
        return None
    if s.isdigit():
        return parse_dt(int(s))
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        m = re.match(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$", s)
        if not m:
            return None
        date_part, time_part, frac, tz_part = m.groups()
        frac = (frac or "0")[:6].ljust(6, "0")
        tz_part = tz_part or "+00:00"
        if tz_part == "Z":
            tz_part = "+00:00"
        elif len(tz_part) == 5:
            tz_part = tz_part[:3] + ":" + tz_part[3:]
        try:
            return datetime.fromisoformat(f"{date_part}T{time_part}.{frac}{tz_part}").astimezone(timezone.utc)
        except ValueError:
            return None


def dt_to_iso(dt: datetime | None) -> str:
    if not dt:
        return ""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def local_today_start_utc() -> datetime:
    local_now = datetime.now().astimezone()
    local_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    return local_start.astimezone(timezone.utc)


def format_local_time(dt: datetime | None) -> dict[str, str]:
    if not dt:
        return {"display": "", "relative": "", "date": ""}
    local_tz = datetime.now().astimezone().tzinfo
    local_dt = dt.astimezone(local_tz)
    now_local = datetime.now(local_tz)
    delta = now_local - local_dt
    secs = int(delta.total_seconds())
    if secs < 60:
        rel = "刚刚"
    elif secs < 3600:
        rel = f"{secs // 60}分钟前"
    elif secs < 86400:
        rel = f"{secs // 3600}小时前"
    else:
        rel = f"{secs // 86400}天前"

    if local_dt.date() == now_local.date():
        disp = local_dt.strftime("%H:%M")
    elif local_dt.date() == (now_local.date() - timedelta(days=1)):
        disp = "昨天 " + local_dt.strftime("%H:%M")
    else:
        disp = local_dt.strftime("%m-%d %H:%M")
    return {
        "display": disp,
        "relative": rel,
        "date": local_dt.strftime("%Y-%m-%d"),
    }


def extract_project_from_uris(workspace_uris_raw: str | list[str] | None) -> tuple[str, str]:
    """Return (project_name, primary_path). Handles both POSIX and Windows paths/file URIs."""
    uris: list[str] = []
    if isinstance(workspace_uris_raw, list):
        uris = [str(x) for x in workspace_uris_raw if x]
    elif isinstance(workspace_uris_raw, str) and workspace_uris_raw.strip():
        s = workspace_uris_raw.strip()
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    uris = [str(x) for x in parsed if x]
            except json.JSONDecodeError:
                uris = [s]
        else:
            uris = [s]

    if not uris:
        return ("通用对话", "")

    first = uris[0]
    if first.startswith("file://"):
        parsed_url = urlparse(first)
        path_str = unquote(parsed_url.path)
        # On Windows, file:///C:/Users/... produces leading '/C:/Users/...'
        if re.match(r"^/[A-Za-z]:[\\/]", path_str):
            path_str = path_str[1:]
    else:
        path_str = unquote(first)

    path_str = path_str.rstrip("/\\")
    if not path_str:
        return ("通用对话", "")

    # Treat home directories (POSIX or Windows C:\Users\<name>) as generic workspace
    home_norm = str(Path.home()).replace("\\", "/").rstrip("/").lower()
    norm = path_str.replace("\\", "/").rstrip("/")
    if norm.lower() == home_norm or re.match(r"^[A-Za-z]:/Users/[^/]+$", norm, flags=re.IGNORECASE):
        return ("通用对话", path_str)

    # Split on both '/' and '\' so Windows paths parse cleanly even when rendered on macOS
    parts = [p for p in re.split(r"[\\/]+", path_str) if p]
    name = parts[-1] if parts else path_str
    return (name, path_str)


def check_git_dirty(workspace_path: str, timeout_sec: float = 0.4) -> tuple[int, list[str]]:
    if not workspace_path or not os.path.isdir(workspace_path):
        return (-1, [])
    try:
        res = subprocess.run(
            ["git", "-C", workspace_path, "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        if res.returncode != 0:
            return (-1, [])
        lines = [ln for ln in res.stdout.splitlines() if ln.strip()]
        return (len(lines), lines[:15])
    except Exception:
        return (-1, [])


def clean_user_prompt(text: str | None) -> str:
    if not text:
        return ""
    s = str(text)
    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", s, flags=re.DOTALL)
    if m:
        s = m.group(1)
    s = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", s, flags=re.DOTALL)
    s = re.sub(r"<USER_SETTINGS_CHANGE>.*?</USER_SETTINGS_CHANGE>", "", s, flags=re.DOTALL)
    # Strip Codex injected file mention boilerplate when extracting title/preview
    s = re.sub(r"^# Files (?:mentioned|pasted) by the user:\s*", "", s, flags=re.IGNORECASE)
    return s.strip()


def clean_codex_title(name: str | None, title: str | None, preview: str | None, first_msg: str | None, tid: str) -> str:
    if name and str(name).strip():
        return str(name).strip()
    for cand in (title, first_msg, preview):
        cleaned = clean_user_prompt(cand)
        if cleaned:
            first_line = next((ln.strip().lstrip("#").strip() for ln in cleaned.splitlines() if ln.strip()), "")
            if first_line:
                return first_line[:80]
    return f"Codex {tid[:8]}"


def read_transcript_tail(conversation_id: str, transcript_path: str | None = None, max_bytes: int = 262144) -> dict[str, Any]:
    """Read tail of Antigravity transcript.jsonl."""
    p = Path(transcript_path) if transcript_path else (BRAIN_DIR / conversation_id / ".system_generated" / "logs" / "transcript.jsonl")
    if not p.is_file():
        return {"user_prompts": [], "last_assistant": "", "model": "", "transcript_exists": False}

    try:
        size = p.stat().st_size
        with p.open("rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()
            raw_lines = f.read().decode("utf-8", errors="replace").splitlines()
    except Exception:
        return {"user_prompts": [], "last_assistant": "", "model": "", "transcript_exists": False}

    user_prompts: list[dict[str, str]] = []
    last_assistant = ""
    last_assistant_time = ""
    model = ""

    for line in raw_lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        step_type = obj.get("type", "")
        content = obj.get("content", "")
        created_at = obj.get("created_at", "")
        if step_type == "USER_INPUT" and obj.get("source") == "USER_EXPLICIT":
            cleaned = clean_user_prompt(content)
            if cleaned:
                user_prompts.append({"text": cleaned[:800], "created_at": created_at})
        elif step_type == "PLANNER_RESPONSE":
            if obj.get("model"):
                model = str(obj["model"])
            if content and str(content).strip():
                last_assistant = str(content).strip()
                last_assistant_time = created_at

    return {
        "user_prompts": user_prompts[-4:],
        "last_assistant": last_assistant[:4000],
        "last_assistant_time": last_assistant_time,
        "model": model,
        "transcript_exists": True,
    }


def _extract_codex_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                t = item.get("text") or item.get("input_text") or item.get("output_text")
                if t:
                    parts.append(str(t))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts).strip()
    return ""


def read_codex_rollout_tail(rollout_path: str | None, max_bytes: int = 393216) -> dict[str, Any]:
    """Read tail of Codex rollout-*.jsonl to extract recent user prompts & latest assistant message."""
    if not rollout_path:
        return {"user_prompts": [], "last_assistant": "", "model": "", "transcript_exists": False}
    p = Path(rollout_path)
    if not p.is_file():
        return {"user_prompts": [], "last_assistant": "", "model": "", "transcript_exists": False}

    try:
        size = p.stat().st_size
        with p.open("rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()
            raw_lines = f.read().decode("utf-8", errors="replace").splitlines()
    except Exception:
        return {"user_prompts": [], "last_assistant": "", "model": "", "transcript_exists": False}

    user_prompts: list[dict[str, str]] = []
    last_assistant = ""
    model = ""

    for line in raw_lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue

        top_type = obj.get("type", "")
        ts = str(obj.get("timestamp") or "")
        payload = obj.get("payload")
        if not isinstance(payload, dict):
            continue

        if top_type == "token_usage_record" and payload.get("model"):
            model = str(payload["model"])
        elif top_type == "turn_context" and payload.get("model"):
            model = str(payload["model"])
        elif top_type == "event_msg":
            ptype = payload.get("type")
            if ptype == "task_complete" and payload.get("last_agent_message"):
                last_assistant = str(payload["last_agent_message"]).strip()
            elif ptype == "user_message" and payload.get("message"):
                cleaned = clean_user_prompt(str(payload["message"]))
                if cleaned:
                    user_prompts.append({"text": cleaned[:800], "created_at": ts})
        elif top_type == "response_item" and payload.get("type") == "message":
            role = payload.get("role")
            txt = _extract_codex_content_text(payload.get("content"))
            if not txt:
                continue
            if role == "user":
                # Skip system/developer injected instructions
                if not txt.startswith("<environment_context>") and not txt.startswith("# AGENTS.md"):
                    cleaned = clean_user_prompt(txt)
                    if cleaned and (not user_prompts or user_prompts[-1]["text"] != cleaned[:800]):
                        user_prompts.append({"text": cleaned[:800], "created_at": ts})
            elif role == "assistant":
                last_assistant = txt

    return {
        "user_prompts": user_prompts[-4:],
        "last_assistant": last_assistant[:4000],
        "model": model,
        "transcript_exists": True,
    }


def _find_workbuddy_jsonl(wb_dir: Path, session_id: str) -> Path | None:
    proj_root = wb_dir / "projects"
    if not proj_root.is_dir():
        return None
    for p in proj_root.glob(f"*/{session_id}.jsonl"):
        if p.is_file():
            return p
    return None


def read_workbuddy_jsonl_tail(wb_dir: Path | None, session_id: str, max_bytes: int = 262144) -> dict[str, Any]:
    """Read tail of WorkBuddy projects/*/<session_id>.jsonl."""
    p: Path | None = None
    if wb_dir:
        p = _find_workbuddy_jsonl(wb_dir, session_id)
    if p is None:
        for candidate_dir, _ in WORKBUDDY_DIRS:
            p = _find_workbuddy_jsonl(candidate_dir, session_id)
            if p:
                break
    if not p or not p.is_file():
        return {"user_prompts": [], "last_assistant": "", "model": "", "transcript_exists": False}

    try:
        size = p.stat().st_size
        with p.open("rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()
            raw_lines = f.read().decode("utf-8", errors="replace").splitlines()
    except Exception:
        return {"user_prompts": [], "last_assistant": "", "model": "", "transcript_exists": False}

    user_prompts: list[dict[str, str]] = []
    last_assistant = ""

    for line in raw_lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("type") != "message":
            continue
        role = obj.get("role")
        txt = _extract_codex_content_text(obj.get("content"))
        if not txt:
            continue
        # Strip WorkBuddy XML wrappers
        txt = re.sub(r"<(?:system-reminder|environment_context|user_info|cb_summary)\b[^>]*>.*?</(?:system-reminder|environment_context|user_info|cb_summary)>", "", txt, flags=re.DOTALL)
        txt = re.sub(r"</?user_query>", "", txt).strip()
        if not txt:
            continue
        ts = str(obj.get("timestamp") or "")
        if role == "user":
            user_prompts.append({"text": txt[:800], "created_at": ts})
        elif role == "assistant":
            last_assistant = txt

    return {
        "user_prompts": user_prompts[-4:],
        "last_assistant": last_assistant[:4000],
        "model": "",
        "transcript_exists": True,
    }


def _extract_tool_detail(tool_name: str, args: Any) -> str:
    if isinstance(args, str):
        return args.strip().replace("\n", " ")[:160]
    if not isinstance(args, dict):
        return ""
    for key in ("CommandLine", "command", "cmd", "Path", "path", "file_path", "ToolName", "ServerName", "Prompt", "question"):
        val = args.get(key)
        if val:
            return str(val).strip().replace("\n", " ")[:160]
    if isinstance(args.get("questions"), list) and args["questions"]:
        q0 = args["questions"][0]
        if isinstance(q0, dict) and q0.get("question"):
            return str(q0["question"]).strip().replace("\n", " ")[:160]
    return ""


def check_workbuddy_pending_tool(wb_dir: Path | None, session_id: str, max_bytes: int = 16384) -> tuple[str, int] | None:
    """Heuristic: check if WorkBuddy jsonl ends with an unpaired function_call waiting for result.
    Returns (tool_name, elapsed_seconds) or None.
    """
    p: Path | None = None
    if wb_dir:
        p = _find_workbuddy_jsonl(wb_dir, session_id)
    if p is None:
        return None
    try:
        size = p.stat().st_size
        with p.open("rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
                f.readline()
            raw_lines = f.read().decode("utf-8", errors="replace").splitlines()
    except Exception:
        return None

    open_calls: dict[str, tuple[str, datetime | None]] = {}
    for line in raw_lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        otype = obj.get("type")
        if otype == "function_call":
            cid = str(obj.get("callId") or obj.get("id") or "")
            name = str(obj.get("name") or "tool")
            ts = parse_dt(obj.get("timestamp"))
            if cid:
                open_calls[cid] = (name, ts)
        elif otype == "function_call_result":
            cid = str(obj.get("callId") or "")
            open_calls.pop(cid, None)
        elif otype == "message" and obj.get("role") == "assistant":
            open_calls.clear()

    if not open_calls:
        return None
    # Take the most recent open call
    tool_name, ts = list(open_calls.values())[-1]
    if not ts:
        return None
    elapsed = int((utc_now() - ts).total_seconds())
    if 15 <= elapsed <= 1800:
        return (tool_name, elapsed)
    return None


def copy_to_clipboard(text: str) -> bool:
    env = os.environ.copy()
    env["LANG"] = "en_US.UTF-8"
    env["LC_ALL"] = "en_US.UTF-8"
    sys_name = platform.system()
    if sys_name == "Windows":
        try:
            subprocess.run(["clip"], input=text.encode("utf-16le"), timeout=2.0, check=False)
            return True
        except Exception:
            return False
    cmds: list[list[str]] = []
    if sys_name == "Darwin":
        cmds.append(["pbcopy"])
    else:
        for cand in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
            if shutil.which(cand[0]):
                cmds.append(cand)
    for cmd in cmds:
        try:
            subprocess.run(cmd, input=text.encode("utf-8"), env=env, timeout=2.0, check=False)
            return True
        except Exception:
            continue
    return False


class TaskInboxStore:
    def __init__(self, data_dir: str | None = None):
        self.data_dir = get_data_dir(data_dir)
        self.db_path = self.data_dir / "inbox.db"
        self._init_db()

    def _get_nodes_cfg(self) -> dict[str, Any]:
        return load_nodes_config(str(self.data_dir))

    def _find_peer(self, node_id: str | None) -> dict[str, Any] | None:
        nid = (node_id or "").strip()
        if not nid or nid == LOCAL_NODE_ID:
            return None
        for p in self._get_nodes_cfg().get("peers", []):
            if str(p.get("id")) == nid:
                return p
        return None

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=3000;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS task_triage (
                    conversation_id TEXT PRIMARY KEY,
                    triage_state TEXT NOT NULL DEFAULT 'needs_review',
                    reviewed_modified_at TEXT NOT NULL DEFAULT '',
                    reviewed_at TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    starred INTEGER NOT NULL DEFAULT 0,
                    title_override TEXT NOT NULL DEFAULT '',
                    project_name TEXT NOT NULL DEFAULT '',
                    workspace_path TEXT NOT NULL DEFAULT '',
                    last_user_prompt TEXT NOT NULL DEFAULT '',
                    last_assistant_summary TEXT NOT NULL DEFAULT '',
                    last_termination_reason TEXT NOT NULL DEFAULT '',
                    git_dirty_count INTEGER NOT NULL DEFAULT -1,
                    hook_status TEXT NOT NULL DEFAULT '',
                    hook_updated_at TEXT NOT NULL DEFAULT '',
                    transcript_path TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'antigravity'
                );
                """
            )
            # Safe migration for existing DB created by earlier versions
            cols = {r[1] for r in conn.execute("PRAGMA table_info(task_triage)").fetchall()}
            migrations = [
                ("source", "TEXT NOT NULL DEFAULT 'antigravity'"),
                ("pending_tool_id", "TEXT NOT NULL DEFAULT ''"),
                ("pending_tool_name", "TEXT NOT NULL DEFAULT ''"),
                ("pending_tool_detail", "TEXT NOT NULL DEFAULT ''"),
                ("pending_tool_at", "TEXT NOT NULL DEFAULT ''"),
                ("approval_state", "TEXT NOT NULL DEFAULT ''"),
            ]
            for col_name, col_def in migrations:
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE task_triage ADD COLUMN {col_name} {col_def};")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS task_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS reply_jobs (
                    job_id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    status TEXT NOT NULL,
                    output TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL DEFAULT ''
                );
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_task_events_conv ON task_events(conversation_id);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_task_events_created ON task_events(created_at);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_reply_jobs_conv ON reply_jobs(conversation_id);")

    def _is_agy_subagent_or_killed(self, conv_id: str) -> bool:
        if not SUMMARIES_DB_PATH.is_file():
            return False
        try:
            uri = f"file:{SUMMARIES_DB_PATH.as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=1.0)
            row = conn.execute(
                """
                SELECT nesting_depth, parent_conversation_id, killed
                FROM conversation_summaries
                WHERE conversation_id = ?
                """,
                (conv_id,),
            ).fetchone()
            if row:
                depth, parent_id, killed = row[0], row[1], row[2]
                if (depth and int(depth) > 0) or (parent_id and str(parent_id).strip()) or bool(killed):
                    conn.close()
                    return True
            par = conn.execute(
                "SELECT 1 FROM conversation_parents WHERE conversation_id = ? LIMIT 1",
                (conv_id,),
            ).fetchone()
            conn.close()
            return par is not None
        except Exception:
            return False

    def _read_agy_excluded_ids(self) -> set[str]:
        """Return all Antigravity subagent / child / killed conversation IDs so they never leak from task_triage."""
        if not SUMMARIES_DB_PATH.is_file():
            return set()
        excluded: set[str] = set()
        try:
            uri = f"file:{SUMMARIES_DB_PATH.as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=2.0)
            for (cid,) in conn.execute(
                """
                SELECT conversation_id FROM conversation_summaries
                WHERE nesting_depth > 0
                   OR (parent_conversation_id IS NOT NULL AND parent_conversation_id != '')
                   OR killed = 1
                """
            ).fetchall():
                excluded.add(str(cid))
            try:
                for (cid,) in conn.execute("SELECT conversation_id FROM conversation_parents").fetchall():
                    excluded.add(str(cid))
            except Exception:
                pass
            conn.close()
        except Exception:
            return excluded
        return excluded

    def _is_codex_internal_thread(self, thread_id: str) -> bool:
        if not CODEX_STATE_DB_PATH.is_file():
            return False
        try:
            uri = f"file:{CODEX_STATE_DB_PATH.as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=1.0)
            row = conn.execute(
                """
                SELECT archived, attached_thread_parent_id, source, thread_source
                FROM threads
                WHERE id = ?
                """,
                (thread_id,),
            ).fetchone()
            if row:
                archived, parent_id, src, tsrc = row[0], row[1], str(row[2] or ""), str(row[3] or "")
                if (
                    bool(archived)
                    or bool(str(parent_id or "").strip())
                    or src.startswith('{"subagent"')
                    or (tsrc and tsrc != "user")
                ):
                    conn.close()
                    return True
            try:
                edge = conn.execute(
                    "SELECT 1 FROM thread_spawn_edges WHERE child_thread_id = ? LIMIT 1",
                    (thread_id,),
                ).fetchone()
                if edge is not None:
                    conn.close()
                    return True
            except Exception:
                pass
            conn.close()
            return False
        except Exception:
            return False

    def _read_codex_excluded_ids(self) -> set[str]:
        """Return archived, guardian review, subagent, or spawned child thread IDs from Codex DB."""
        if not CODEX_STATE_DB_PATH.is_file():
            return set()
        excluded: set[str] = set()
        try:
            uri = f"file:{CODEX_STATE_DB_PATH.as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=2.0)
            for (cid,) in conn.execute(
                """
                SELECT id FROM threads
                WHERE archived = 1
                   OR (attached_thread_parent_id IS NOT NULL AND attached_thread_parent_id != '')
                   OR (source IS NOT NULL AND source LIKE '{"subagent"%')
                   OR (thread_source IS NOT NULL AND thread_source != '' AND thread_source != 'user')
                """
            ).fetchall():
                excluded.add(str(cid))
            try:
                for (cid,) in conn.execute("SELECT child_thread_id FROM thread_spawn_edges").fetchall():
                    excluded.add(str(cid))
            except Exception:
                pass
            conn.close()
        except Exception:
            return excluded
        return excluded

    def purge_subagent_rows(self) -> int:
        """Delete stale subagent/killed rows previously written into task_triage by hooks."""
        excluded = self._read_agy_excluded_ids() | self._read_codex_excluded_ids()
        if not excluded:
            return 0
        removed = 0
        with self._connect() as conn:
            existing_ids = [str(r[0]) for r in conn.execute("SELECT conversation_id FROM task_triage").fetchall()]
            to_delete = [cid for cid in existing_ids if cid in excluded]
            for cid in to_delete:
                conn.execute("DELETE FROM task_triage WHERE conversation_id = ?", (cid,))
                conn.execute("DELETE FROM task_events WHERE conversation_id = ?", (cid,))
                removed += 1
        return removed

    def record_hook_event(self, payload: dict[str, Any]) -> None:
        # Support both Antigravity (camelCase) and Codex (snake_case) hook payloads
        is_codex_hook = ("session_id" in payload or "thread_id" in payload or "hook_event_name" in payload) and "conversationId" not in payload
        source = "codex" if is_codex_hook else "antigravity"

        conv_id = str(
            payload.get("conversationId")
            or payload.get("session_id")
            or payload.get("thread_id")
            or ""
        ).strip()
        if not conv_id:
            return

        # Never create standalone inbox cards for internal subagents / guardian reviews
        if not is_codex_hook:
            root_conv_id = str(payload.get("rootConversationId") or "").strip()
            if root_conv_id and root_conv_id != conv_id:
                return
            if self._is_agy_subagent_or_killed(conv_id):
                return
        else:
            if self._is_codex_internal_thread(conv_id):
                return

        event_name = str(
            payload.get("hookEventName")
            or payload.get("hook_event_name")
            or ""
        ).strip()

        workspace_paths = payload.get("workspacePaths") or []
        if not workspace_paths and payload.get("cwd"):
            workspace_paths = [payload["cwd"]]
        project_name, workspace_path = extract_project_from_uris(workspace_paths)
        last_user_input = clean_user_prompt(payload.get("lastUserInput") or payload.get("prompt") or "")
        transcript_path = str(payload.get("transcriptPath") or payload.get("transcript_path") or "")
        now_iso = utc_now_iso()

        # Fast-path tool approval / pending tracking (no git status, no transcript read)
        if event_name in ("PermissionRequest", "PreToolUse", "PostToolUse"):
            tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
            tool_id = str(tool_call.get("id") or payload.get("tool_use_id") or "")
            tool_name = str(tool_call.get("name") or payload.get("tool_name") or payload.get("tool") or "")
            tool_args = tool_call.get("args") if tool_call else (payload.get("tool_input") or payload.get("input") or payload.get("command") or {})
            tool_detail = _extract_tool_detail(tool_name, tool_args)

            clear_pending = event_name == "PostToolUse"
            approval_state = ""
            if event_name == "PermissionRequest":
                approval_state = "confirmed_need"
                tool_name = tool_name or "Permission"
            elif event_name == "PreToolUse":
                is_daemon = isinstance(tool_args, dict) and bool(tool_args.get("IsDaemon"))
                if tool_name in CONFIRM_QUESTION_TOOLS:
                    approval_state = "confirmed_need"
                elif not is_daemon and (
                    tool_name in APPROVAL_SENSITIVE_TOOLS
                    or tool_name.startswith("browser_")
                    or tool_name.startswith("mcp__")
                ):
                    approval_state = "tool_pending"
                else:
                    # Non-approval fast tool: clear stale pending marker
                    clear_pending = True

            with self._connect() as conn:
                existing = conn.execute(
                    "SELECT conversation_id FROM task_triage WHERE conversation_id = ?",
                    (conv_id,),
                ).fetchone()
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO task_triage (
                            conversation_id, triage_state, project_name, workspace_path,
                            last_user_prompt, hook_status, hook_updated_at, transcript_path,
                            created_at, source, pending_tool_id, pending_tool_name,
                            pending_tool_detail, pending_tool_at, approval_state
                        ) VALUES (?, 'needs_review', ?, ?, ?, 'running', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            conv_id,
                            project_name,
                            workspace_path,
                            last_user_input[:500],
                            now_iso,
                            transcript_path,
                            now_iso,
                            source,
                            "" if clear_pending else tool_id,
                            "" if clear_pending else tool_name,
                            "" if clear_pending else tool_detail,
                            "" if clear_pending else now_iso,
                            "" if clear_pending else approval_state,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE task_triage SET
                            project_name = CASE WHEN ? != '' AND ? != '通用对话' THEN ? ELSE project_name END,
                            workspace_path = CASE WHEN ? != '' THEN ? ELSE workspace_path END,
                            hook_status = 'running',
                            hook_updated_at = ?,
                            pending_tool_id = ?,
                            pending_tool_name = ?,
                            pending_tool_detail = ?,
                            pending_tool_at = ?,
                            approval_state = ?
                        WHERE conversation_id = ?
                        """,
                        (
                            project_name, project_name, project_name,
                            workspace_path, workspace_path,
                            now_iso,
                            "" if clear_pending else tool_id,
                            "" if clear_pending else tool_name,
                            "" if clear_pending else tool_detail,
                            "" if clear_pending else now_iso,
                            "" if clear_pending else approval_state,
                            conv_id,
                        ),
                    )
            return

        hook_status = ""
        termination_reason = ""
        summary = ""
        git_dirty = -1
        new_triage_state: str | None = None

        if event_name in ("SessionStart", "PreInvocation"):
            hook_status = "running"
        elif event_name == "Stop":
            termination_reason = str(payload.get("terminationReason") or payload.get("stop_reason") or "")
            fully_idle = payload.get("fullyIdle", True)
            if not fully_idle:
                hook_status = "running"
            elif termination_reason == "ERROR":
                hook_status = "error"
                new_triage_state = "needs_review"
            else:
                hook_status = "idle"
                new_triage_state = "needs_review"

            if source == "antigravity":
                tail = read_transcript_tail(conv_id, transcript_path or None, max_bytes=98304)
                if tail["last_assistant"]:
                    summary = tail["last_assistant"][:400]
                if not last_user_input and tail["user_prompts"]:
                    last_user_input = tail["user_prompts"][-1]["text"][:400]
            if workspace_path:
                git_dirty, _ = check_git_dirty(workspace_path, timeout_sec=0.35)

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM task_triage WHERE conversation_id = ?",
                (conv_id,),
            ).fetchone()

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO task_triage (
                        conversation_id, triage_state, project_name, workspace_path,
                        last_user_prompt, last_assistant_summary, last_termination_reason,
                        git_dirty_count, hook_status, hook_updated_at, transcript_path, created_at, source,
                        pending_tool_id, pending_tool_name, pending_tool_detail, pending_tool_at, approval_state
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '', '', '')
                    """,
                    (
                        conv_id,
                        new_triage_state or "needs_review",
                        project_name,
                        workspace_path,
                        last_user_input[:500],
                        summary,
                        termination_reason,
                        git_dirty,
                        hook_status,
                        now_iso,
                        transcript_path,
                        now_iso,
                        source,
                    ),
                )
            else:
                triage_state = existing["triage_state"]
                if new_triage_state and triage_state != "muted":
                    if triage_state == "done":
                        triage_state = "needs_review"

                conn.execute(
                    """
                    UPDATE task_triage SET
                        triage_state = ?,
                        project_name = CASE WHEN ? != '' AND ? != '通用对话' THEN ? ELSE project_name END,
                        workspace_path = CASE WHEN ? != '' THEN ? ELSE workspace_path END,
                        last_user_prompt = CASE WHEN ? != '' THEN ? ELSE last_user_prompt END,
                        last_assistant_summary = CASE WHEN ? != '' THEN ? ELSE last_assistant_summary END,
                        last_termination_reason = CASE WHEN ? IN ('SessionStart', 'PreInvocation') THEN '' WHEN ? != '' THEN ? ELSE last_termination_reason END,
                        git_dirty_count = CASE WHEN ? >= 0 THEN ? ELSE git_dirty_count END,
                        hook_status = CASE WHEN ? != '' THEN ? ELSE hook_status END,
                        hook_updated_at = ?,
                        transcript_path = CASE WHEN ? != '' THEN ? ELSE transcript_path END,
                        pending_tool_id = '',
                        pending_tool_name = '',
                        pending_tool_detail = '',
                        pending_tool_at = '',
                        approval_state = ''
                    WHERE conversation_id = ?
                    """,
                    (
                        triage_state,
                        project_name, project_name, project_name,
                        workspace_path, workspace_path,
                        last_user_input[:500], last_user_input[:500],
                        summary, summary,
                        event_name, termination_reason, termination_reason,
                        git_dirty, git_dirty,
                        hook_status, hook_status,
                        now_iso,
                        transcript_path, transcript_path,
                        conv_id,
                    ),
                )

            conn.execute(
                "INSERT INTO task_events (conversation_id, event_type, detail, created_at) VALUES (?, ?, ?, ?)",
                (conv_id, event_name or "hook", termination_reason or hook_status, now_iso),
            )

    def _read_agy_summaries(self, limit: int = 200) -> dict[str, dict[str, Any]]:
        if not SUMMARIES_DB_PATH.is_file():
            return {}
        try:
            uri = f"file:{SUMMARIES_DB_PATH.as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=2.0)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT
                    conversation_id, title, preview, step_count,
                    last_modified_time, workspace_uris, status,
                    parent_conversation_id, nesting_depth,
                    not_fully_idle, killed, last_user_input_time
                FROM conversation_summaries
                WHERE nesting_depth = 0
                  AND (parent_conversation_id IS NULL OR parent_conversation_id = '')
                  AND (killed = 0 OR killed IS NULL)
                ORDER BY last_modified_time DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            conn.close()
        except Exception:
            return {}

        result: dict[str, dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            d["_source"] = "antigravity"
            result[str(r["conversation_id"])] = d
        return result

    def _read_codex_threads(self, limit: int = 180) -> dict[str, dict[str, Any]]:
        if not CODEX_STATE_DB_PATH.is_file():
            return {}
        try:
            uri = f"file:{CODEX_STATE_DB_PATH.as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=2.0)
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT
                    id, rollout_path, created_at, updated_at,
                    created_at_ms, updated_at_ms, recency_at_ms,
                    cwd, title, name, preview, first_user_message,
                    archived, model, git_branch, is_pinned,
                    attached_thread_parent_id
                FROM threads
                WHERE (archived = 0 OR archived IS NULL)
                  AND (attached_thread_parent_id IS NULL OR attached_thread_parent_id = '')
                  AND (source IS NULL OR source NOT LIKE '{"subagent"%')
                  AND (thread_source IS NULL OR thread_source = '' OR thread_source = 'user')
                  AND id NOT IN (SELECT child_thread_id FROM thread_spawn_edges)
                ORDER BY COALESCE(NULLIF(updated_at_ms, 0), updated_at * 1000) DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            conn.close()
        except Exception:
            return {}

        result: dict[str, dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            d["_source"] = "codex"
            result[str(r["id"])] = d
        return result

    def _read_workbuddy_sessions(self, limit: int = 180) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        for wb_dir, app_name in WORKBUDDY_DIRS:
            db_path = wb_dir / "workbuddy.db"
            if not db_path.is_file():
                continue
            try:
                uri = f"file:{db_path.as_posix()}?mode=ro"
                conn = sqlite3.connect(uri, uri=True, timeout=2.0)
                conn.row_factory = sqlite3.Row
                cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
                transport_clause = "AND (transport IS NULL OR transport = '' OR transport = 'local')" if "transport" in cols else ""
                rows = conn.execute(
                    f"""
                    SELECT
                        id, cwd, title, custom_title, status,
                        created_at, updated_at, last_activity_at,
                        model, is_background_automation
                    FROM sessions
                    WHERE deleted_at IS NULL
                      AND (is_background_automation IS NULL OR is_background_automation = 0)
                      {transport_clause}
                    ORDER BY COALESCE(last_activity_at, updated_at, created_at) DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                conn.close()
            except Exception:
                continue
            for r in rows:
                d = dict(r)
                d["_source"] = "workbuddy"
                d["_wb_dir"] = str(wb_dir)
                d["_wb_app_name"] = app_name
                result[str(r["id"])] = d
        return result

    def _load_triage_map(self) -> dict[str, dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM task_triage").fetchall()
        return {str(r["conversation_id"]): dict(r) for r in rows}

    def _load_latest_reply_jobs(self) -> dict[str, dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT r.* FROM reply_jobs r
                INNER JOIN (
                    SELECT conversation_id, MAX(started_at) AS max_started
                    FROM reply_jobs
                    GROUP BY conversation_id
                ) latest
                ON r.conversation_id = latest.conversation_id AND r.started_at = latest.max_started
                """
            ).fetchall()
        return {str(r["conversation_id"]): dict(r) for r in rows}

    def list_tasks(
        self,
        range_filter: str = "today",
        project_filter: str = "",
        state_filter: str = "all",
        source_filter: str = "all",
        node_filter: str = "all",
        query: str = "",
        include_muted: bool = False,
        local_only: bool = False,
    ) -> dict[str, Any]:
        nodes_cfg = self._get_nodes_cfg()
        self_name = nodes_cfg["self_name"]
        peers = [] if local_only else list(nodes_cfg.get("peers") or [])
        federation_enabled = bool(peers)

        agy_map = self._read_agy_summaries(limit=200)
        codex_map = self._read_codex_threads(limit=180)
        wb_map = self._read_workbuddy_sessions(limit=180)
        triage_map = self._load_triage_map()
        reply_jobs_map = self._load_latest_reply_jobs()
        excluded_ids = self._read_agy_excluded_ids() | self._read_codex_excluded_ids()

        today_start = local_today_start_utc()
        now = utc_now()

        if range_filter == "3d":
            cutoff = today_start - timedelta(days=2)
        elif range_filter == "7d":
            cutoff = today_start - timedelta(days=6)
        elif range_filter == "all":
            cutoff = None
        else:
            range_filter = "today"
            cutoff = today_start

        all_ids = (set(agy_map.keys()) | set(codex_map.keys()) | set(wb_map.keys()) | set(triage_map.keys())) - excluded_ids
        raw_items: list[dict[str, Any]] = []

        with _ACTIVE_JOBS_LOCK:
            active_reply_ids = set(_ACTIVE_CONVS)

        for cid in all_ids:
            agy = agy_map.get(cid)
            cdx = codex_map.get(cid)
            wb = wb_map.get(cid)
            tri = triage_map.get(cid)
            rjob = reply_jobs_map.get(cid)

            if cdx is not None:
                source = "codex"
            elif wb is not None:
                source = "workbuddy"
            elif agy is not None:
                source = "antigravity"
            else:
                source = (tri.get("source") if tri else None) or "antigravity"

            # Timestamps
            if source == "codex" and cdx:
                nat_mod_dt = parse_dt(cdx.get("updated_at_ms") or cdx.get("updated_at"))
                nat_user_dt = parse_dt(cdx.get("recency_at_ms") or cdx.get("updated_at_ms") or cdx.get("updated_at"))
            elif source == "workbuddy" and wb:
                nat_mod_dt = parse_dt(wb.get("last_activity_at") or wb.get("updated_at") or wb.get("created_at"))
                nat_user_dt = parse_dt(wb.get("created_at") or wb.get("last_activity_at"))
            elif agy:
                nat_mod_dt = parse_dt(agy.get("last_modified_time"))
                nat_user_dt = parse_dt(agy.get("last_user_input_time"))
            else:
                nat_mod_dt = None
                nat_user_dt = None

            hook_dt = parse_dt(tri["hook_updated_at"]) if tri else None
            rev_dt = parse_dt(tri["reviewed_at"]) if tri else None
            rev_mod_dt = parse_dt(tri["reviewed_modified_at"]) if tri else None

            activity_candidates = [d for d in (nat_mod_dt, nat_user_dt, hook_dt) if d]
            last_activity_dt = max(activity_candidates) if activity_candidates else None
            if not last_activity_dt:
                continue

            # Project & workspace
            if source == "codex" and cdx:
                project_name, workspace_path = extract_project_from_uris(cdx.get("cwd"))
            elif source == "workbuddy" and wb:
                project_name, workspace_path = extract_project_from_uris(wb.get("cwd"))
            elif agy and agy.get("workspace_uris"):
                project_name, workspace_path = extract_project_from_uris(agy["workspace_uris"])
            elif tri and (tri.get("project_name") or tri.get("workspace_path")):
                project_name = tri.get("project_name") or "通用对话"
                workspace_path = tri.get("workspace_path") or ""
            else:
                project_name, workspace_path = ("通用对话", "")

            # Title & preview
            if tri and tri.get("title_override"):
                raw_title = tri["title_override"]
            elif source == "codex" and cdx:
                raw_title = clean_codex_title(
                    cdx.get("name"), cdx.get("title"), cdx.get("preview"), cdx.get("first_user_message"), cid
                )
            elif source == "workbuddy" and wb:
                raw_title = (str(wb.get("custom_title") or "").strip() or str(wb.get("title") or "").strip() or f"WB {cid[:8]}")
            elif agy and agy.get("title"):
                raw_title = str(agy["title"]).strip()
            elif tri and tri.get("last_user_prompt"):
                raw_title = tri["last_user_prompt"][:60].replace("\n", " ")
            else:
                raw_title = f"对话 {cid[:8]}"

            preview = ""
            if tri and tri.get("last_assistant_summary"):
                preview = tri["last_assistant_summary"]
            elif source == "codex" and cdx:
                preview = clean_user_prompt(cdx.get("preview") or cdx.get("first_user_message") or "")
            elif source == "workbuddy" and wb:
                preview = f"模型: {wb.get('model')}" if wb.get("model") else ""
            elif agy and agy.get("preview"):
                preview = clean_user_prompt(str(agy["preview"]))
            elif tri and tri.get("last_user_prompt"):
                preview = tri["last_user_prompt"]

            # Effective state machine (with top-priority `need` for approval/intervention)
            agy_status_str = str(agy.get("status") or "") if agy else ""
            agy_waiting_native = source == "antigravity" and "WAITING" in agy_status_str.upper()

            is_running = cid in active_reply_ids
            if not is_running and source == "antigravity" and agy:
                if agy_status_str == "CASCADE_RUN_STATUS_RUNNING" or bool(agy.get("not_fully_idle")):
                    is_running = True
            elif not is_running and source == "workbuddy" and wb:
                if wb.get("status") == "active" and nat_mod_dt and (now - nat_mod_dt).total_seconds() < 90:
                    is_running = True
            elif not is_running and tri and tri.get("hook_status") == "running" and hook_dt and (now - hook_dt).total_seconds() < 1800:
                is_running = True

            is_active_today = (
                (nat_user_dt is not None and nat_user_dt >= today_start)
                or (nat_mod_dt is not None and nat_mod_dt >= today_start)
                or (hook_dt is not None and hook_dt >= today_start)
                or (rev_dt is not None and rev_dt >= today_start)
            )

            stored_state = tri["triage_state"] if tri else None
            has_new_output_since_review = False
            if nat_mod_dt and rev_mod_dt and (nat_mod_dt - rev_mod_dt).total_seconds() > 3:
                has_new_output_since_review = True
            elif hook_dt and rev_dt and (hook_dt - rev_dt).total_seconds() > 3 and tri and tri.get("hook_status") in ("idle", "error"):
                has_new_output_since_review = True

            # Evaluate whether this conversation currently needs user intervention (`need`)
            need_reason = ""
            need_tool = ""
            need_elapsed_sec = 0

            approval_state = (tri.get("approval_state") if tri else "") or ""
            pending_tool_name = (tri.get("pending_tool_name") if tri else "") or ""
            pending_tool_detail = (tri.get("pending_tool_detail") if tri else "") or ""
            pending_tool_dt = parse_dt(tri.get("pending_tool_at")) if tri else None

            if stored_state != "muted":
                if agy_waiting_native:
                    need_reason = "等待你的授权或回复"
                elif approval_state == "confirmed_need" and pending_tool_dt and (now - pending_tool_dt).total_seconds() < 1800:
                    need_elapsed_sec = max(0, int((now - pending_tool_dt).total_seconds()))
                    need_tool = pending_tool_name or "授权确认"
                    detail_suffix = f" · {pending_tool_detail}" if pending_tool_detail else ""
                    need_reason = f"等待授权: {need_tool}{detail_suffix}"
                elif (
                    is_running
                    and approval_state == "tool_pending"
                    and pending_tool_dt is not None
                    and (now - pending_tool_dt).total_seconds() >= PENDING_TOOL_NEED_DELAY_SEC
                    and (now - pending_tool_dt).total_seconds() < 1800
                ):
                    need_elapsed_sec = int((now - pending_tool_dt).total_seconds())
                    need_tool = pending_tool_name or "tool"
                    detail_suffix = f" · {pending_tool_detail}" if pending_tool_detail else ""
                    need_reason = f"待确认 ({need_elapsed_sec}s): {need_tool}{detail_suffix}"
                elif (
                    source == "workbuddy"
                    and wb is not None
                    and wb.get("status") == "active"
                    and nat_mod_dt is not None
                    and (now - nat_mod_dt).total_seconds() < 600
                ):
                    wb_dir_path = Path(wb["_wb_dir"]) if wb.get("_wb_dir") else None
                    wb_pending = check_workbuddy_pending_tool(wb_dir_path, cid)
                    if wb_pending:
                        need_tool, need_elapsed_sec = wb_pending
                        need_reason = f"WB 待确认 ({need_elapsed_sec}s): {need_tool}"

            wb_is_error = (
                source == "workbuddy"
                and wb is not None
                and wb.get("status") == "error"
                and is_active_today
                and (not rev_dt or (nat_mod_dt and nat_mod_dt > rev_dt))
            )
            is_error_need = (
                wb_is_error
                or (tri and tri.get("last_termination_reason") == "ERROR" and (not rev_dt or (hook_dt and hook_dt > rev_dt)))
                or (rjob is not None and rjob.get("status") == "error" and (not rev_dt or (parse_dt(rjob.get("finished_at")) and parse_dt(rjob.get("finished_at")) > rev_dt)))
            )

            if stored_state == "muted":
                effective_state = "muted"
            elif need_reason:
                effective_state = "need"
            elif is_running:
                effective_state = "running"
            elif is_error_need:
                effective_state = "need"
                need_reason = "执行报错，需人工介入"
            elif stored_state is None:
                effective_state = "needs_review" if is_active_today else "done"
            else:
                if stored_state == "done" and has_new_output_since_review:
                    effective_state = "needs_review"
                else:
                    effective_state = stored_state

            if effective_state == "muted" and not include_muted:
                continue

            # Range filter: always keep need / running / follow_up / explicitly-marked needs_review visible
            in_range = True
            if cutoff is not None:
                in_time_window = (last_activity_dt >= cutoff) or (rev_dt is not None and rev_dt >= cutoff)
                is_pinned_open = effective_state in ("need", "running", "follow_up") or (
                    effective_state == "needs_review" and stored_state == "needs_review"
                )
                in_range = in_time_window or is_pinned_open

            if not in_range:
                continue

            time_meta = format_local_time(last_activity_dt)
            wait_minutes = 0
            if effective_state in ("needs_review", "need") and last_activity_dt:
                wait_minutes = max(0, int((now - last_activity_dt).total_seconds() // 60))

            source_label = "Codex" if source == "codex" else ("WB" if source == "workbuddy" else "AGY")

            raw_items.append(
                {
                    "conversation_id": cid,
                    "node_id": LOCAL_NODE_ID,
                    "node_name": self_name,
                    "is_remote": False,
                    "remote_apps": [],
                    "source": source,
                    "source_label": source_label,
                    "can_inline_reply": source == "codex",
                    "title": raw_title,
                    "preview": preview[:220],
                    "project_name": project_name,
                    "workspace_path": workspace_path,
                    "effective_state": effective_state,
                    "need_reason": need_reason,
                    "need_tool": need_tool,
                    "need_elapsed_sec": need_elapsed_sec,
                    "stored_state": stored_state or "",
                    "is_running": is_running,
                    "starred": bool(tri["starred"]) if tri else False,
                    "note": (tri["note"] if tri else "") or "",
                    "last_user_prompt": (tri["last_user_prompt"] if tri else "") or "",
                    "last_termination_reason": (tri["last_termination_reason"] if tri else "") or "",
                    "git_dirty_count": int(tri["git_dirty_count"]) if tri and tri["git_dirty_count"] is not None else -1,
                    "git_branch": (cdx.get("git_branch") if cdx else "") or "",
                    "wb_app_name": (wb.get("_wb_app_name") if wb else "") or "WorkBuddy",
                    "last_activity_iso": dt_to_iso(last_activity_dt),
                    "last_activity_display": time_meta["display"],
                    "last_activity_relative": time_meta["relative"],
                    "asked_today": bool(nat_user_dt and nat_user_dt >= today_start),
                    "reviewed_today": bool(rev_dt and rev_dt >= today_start),
                    "wait_minutes": wait_minutes,
                    "reply_job": {
                        "status": rjob["status"],
                        "prompt": rjob["prompt"][:120],
                        "error": rjob["error"][:200],
                        "started_at": rjob["started_at"],
                    }
                    if rjob and rjob["status"] in ("running", "error")
                    else None,
                }
            )

        # Pull remote federated peers in parallel (with strict short timeout so offline peers never block local UI)
        nodes_status: list[dict[str, Any]] = [
            {
                "id": LOCAL_NODE_ID,
                "name": self_name,
                "online": True,
                "is_remote": False,
                "latency_ms": 0,
                "count": len(raw_items),
            }
        ]

        if peers:
            def _fetch_peer(p: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
                pid = str(p["id"])
                pname = str(p.get("name") or pid)
                remote_apps = p.get("remote_apps") if isinstance(p.get("remote_apps"), list) and p.get("remote_apps") else ["Windows App", "RustDesk"]
                t0 = time.perf_counter()
                try:
                    resp = call_peer_api(
                        p,
                        "app_list_tasks",
                        {
                            "range_filter": range_filter,
                            "project_filter": "",
                            "state_filter": "all",
                            "source_filter": "all",
                            "node_filter": "all",
                            "query": "",
                            "include_muted": include_muted,
                            "local_only": True,
                        },
                        timeout=PEER_TIMEOUT_SEC,
                    )
                    latency_ms = int((time.perf_counter() - t0) * 1000)
                    p_items = resp.get("items") if isinstance(resp, dict) else []
                    tagged: list[dict[str, Any]] = []
                    for it in p_items or []:
                        if not isinstance(it, dict):
                            continue
                        it_copy = dict(it)
                        it_copy["node_id"] = pid
                        it_copy["node_name"] = pname
                        it_copy["is_remote"] = True
                        it_copy["remote_apps"] = remote_apps
                        tagged.append(it_copy)
                    return (
                        {
                            "id": pid,
                            "name": pname,
                            "online": True,
                            "is_remote": True,
                            "latency_ms": latency_ms,
                            "count": len(tagged),
                            "remote_apps": remote_apps,
                        },
                        tagged,
                    )
                except Exception as exc:
                    latency_ms = int((time.perf_counter() - t0) * 1000)
                    return (
                        {
                            "id": pid,
                            "name": pname,
                            "online": False,
                            "is_remote": True,
                            "latency_ms": latency_ms,
                            "count": 0,
                            "error": str(exc)[:120],
                            "remote_apps": remote_apps,
                        },
                        [],
                    )

            with ThreadPoolExecutor(max_workers=min(6, len(peers))) as pool:
                peer_results = list(pool.map(_fetch_peer, peers))

            # Merge & deduplicate by conversation_id (protects against same-account cloud sync duplicates)
            merged_by_cid: dict[str, dict[str, Any]] = {x["conversation_id"]: x for x in raw_items}

            def _dedup_rank(item: dict[str, Any]) -> tuple[int, int, float, int]:
                ts = parse_dt(item.get("last_activity_iso"))
                return (
                    1 if item.get("effective_state") == "need" else 0,
                    1 if item.get("is_running") else 0,
                    ts.timestamp() if ts else 0.0,
                    0 if item.get("is_remote") else 1,
                )

            for st, p_items in peer_results:
                nodes_status.append(st)
                for it in p_items:
                    cid = str(it.get("conversation_id") or "")
                    if not cid:
                        continue
                    prev = merged_by_cid.get(cid)
                    if prev is None or _dedup_rank(it) > _dedup_rank(prev):
                        merged_by_cid[cid] = it

            raw_items = list(merged_by_cid.values())

        # Node counts before node_filter
        node_counts: dict[str, int] = {"all": len(raw_items)}
        for x in raw_items:
            nid = x.get("node_id") or LOCAL_NODE_ID
            node_counts[nid] = node_counts.get(nid, 0) + 1
        for st in nodes_status:
            st["count"] = node_counts.get(st["id"], 0)

        # Apply node_filter
        if node_filter and node_filter != "all":
            node_scoped = [x for x in raw_items if (x.get("node_id") or LOCAL_NODE_ID) == node_filter]
        else:
            node_filter = "all"
            node_scoped = raw_items

        # Source counts (before source_filter, within selected node)
        source_counts = {
            "all": len(node_scoped),
            "antigravity": sum(1 for x in node_scoped if x["source"] == "antigravity"),
            "codex": sum(1 for x in node_scoped if x["source"] == "codex"),
            "workbuddy": sum(1 for x in node_scoped if x["source"] == "workbuddy"),
        }

        # Apply source_filter
        if source_filter and source_filter in ("antigravity", "codex", "workbuddy"):
            scoped = [x for x in node_scoped if x["source"] == source_filter]
        else:
            source_filter = "all"
            scoped = node_scoped

        projects_counter: dict[str, int] = {}
        for x in scoped:
            projects_counter[x["project_name"]] = projects_counter.get(x["project_name"], 0) + 1

        # Project & query filters
        items: list[dict[str, Any]] = []
        for x in scoped:
            if project_filter and x["project_name"] != project_filter:
                continue
            if query:
                q_low = query.lower()
                haystack = " ".join([
                    x["title"],
                    x["preview"],
                    x["project_name"],
                    x["note"],
                    x.get("need_reason", ""),
                    x["last_user_prompt"],
                    x["source_label"],
                    x.get("node_name", ""),
                    x["conversation_id"],
                ]).lower()
                if q_low not in haystack:
                    continue
            items.append(x)

        counts = {
            "all": len(items),
            "need": sum(1 for x in items if x["effective_state"] == "need"),
            "running": sum(1 for x in items if x["effective_state"] == "running"),
            "needs_review": sum(1 for x in items if x["effective_state"] == "needs_review"),
            "follow_up": sum(1 for x in items if x["effective_state"] == "follow_up"),
            "done": sum(1 for x in items if x["effective_state"] == "done"),
        }
        counts["pending_total"] = counts["needs_review"]

        if state_filter and state_filter != "all":
            if state_filter == "pending":
                filtered = [x for x in items if x["effective_state"] == "needs_review"]
            else:
                filtered = [x for x in items if x["effective_state"] == state_filter]
        else:
            filtered = items

        state_rank = {
            "need": 0,
            "running": 1,
            "needs_review": 2,
            "follow_up": 3,
            "done": 4,
            "muted": 5,
        }
        filtered.sort(
            key=lambda x: (
                state_rank.get(x["effective_state"], 9),
                0 if x["starred"] else 1,
                -(parse_dt(x["last_activity_iso"]).timestamp() if parse_dt(x["last_activity_iso"]) else 0.0),
            )
        )

        projects = [
            {"name": k, "count": v}
            for k, v in sorted(projects_counter.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

        return {
            "generated_at": utc_now_iso(),
            "range": range_filter,
            "federation_enabled": federation_enabled,
            "node_filter": node_filter,
            "nodes_status": nodes_status,
            "node_counts": node_counts,
            "source_filter": source_filter,
            "source_counts": source_counts,
            "counts": counts,
            "projects": projects,
            "items": filtered[:200],
        }

    def update_task(
        self,
        conversation_id: str,
        triage_state: str | None = None,
        note: str | None = None,
        starred: bool | None = None,
        title_override: str | None = None,
        node_id: str = "",
    ) -> dict[str, Any]:
        peer = self._find_peer(node_id)
        if peer is not None:
            return call_peer_api(
                peer,
                "app_update_task",
                {
                    "conversation_id": conversation_id,
                    "triage_state": triage_state,
                    "note": note,
                    "starred": starred,
                    "title_override": title_override,
                    "node_id": LOCAL_NODE_ID,
                },
                timeout=max(PEER_TIMEOUT_SEC, 3.0),
            )
        cid = conversation_id.strip()
        if not cid:
            raise ValueError("conversation_id is required")
        if triage_state is not None and triage_state not in VALID_TRIAGE_STATES:
            raise ValueError(f"Invalid triage_state: {triage_state}")

        agy_map = self._read_agy_summaries(limit=250)
        codex_map = self._read_codex_threads(limit=250)
        wb_map = self._read_workbuddy_sessions(limit=250)
        agy = agy_map.get(cid)
        cdx = codex_map.get(cid)
        wb = wb_map.get(cid)

        if cdx is not None:
            source = "codex"
            nat_mod_iso = dt_to_iso(parse_dt(cdx.get("updated_at_ms") or cdx.get("updated_at"))) or utc_now_iso()
            project_name, workspace_path = extract_project_from_uris(cdx.get("cwd"))
        elif wb is not None:
            source = "workbuddy"
            nat_mod_iso = dt_to_iso(parse_dt(wb.get("last_activity_at") or wb.get("updated_at") or wb.get("created_at"))) or utc_now_iso()
            project_name, workspace_path = extract_project_from_uris(wb.get("cwd"))
        elif agy is not None:
            source = "antigravity"
            nat_mod_iso = dt_to_iso(parse_dt(agy.get("last_modified_time"))) or utc_now_iso()
            project_name, workspace_path = extract_project_from_uris(agy.get("workspace_uris"))
        else:
            source = "antigravity"
            nat_mod_iso = utc_now_iso()
            project_name, workspace_path = ("通用对话", "")

        now_iso = utc_now_iso()

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM task_triage WHERE conversation_id = ?",
                (cid,),
            ).fetchone()

            if existing is None:
                final_state = triage_state or "needs_review"
                reviewed_mod = nat_mod_iso if final_state in ("done", "follow_up", "muted") else ""
                reviewed_at = now_iso if final_state in ("done", "follow_up", "muted") else ""
                conn.execute(
                    """
                    INSERT INTO task_triage (
                        conversation_id, triage_state, reviewed_modified_at, reviewed_at,
                        note, starred, title_override, project_name, workspace_path, created_at, source
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid,
                        final_state,
                        reviewed_mod,
                        reviewed_at,
                        note if note is not None else "",
                        1 if starred else 0,
                        title_override if title_override is not None else "",
                        project_name,
                        workspace_path,
                        now_iso,
                        source,
                    ),
                )
            else:
                new_state = triage_state if triage_state is not None else existing["triage_state"]
                new_note = note if note is not None else existing["note"]
                new_starred = (1 if starred else 0) if starred is not None else existing["starred"]
                new_title = title_override if title_override is not None else existing["title_override"]
                reviewed_mod = existing["reviewed_modified_at"]
                reviewed_at = existing["reviewed_at"]
                if triage_state is not None:
                    if triage_state in ("done", "follow_up", "muted"):
                        reviewed_mod = nat_mod_iso
                        reviewed_at = now_iso
                    elif triage_state == "needs_review":
                        reviewed_mod = ""
                        reviewed_at = now_iso

                conn.execute(
                    """
                    UPDATE task_triage SET
                        triage_state = ?,
                        reviewed_modified_at = ?,
                        reviewed_at = ?,
                        note = ?,
                        starred = ?,
                        title_override = ?,
                        hook_status = CASE WHEN ? IN ('done', 'muted') THEN 'idle' ELSE hook_status END,
                        approval_state = CASE WHEN ? IN ('done', 'muted') THEN '' ELSE approval_state END,
                        pending_tool_name = CASE WHEN ? IN ('done', 'muted') THEN '' ELSE pending_tool_name END,
                        pending_tool_detail = CASE WHEN ? IN ('done', 'muted') THEN '' ELSE pending_tool_detail END,
                        pending_tool_at = CASE WHEN ? IN ('done', 'muted') THEN '' ELSE pending_tool_at END
                    WHERE conversation_id = ?
                    """,
                    (new_state, reviewed_mod, reviewed_at, new_note, new_starred, new_title, new_state, new_state, new_state, new_state, new_state, cid),
                )

            if triage_state is not None:
                conn.execute(
                    "INSERT INTO task_events (conversation_id, event_type, detail, created_at) VALUES (?, ?, ?, ?)",
                    (cid, "triage", triage_state, now_iso),
                )

        return {"ok": True, "conversation_id": cid, "triage_state": triage_state}

    def bulk_mark_done(self, conversation_ids: list[Any]) -> dict[str, Any]:
        local_ids: list[str] = []
        by_peer: dict[str, list[str]] = {}
        for entry in conversation_ids:
            if isinstance(entry, dict):
                cid = str(entry.get("conversation_id") or "").strip()
                nid = str(entry.get("node_id") or LOCAL_NODE_ID).strip()
            else:
                cid = str(entry or "").strip()
                nid = LOCAL_NODE_ID
            if not cid:
                continue
            if nid and nid != LOCAL_NODE_ID:
                by_peer.setdefault(nid, []).append(cid)
            else:
                local_ids.append(cid)

        count = 0
        for cid in local_ids:
            self.update_task(cid, triage_state="done")
            count += 1
        for nid, cids in by_peer.items():
            peer = self._find_peer(nid)
            if peer is not None:
                try:
                    res = call_peer_api(peer, "app_bulk_mark_done", {"conversation_ids": cids}, timeout=4.0)
                    count += int(res.get("updated") or len(cids))
                except Exception:
                    pass
        return {"ok": True, "updated": count}

    def get_task_detail(self, conversation_id: str, node_id: str = "") -> dict[str, Any]:
        peer = self._find_peer(node_id)
        if peer is not None:
            res = call_peer_api(
                peer,
                "app_get_task_detail",
                {"conversation_id": conversation_id, "node_id": LOCAL_NODE_ID},
                timeout=max(PEER_TIMEOUT_SEC, 3.0),
            )
            if isinstance(res, dict):
                res["node_id"] = str(peer["id"])
                res["node_name"] = str(peer.get("name") or peer["id"])
                res["is_remote"] = True
                res["remote_apps"] = peer.get("remote_apps") or ["Windows App", "RustDesk"]
            return res
        cid = conversation_id.strip()
        agy_map = self._read_agy_summaries(limit=250)
        codex_map = self._read_codex_threads(limit=250)
        wb_map = self._read_workbuddy_sessions(limit=250)
        agy = agy_map.get(cid)
        cdx = codex_map.get(cid)
        wb = wb_map.get(cid)
        triage_map = self._load_triage_map()
        tri = triage_map.get(cid)

        if cdx is not None:
            source = "codex"
        elif wb is not None:
            source = "workbuddy"
        else:
            source = (tri.get("source") if tri else None) or "antigravity"

        workspace_path = ""
        project_name = "通用对话"
        title = f"对话 {cid[:8]}"

        if source == "codex" and cdx:
            project_name, workspace_path = extract_project_from_uris(cdx.get("cwd"))
            title = (tri.get("title_override") if tri and tri.get("title_override") else None) or clean_codex_title(
                cdx.get("name"), cdx.get("title"), cdx.get("preview"), cdx.get("first_user_message"), cid
            )
            tail = read_codex_rollout_tail(cdx.get("rollout_path"))
            if not tail["user_prompts"] and cdx.get("first_user_message"):
                cleaned_first = clean_user_prompt(cdx.get("first_user_message"))
                if cleaned_first:
                    tail["user_prompts"] = [{"text": cleaned_first[:800], "created_at": ""}]
            model = tail.get("model") or (cdx.get("model") or "")
        elif source == "workbuddy" and wb:
            project_name, workspace_path = extract_project_from_uris(wb.get("cwd"))
            title = (tri.get("title_override") if tri and tri.get("title_override") else None) or (
                str(wb.get("custom_title") or "").strip() or str(wb.get("title") or "").strip() or f"WB {cid[:8]}"
            )
            wb_dir = Path(wb["_wb_dir"]) if wb.get("_wb_dir") else None
            tail = read_workbuddy_jsonl_tail(wb_dir, cid)
            model = str(wb.get("model") or "")
        else:
            if agy and agy.get("workspace_uris"):
                project_name, workspace_path = extract_project_from_uris(agy["workspace_uris"])
            elif tri:
                project_name = tri.get("project_name") or "通用对话"
                workspace_path = tri.get("workspace_path") or ""
            title = (tri.get("title_override") if tri and tri.get("title_override") else None) or (
                agy.get("title") if agy and agy.get("title") else title
            )
            transcript_path = tri.get("transcript_path") if tri else None
            tail = read_transcript_tail(cid, transcript_path or None, max_bytes=262144)
            model = tail.get("model", "")

        git_count, git_files = (-1, [])
        if workspace_path:
            git_count, git_files = check_git_dirty(workspace_path, timeout_sec=0.5)
            if tri is not None and git_count >= 0:
                with self._connect() as conn:
                    conn.execute(
                        "UPDATE task_triage SET git_dirty_count = ? WHERE conversation_id = ?",
                        (git_count, cid),
                    )

        with self._connect() as conn:
            rjob = conn.execute(
                "SELECT * FROM reply_jobs WHERE conversation_id = ? ORDER BY started_at DESC LIMIT 1",
                (cid,),
            ).fetchone()

        source_label = "Codex" if source == "codex" else ("WB" if source == "workbuddy" else "AGY")
        return {
            "conversation_id": cid,
            "source": source,
            "source_label": source_label,
            "can_inline_reply": source == "codex",
            "title": title,
            "project_name": project_name,
            "workspace_path": workspace_path,
            "note": (tri.get("note") if tri else "") or "",
            "model": model,
            "user_prompts": tail.get("user_prompts", []),
            "last_assistant": tail.get("last_assistant", ""),
            "git_dirty_count": git_count,
            "git_dirty_files": git_files,
            "conversation_link": f"conversation://{cid}" if source == "antigravity" else cid,
            "latest_reply_job": dict(rjob) if rjob else None,
        }

    def open_project(self, workspace_path: str) -> dict[str, Any]:
        p = (workspace_path or "").strip()
        if not p or not os.path.isdir(p):
            return {"ok": False, "error": "工作区目录不存在"}
        try:
            sys_name = platform.system()
            if sys_name == "Windows":
                os.startfile(p)  # type: ignore[attr-defined]
            else:
                opener = "open" if sys_name == "Darwin" else "xdg-open"
                subprocess.Popen([opener, p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True, "path": p}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def focus_remote(
        self,
        node_id: str,
        source: str = "antigravity",
        title: str = "",
        conversation_id: str = "",
        preferred_app: str = "",
    ) -> dict[str, Any]:
        """Copy search key to local clipboard and bring preferred remote desktop app (Windows App -> RustDesk) to front."""
        peer = self._find_peer(node_id)
        peer_name = str(peer.get("name") or node_id) if peer else (node_id or "远端电脑")
        copy_target = conversation_id if source == "codex" and conversation_id else title
        copied = copy_to_clipboard(copy_target) if copy_target else False

        apps: list[str] = []
        if preferred_app and preferred_app.strip():
            apps.append(preferred_app.strip())
        configured = peer.get("remote_apps") if peer and isinstance(peer.get("remote_apps"), list) else []
        for a in configured or ["Windows App", "RustDesk"]:
            if str(a) not in apps:
                apps.append(str(a))
        for fallback in ("Windows App", "Microsoft Remote Desktop", "RustDesk"):
            if fallback not in apps:
                apps.append(fallback)

        launched = ""
        if platform.system() == "Darwin":
            for app_name in apps:
                app_paths = [
                    Path("/Applications") / f"{app_name}.app",
                    Path.home() / "Applications" / f"{app_name}.app",
                ]
                if any(p.exists() for p in app_paths):
                    try:
                        subprocess.Popen(["open", "-a", app_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        launched = app_name
                        break
                    except Exception:
                        continue

        if launched:
            return {
                "ok": True,
                "copied": copied,
                "launched_app": launched,
                "hint": f"已打开 {launched} 连接 {peer_name}，并复制{'会话 ID' if source == 'codex' else '标题'}",
            }
        return {
            "ok": True,
            "copied": copied,
            "launched_app": "",
            "hint": f"已复制{'会话 ID' if source == 'codex' else '标题'}（未检测到已安装的远程软件：{', '.join(apps[:2])}）",
        }

    def focus_app(self, source: str, title: str = "", conversation_id: str = "") -> dict[str, Any]:
        copied = False
        is_macos = platform.system() == "Darwin"
        try:
            if source == "codex":
                copy_target = conversation_id or title
                if copy_target:
                    copied = copy_to_clipboard(copy_target)
                if is_macos:
                    app_name = "Codex" if Path("/Applications/Codex.app").exists() else "ChatGPT"
                    subprocess.Popen(["open", "-a", app_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {
                    "ok": True,
                    "copied": copied,
                    "hint": "已切到 Codex 并复制纯会话 ID，直接粘贴搜索即可定位",
                }
            elif source == "workbuddy":
                if title:
                    copied = copy_to_clipboard(title)
                wb_map = self._read_workbuddy_sessions(limit=250)
                wb = wb_map.get(conversation_id)
                app_name = (wb.get("_wb_app_name") if wb else None) or "WorkBuddy"
                if is_macos:
                    subprocess.Popen(["open", "-a", app_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {
                    "ok": True,
                    "copied": copied,
                    "hint": f"已切到 {app_name} 并复制标题，方便定位原对话",
                }
            else:
                if title:
                    copied = copy_to_clipboard(title)
                if is_macos:
                    subprocess.Popen(["open", "-a", "Antigravity"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {
                    "ok": True,
                    "copied": copied,
                    "hint": "已切到 Antigravity 并复制标题，按 Cmd+K → Cmd+V → 回车直达原对话",
                }
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def start_codex_reply(self, conversation_id: str, prompt: str, node_id: str = "") -> dict[str, Any]:
        """Run `codex exec resume <id>` asynchronously so the turn appends natively to the original Codex thread."""
        peer = self._find_peer(node_id)
        if peer is not None:
            return call_peer_api(
                peer,
                "app_reply_codex",
                {"conversation_id": conversation_id, "prompt": prompt, "node_id": LOCAL_NODE_ID},
                timeout=max(PEER_TIMEOUT_SEC, 4.0),
            )
        cid = conversation_id.strip()
        msg = (prompt or "").strip()
        if not cid or not msg:
            return {"ok": False, "error": "conversation_id 和追问内容不能为空"}

        codex_map = self._read_codex_threads(limit=300)
        cdx = codex_map.get(cid)
        if not cdx:
            return {"ok": False, "error": "未在本地 Codex 数据库中找到该会话"}

        codex_bin = find_codex_bin()
        if not codex_bin:
            return {"ok": False, "error": "未找到 codex CLI（可设置环境变量 TASK_INBOX_CODEX_BIN）"}

        with _ACTIVE_JOBS_LOCK:
            if cid in _ACTIVE_CONVS:
                return {"ok": False, "error": "该 Codex 对话已有续聊正在执行中，请稍候"}
            _ACTIVE_CONVS.add(cid)

        cwd = cdx.get("cwd") or str(Path.home())
        if not os.path.isdir(cwd):
            cwd = str(Path.home())

        job_id = str(uuid.uuid4())
        now_iso = utc_now_iso()
        project_name, workspace_path = extract_project_from_uris(cwd)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO reply_jobs (job_id, conversation_id, source, prompt, status, started_at)
                VALUES (?, ?, 'codex', ?, 'running', ?)
                """,
                (job_id, cid, msg, now_iso),
            )
            conn.execute(
                """
                INSERT INTO task_triage (
                    conversation_id, triage_state, project_name, workspace_path,
                    last_user_prompt, hook_status, hook_updated_at, created_at, source
                ) VALUES (?, 'needs_review', ?, ?, ?, 'running', ?, ?, 'codex')
                ON CONFLICT(conversation_id) DO UPDATE SET
                    last_user_prompt = excluded.last_user_prompt,
                    hook_status = 'running',
                    hook_updated_at = excluded.hook_updated_at,
                    source = 'codex'
                """,
                (cid, project_name, workspace_path, msg[:500], now_iso, now_iso),
            )

        def _worker() -> None:
            out_file = tempfile.NamedTemporaryFile(prefix="codex_reply_", suffix=".txt", delete=False)
            out_path = out_file.name
            out_file.close()
            try:
                env = os.environ.copy()
                extra_path = f"{Path.home() / '.local' / 'bin'}:/opt/homebrew/bin:/usr/local/bin"
                env["PATH"] = f"{extra_path}:{env.get('PATH', '/usr/bin:/bin')}"
                res = subprocess.run(
                    [
                        codex_bin,
                        "exec",
                        "resume",
                        "--skip-git-repo-check",
                        "--all",
                        "-o",
                        out_path,
                        cid,
                        "-",
                    ],
                    input=msg,
                    text=True,
                    capture_output=True,
                    cwd=cwd,
                    env=env,
                    timeout=600,
                    check=False,
                )
                last_msg = ""
                if os.path.isfile(out_path):
                    last_msg = Path(out_path).read_text(encoding="utf-8", errors="replace").strip()
                finished_iso = utc_now_iso()
                ok = res.returncode == 0
                err_txt = "" if ok else ((res.stderr or res.stdout or f"exit {res.returncode}").strip()[-600:])
                git_dirty, _ = check_git_dirty(cwd, timeout_sec=0.4)

                with self._connect() as conn:
                    conn.execute(
                        """
                        UPDATE reply_jobs
                        SET status = ?, output = ?, error = ?, finished_at = ?
                        WHERE job_id = ?
                        """,
                        ("done" if ok else "error", last_msg[:4000], err_txt, finished_iso, job_id),
                    )
                    conn.execute(
                        """
                        UPDATE task_triage
                        SET triage_state = CASE WHEN triage_state = 'muted' THEN 'muted' ELSE 'needs_review' END,
                            last_assistant_summary = CASE WHEN ? != '' THEN ? ELSE last_assistant_summary END,
                            last_termination_reason = ?,
                            git_dirty_count = CASE WHEN ? >= 0 THEN ? ELSE git_dirty_count END,
                            hook_status = ?,
                            hook_updated_at = ?
                        WHERE conversation_id = ?
                        """,
                        (
                            last_msg[:400],
                            last_msg[:400],
                            "NO_TOOL_CALL" if ok else "ERROR",
                            git_dirty,
                            git_dirty,
                            "idle" if ok else "error",
                            finished_iso,
                            cid,
                        ),
                    )
            except Exception as e:
                finished_iso = utc_now_iso()
                with self._connect() as conn:
                    conn.execute(
                        "UPDATE reply_jobs SET status = 'error', error = ?, finished_at = ? WHERE job_id = ?",
                        (str(e)[:600], finished_iso, job_id),
                    )
                    conn.execute(
                        "UPDATE task_triage SET hook_status = 'error', last_termination_reason = 'ERROR', hook_updated_at = ? WHERE conversation_id = ?",
                        (finished_iso, cid),
                    )
            finally:
                try:
                    os.unlink(out_path)
                except OSError:
                    pass
                with _ACTIVE_JOBS_LOCK:
                    _ACTIVE_CONVS.discard(cid)

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        return {"ok": True, "job_id": job_id, "status": "running"}
