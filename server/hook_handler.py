#!/usr/bin/env python3
"""Fast, fail-safe Antigravity lifecycle hook handler for Task Inbox."""

from __future__ import annotations

import json
import sys
from pathlib import Path

# Ensure sibling store module is importable regardless of cwd
sys.path.insert(0, str(Path(__file__).resolve().parent))

from store import TaskInboxStore


def main() -> None:
    try:
        raw = sys.stdin.read()
        if raw.strip():
            payload = json.loads(raw)
            if isinstance(payload, dict):
                store = TaskInboxStore()
                store.record_hook_event(payload)
    except Exception:
        # Never block or break the agent loop
        pass
    # Valid empty JSON output for SessionStart / PreInvocation / Stop hooks
    sys.stdout.write("{}\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main()
