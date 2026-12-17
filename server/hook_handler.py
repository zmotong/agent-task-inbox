#!/usr/bin/env python3
"""Fast, fail-safe Antigravity + Codex lifecycle hook handler for Task Inbox."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from store import TaskInboxStore


def main() -> None:
    response: dict[str, str] = {}
    try:
        raw = sys.stdin.read()
        if raw.strip():
            payload = json.loads(raw)
            if isinstance(payload, dict):
                # Antigravity PreToolUse requires explicit {"decision": "allow"} to delegate normal permission checks
                if payload.get("hookEventName") == "PreToolUse":
                    response = {"decision": "allow"}
                store = TaskInboxStore()
                store.record_hook_event(payload)
    except Exception:
        # Never block or break the agent loop
        pass
    sys.stdout.write(json.dumps(response) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
