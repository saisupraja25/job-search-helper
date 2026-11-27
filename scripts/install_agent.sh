#!/bin/bash
# Runs agent.py every hour on this Mac (while it's awake; a run missed during sleep happens on wake).
# Output goes to logs/agent.log. Remove with scripts/uninstall_agent.sh.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
LABEL="com.jobsearchhelper.agent"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

[ -x "$PY" ] || { echo "Missing $PY. Set up the venv first (see README)."; exit 1; }
grep -q '^MONGODB_URI=' "$ROOT/.env" 2>/dev/null || { echo "Add MONGODB_URI to $ROOT/.env first."; exit 1; }
mkdir -p "$ROOT/logs" "$HOME/Library/LaunchAgents"

cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$PY</string><string>$ROOT/agent.py</string></array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>StartInterval</key><integer>3600</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$ROOT/logs/agent.log</string>
  <key>StandardErrorPath</key><string>$ROOT/logs/agent.log</string>
  <key>ProcessType</key><string>Background</string>
</dict>
</plist>
PLIST

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed. The agent runs now and then every hour. Watch it with:  tail -f \"$ROOT/logs/agent.log\""
