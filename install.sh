#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${TASK_INBOX_REPO_URL:-https://github.com/zmotong/agent-task-inbox.git}"
REPO_REF="${TASK_INBOX_REF:-main}"
INSTALL_DIR="${TASK_INBOX_INSTALL_DIR:-$HOME/.gemini/config/plugins/task-inbox}"
DATA_DIR="${TASK_INBOX_DATA_DIR:-$HOME/.gemini/antigravity/plugin_data/task-inbox}"
LAUNCH_AGENT_LABEL="com.local.task-inbox-float"
LAUNCH_AGENT_PLIST="$HOME/Library/LaunchAgents/${LAUNCH_AGENT_LABEL}.plist"

WITH_MACOS_APP=1
WITH_AUTOSTART=1
WITH_CODEX=1
PYTHON_BIN=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-macos-app) WITH_MACOS_APP=0; shift ;;
    --no-autostart) WITH_AUTOSTART=0; shift ;;
    --no-codex) WITH_CODEX=0; shift ;;
    --python) PYTHON_BIN="$2"; shift 2 ;;
    -h|--help)
      cat <<'HELP'
Usage: install.sh [OPTIONS]

Options:
  --no-macos-app    Skip compiling the native macOS floating bubble app
  --no-autostart    Skip installing the macOS LaunchAgent for login auto-start
  --no-codex        Skip registering MCP server & /inbox skill in ~/.codex
  --python <path>   Explicitly specify Python 3.10+ interpreter
  -h, --help        Show this help message
HELP
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

log() { printf "\033[1;34m[task-inbox]\033[0m %s\n" "$*"; }
warn() { printf "\033[1;33m[task-inbox]\033[0m %s\n" "$*"; }
err() { printf "\033[1;31m[task-inbox]\033[0m %s\n" "$*" >&2; }

# 1. Resolve source directory (local checkout vs curl | bash)
TMP_CLONE=""
cleanup() {
  if [[ -n "$TMP_CLONE" && -d "$TMP_CLONE" ]]; then
    rm -rf "$TMP_CLONE"
  fi
}
trap cleanup EXIT

SCRIPT_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

if [[ -n "$SCRIPT_DIR" && -f "$SCRIPT_DIR/server/mcp_server.py" && -f "$SCRIPT_DIR/ui/dist/app.html" ]]; then
  SRC_DIR="$SCRIPT_DIR"
  log "Using local source: $SRC_DIR"
else
  command -v git >/dev/null 2>&1 || { err "git is required for remote installation."; exit 1; }
  TMP_CLONE="$(mktemp -d -t agent-task-inbox-XXXXXX)"
  log "Cloning $REPO_URL (ref: $REPO_REF)..."
  git clone --depth 1 --branch "$REPO_REF" "$REPO_URL" "$TMP_CLONE"
  SRC_DIR="$TMP_CLONE"
fi

# 2. Find Python >= 3.10
check_python() {
  local py="$1"
  [[ -x "$py" ]] || return 1
  "$py" -c 'import sys; assert sys.version_info >= (3, 10)' >/dev/null 2>&1
}

if [[ -n "$PYTHON_BIN" ]]; then
  check_python "$PYTHON_BIN" || { err "Specified Python ($PYTHON_BIN) must be >= 3.10"; exit 1; }
else
  for cand in \
    "$(command -v python3 2>/dev/null || true)" \
    "/opt/homebrew/bin/python3" \
    "/usr/local/bin/python3" \
    "$HOME/anaconda3/bin/python3" \
    "$HOME/miniconda3/bin/python3" \
    "/usr/bin/python3"; do
    if [[ -n "$cand" ]] && check_python "$cand"; then
      PYTHON_BIN="$cand"
      break
    fi
  done
fi

if [[ -z "$PYTHON_BIN" ]]; then
  err "Python 3.10+ not found. Please install Python 3.10+ (e.g. 'brew install python') and retry."
  exit 1
fi
log "Using Python: $PYTHON_BIN ($("$PYTHON_BIN" --version 2>&1))"

# 3. Copy files into Antigravity plugin directory
log "Installing plugin files to $INSTALL_DIR ..."
mkdir -p "$INSTALL_DIR"/{assets,skills/inbox,server,ui/src,ui/dist,macos/src}
mkdir -p "$DATA_DIR"

cp "$SRC_DIR/plugin.json" "$INSTALL_DIR/"
cp "$SRC_DIR/requirements.txt" "$INSTALL_DIR/"
cp "$SRC_DIR/README.md" "$INSTALL_DIR/" 2>/dev/null || true
cp "$SRC_DIR/assets/logo.svg" "$INSTALL_DIR/assets/"
cp "$SRC_DIR/skills/inbox/SKILL.md" "$INSTALL_DIR/skills/inbox/"
cp "$SRC_DIR/server/"*.py "$INSTALL_DIR/server/"
cp "$SRC_DIR/ui/package.json" "$SRC_DIR/ui/build.mjs" "$INSTALL_DIR/ui/"
cp "$SRC_DIR/ui/src/"* "$INSTALL_DIR/ui/src/"
cp "$SRC_DIR/ui/dist/app.html" "$INSTALL_DIR/ui/dist/"
cp "$SRC_DIR/macos/build_app.sh" "$INSTALL_DIR/macos/"
cp "$SRC_DIR/macos/src/main.swift" "$INSTALL_DIR/macos/src/"
chmod +x "$INSTALL_DIR/server/"*.py "$INSTALL_DIR/macos/build_app.sh"

