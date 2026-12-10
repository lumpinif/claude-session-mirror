#!/bin/sh
# Install claude-session-mirror as a login item (launchd user agent).
# It runs the mirror every 5 seconds. It never starts, quits or opens the Claude app.
set -eu
DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="local.claude-session-mirror"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DATA="$HOME/Library/Application Support/claude-session-mirror"
mkdir -p "$HOME/Library/LaunchAgents" "$DATA"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/python3</string>
    <string>$DIR/claude_session_mirror.py</string>
    <string>--loop</string>
    <string>5</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>/dev/null</string>
  <key>StandardErrorPath</key><string>$DATA/errors.log</string>
</dict>
</plist>
PLIST
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed. Status:"
/usr/bin/python3 "$DIR/claude_session_mirror.py" --status
