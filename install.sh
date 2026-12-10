#!/bin/sh
# Install claude-session-mirror as a login item (launchd user agent) that runs the mirror every 5 seconds.
# It never starts, quits or opens the Claude app. Run it again after moving this folder.
set -eu
DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="local.claude-session-mirror"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DATA="$HOME/Library/Application Support/claude-session-mirror"

echo "Checking that the mirror can read your Claude data..."
/usr/bin/python3 "$DIR/claude_session_mirror.py" --status || { echo "Not installed: the check above failed."; exit 1; }

mkdir -p "$HOME/Library/LaunchAgents" "$DATA"
/usr/bin/python3 - "$PLIST" "$LABEL" "$DIR/claude_session_mirror.py" "$DATA/errors.log" <<'PY'
import plistlib, sys
plist, label, script, err = sys.argv[1:]
with open(plist, "wb") as f:
    plistlib.dump({
        "Label": label,
        "ProgramArguments": ["/usr/bin/python3", script, "--loop", "5"],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "ProcessType": "Background",
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": err,
    }, f)
PY
plutil -lint "$PLIST" >/dev/null
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
sleep 1
if launchctl print "gui/$(id -u)/$LABEL" 2>/dev/null | grep -q "state = running"; then
  echo "Installed and running. Log: $DATA/mirror.log"
else
  echo "Installed, but launchd does not report it running yet. Check: launchctl print gui/$(id -u)/$LABEL"
  exit 1
fi