# 4. Set up isolated .venv with `mcp`
VENV_DIR="$INSTALL_DIR/.venv"
VENV_PY="$VENV_DIR/bin/python3"
if [[ ! -x "$VENV_PY" ]]; then
  log "Creating isolated Python virtual environment (.venv)..."
  if "$PYTHON_BIN" -c "import mcp" >/dev/null 2>&1; then
    "$PYTHON_BIN" -m venv --system-site-packages "$VENV_DIR"
  else
    "$PYTHON_BIN" -m venv "$VENV_DIR"
  fi
fi

if ! "$VENV_PY" -c "import mcp" >/dev/null 2>&1; then
  log "Installing Python dependencies (mcp)..."
  "$VENV_PY" -m pip install --upgrade --quiet pip >/dev/null 2>&1 || true
  "$VENV_PY" -m pip install --quiet -r "$INSTALL_DIR/requirements.txt"
fi
log "Python MCP SDK ready: $VENV_PY"

# 5. Generate machine-local mcp_config.json & hooks.json
cat > "$INSTALL_DIR/mcp_config.json" <<EOF
{
  "mcpServers": {
    "task_inbox": {
      "command": "${VENV_PY}",
      "args": [
        "\${PLUGIN_ROOT}/server/mcp_server.py",
        "--data_dir=\${PLUGIN_DATA}"
      ]
    }
  }
}
EOF

cat > "$INSTALL_DIR/hooks.json" <<EOF
{
  "task-inbox-tracker": {
    "SessionStart": [
      {
        "type": "command",
        "command": "${VENV_PY} ./server/hook_handler.py",
        "timeout": 5
      }
    ],
    "PreInvocation": [
      {
        "type": "command",
        "command": "${VENV_PY} ./server/hook_handler.py",
        "timeout": 5
      }
    ],
    "PreToolUse": [
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "${VENV_PY} ./server/hook_handler.py",
            "timeout": 5
          }
        ]
      }
    ],
    "PostToolUse": [
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "${VENV_PY} ./server/hook_handler.py",
            "timeout": 5
          }
        ]
      }
    ],
    "Stop": [
      {
        "type": "command",
        "command": "${VENV_PY} ./server/hook_handler.py",
        "timeout": 5
      }
    ]
  }
}
EOF
log "Generated mcp_config.json and hooks.json"

# 6. Optional: register MCP server, PermissionRequest hooks & /inbox skill in Codex (~/.codex)
if [[ "$WITH_CODEX" -eq 1 && -d "$HOME/.codex" ]]; then
  mkdir -p "$HOME/.codex/skills"
  ln -sfn "$INSTALL_DIR/skills/inbox" "$HOME/.codex/skills/inbox"
  CODEX_CFG="$HOME/.codex/config.toml"
  if [[ -f "$CODEX_CFG" ]]; then
    "$VENV_PY" - "$CODEX_CFG" "$VENV_PY" "$INSTALL_DIR" "$DATA_DIR" <<'PY'
import re, shutil, sys, tomllib
from pathlib import Path

cfg_path = Path(sys.argv[1])
venv_py, install_dir, data_dir = sys.argv[2], sys.argv[3], sys.argv[4]
text = cfg_path.read_text(encoding="utf-8")

block = (
    "[mcp_servers.task_inbox]\n"
    f'command = "{venv_py}"\n'
    f'args = ["{install_dir}/server/mcp_server.py", "--data_dir={data_dir}"]\n'
)

if "[mcp_servers.task_inbox]" in text:
    pattern = re.compile(r"\[mcp_servers\.task_inbox\][\s\S]*?(?=\n\[|\Z)")
    new_text = pattern.sub(block.rstrip(), text, count=1)
else:
    shutil.copy2(cfg_path, cfg_path.with_suffix(".toml.bak-task-inbox"))
    new_text = text.rstrip() + "\n\n" + block

tomllib.loads(new_text)
cfg_path.write_text(new_text, encoding="utf-8")
PY
    log "Updated ~/.codex/config.toml and linked ~/.codex/skills/inbox"
  fi

  # Register Codex PermissionRequest / PostToolUse / Stop hooks cleanly without clobbering existing hooks
  CODEX_HOOKS="$HOME/.codex/hooks.json"
  "$VENV_PY" - "$CODEX_HOOKS" "$VENV_PY" "$INSTALL_DIR" "$DATA_DIR" <<'PY'
import json, sys
from pathlib import Path

hooks_path = Path(sys.argv[1])
venv_py, install_dir, data_dir = sys.argv[2], sys.argv[3], sys.argv[4]
cmd = f'PLUGIN_DATA="{data_dir}" "{venv_py}" "{install_dir}/server/hook_handler.py"'

