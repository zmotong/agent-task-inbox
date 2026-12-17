#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="${TASK_INBOX_INSTALL_DIR:-$HOME/.gemini/config/plugins/task-inbox}"
DATA_DIR="${TASK_INBOX_DATA_DIR:-$HOME/.gemini/antigravity/plugin_data/task-inbox}"
LAUNCH_AGENT_LABEL="com.local.task-inbox-float"
LAUNCH_AGENT_PLIST="$HOME/Library/LaunchAgents/${LAUNCH_AGENT_LABEL}.plist"
PURGE_DATA=0

for arg in "$@"; do
  case "$arg" in
    --purge-data) PURGE_DATA=1 ;;
    -h|--help)
      echo "Usage: uninstall.sh [--purge-data]"
      echo "  --purge-data  Also delete SQLite triage state & notes in $DATA_DIR"
      exit 0
      ;;
  esac
done

echo "[task-inbox] Stopping macOS floating app and HTTP server..."
if [[ "$(uname -s)" == "Darwin" ]]; then
  UID_NUM="$(id -u)"
  launchctl bootout "gui/$UID_NUM/$LAUNCH_AGENT_LABEL" >/dev/null 2>&1 || true
  rm -f "$LAUNCH_AGENT_PLIST"
  rm -f "$HOME/Applications/Task Inbox.app"
fi
pkill -f "TaskInboxFloat.app/Contents/MacOS/TaskInboxFloat" >/dev/null 2>&1 || true
pkill -f "task-inbox/server/http_server.py" >/dev/null 2>&1 || true

echo "[task-inbox] Removing plugin directory: $INSTALL_DIR"
rm -rf "$INSTALL_DIR"

if [[ -L "$HOME/.codex/skills/inbox" ]]; then
  rm -f "$HOME/.codex/skills/inbox"
  echo "[task-inbox] Removed Codex /inbox skill symlink"
fi

if [[ -f "$HOME/.codex/hooks.json" ]]; then
  python3 - "$HOME/.codex/hooks.json" <<'PY' || true
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
doc = json.loads(p.read_text(encoding="utf-8"))
hooks = doc.get("hooks") if isinstance(doc, dict) else None
if isinstance(hooks, dict):
    for ev in list(hooks.keys()):
        if isinstance(hooks[ev], list):
            hooks[ev] = [
                e for e in hooks[ev]
                if not (isinstance(e, dict) and any("task-inbox/server/hook_handler.py" in str(h.get("command", "")) for h in (e.get("hooks") or []) if isinstance(h, dict)))
            ]
            if not hooks[ev]:
                del hooks[ev]
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
  echo "[task-inbox] Cleaned task-inbox hooks from ~/.codex/hooks.json"
fi

if [[ -f "$HOME/.codex/config.toml" ]] && grep -q "\[mcp_servers\.task_inbox\]" "$HOME/.codex/config.toml"; then
  python3 - "$HOME/.codex/config.toml" <<'PY' || true
import re, sys
from pathlib import Path
p = Path(sys.argv[1])
text = p.read_text(encoding="utf-8")
new_text = re.sub(r"\n?\[mcp_servers\.task_inbox\][\s\S]*?(?=\n\[|\Z)", "", text)
p.write_text(new_text.rstrip() + "\n", encoding="utf-8")
PY
  echo "[task-inbox] Removed [mcp_servers.task_inbox] from ~/.codex/config.toml"
fi

if [[ "$PURGE_DATA" -eq 1 ]]; then
  rm -rf "$DATA_DIR"
  echo "[task-inbox] Purged data directory: $DATA_DIR"
else
  echo "[task-inbox] Kept your triage notes/state in $DATA_DIR (pass --purge-data to delete)"
fi

echo "[task-inbox] Uninstall complete."
