#!/bin/sh
# Stop claude-session-mirror and remove its login item. Session files and the trash folder stay as they are.
set -eu
LABEL="local.claude-session-mirror"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
echo "Removed. Logs and trash stay in: $HOME/Library/Application Support/claude-session-mirror"