if hooks_path.is_file():
    try:
        doc = json.loads(hooks_path.read_text(encoding="utf-8"))
        if not isinstance(doc, dict):
            doc = {}
    except Exception:
        doc = {}
else:
    doc = {}

hooks_obj = doc.setdefault("hooks", {})
if not isinstance(hooks_obj, dict):
    hooks_obj = {}
    doc["hooks"] = hooks_obj

for event in ("PermissionRequest", "PostToolUse", "Stop"):
    entries = hooks_obj.setdefault(event, [])
    if not isinstance(entries, list):
        entries = []
        hooks_obj[event] = entries
    # Remove any old task-inbox entry then append updated one
    entries = [
        e for e in entries
        if not (isinstance(e, dict) and any("task-inbox/server/hook_handler.py" in str(h.get("command", "")) for h in (e.get("hooks") or []) if isinstance(h, dict)))
    ]
    entries.append({
        "hooks": [
            {
                "type": "command",
                "command": cmd,
                "timeout": 5,
            }
        ]
    })
    hooks_obj[event] = entries

hooks_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY
  log "Registered PermissionRequest/PostToolUse/Stop hooks in ~/.codex/hooks.json"
fi

# 7. Optional: compile & launch native macOS floating bubble app
if [[ "$(uname -s)" == "Darwin" && "$WITH_MACOS_APP" -eq 1 ]]; then
  if command -v swiftc >/dev/null 2>&1; then
    log "Compiling native macOS floating bubble app (TaskInboxFloat.app)..."
    "$INSTALL_DIR/macos/build_app.sh"
    mkdir -p "$HOME/Applications"
    ln -sfn "$INSTALL_DIR/macos/TaskInboxFloat.app" "$HOME/Applications/Task Inbox.app"

    # Stop any previous instance cleanly
    UID_NUM="$(id -u)"
    launchctl bootout "gui/$UID_NUM/$LAUNCH_AGENT_LABEL" >/dev/null 2>&1 || true
    pkill -f "TaskInboxFloat.app/Contents/MacOS/TaskInboxFloat" >/dev/null 2>&1 || true
    pkill -f "task-inbox/server/http_server.py" >/dev/null 2>&1 || true
    sleep 0.3

    if [[ "$WITH_AUTOSTART" -eq 1 ]]; then
      mkdir -p "$HOME/Library/LaunchAgents"
      cat > "$LAUNCH_AGENT_PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${LAUNCH_AGENT_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${INSTALL_DIR}/macos/TaskInboxFloat.app/Contents/MacOS/TaskInboxFloat</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>LANG</key>
    <string>en_US.UTF-8</string>
    <key>LC_ALL</key>
    <string>en_US.UTF-8</string>
    <key>PATH</key>
    <string>${HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
    <key>TASK_INBOX_ROOT</key>
    <string>${INSTALL_DIR}</string>
    <key>TASK_INBOX_PYTHON</key>
    <string>${VENV_PY}</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <false/>
  <key>ProcessType</key>
  <string>Interactive</string>
  <key>StandardOutPath</key>
  <string>${DATA_DIR}/float.stdout.log</string>
  <key>StandardErrorPath</key>
  <string>${DATA_DIR}/float.stderr.log</string>
</dict>
</plist>
PLIST
      launchctl bootstrap "gui/$UID_NUM" "$LAUNCH_AGENT_PLIST"
      log "Installed LaunchAgent (auto-start on login) & started floating bubble!"
    else
      open "$INSTALL_DIR/macos/TaskInboxFloat.app"
      log "Started floating bubble app (Spotlight: 'Task Inbox')"
    fi
  else
    warn "swiftc not found (install Xcode Command Line Tools via 'xcode-select --install' to enable macOS floating bubble)."
    warn "You can still run the Web UI anytime with: $VENV_PY $INSTALL_DIR/server/http_server.py"
  fi
fi

# 8. Refresh running Antigravity MCP server if token is present
if [[ -n "${ANTIGRAVITY_CSRF_TOKEN:-}" ]]; then
  curl -sf -X POST \
    "http://${ANTIGRAVITY_LS_ADDRESS:-localhost:5387}/exa.language_server_pb.LanguageServerService/RefreshMcpServers" \
    -H "Content-Type: application/json" \
    -H "x-codeium-csrf-token: ${ANTIGRAVITY_CSRF_TOKEN}" \
    -d '{"serverName":"task-inbox_task_inbox"}' >/dev/null 2>&1 || true
fi

echo ""
log "Installation complete!"
echo "  - Antigravity Sidebar: Open 'Task Inbox' from left sidebar or '+' side pane menu (or type /inbox)"
if [[ "$(uname -s)" == "Darwin" && "$WITH_MACOS_APP" -eq 1 && -d "$INSTALL_DIR/macos/TaskInboxFloat.app" ]]; then
  echo "  - macOS Floating Bubble: Look at the right edge of your screen & menu bar (Spotlight: 'Task Inbox')"
fi
echo "  - Standalone Web URL (while running): http://127.0.0.1:18499/"
echo "  - Data directory: $DATA_DIR"
