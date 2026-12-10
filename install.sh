#!/bin/sh
# Install claude-session-mirror as a login item (launchd user agent) that runs the mirror every 5 seconds.
# It never starts, quits or opens the Claude app. The job runs its own copy of the script from
# ~/Library/Application Support/claude-session-mirror/, so this folder can live anywhere (also in
# Documents or Desktop, which macOS protects from background jobs). Run it again after updating.
set -eu
DIR="$(cd "$(dirname "$0")" && pwd)"
LABEL="local.claude-session-mirror"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DATA="$HOME/Library/Application Support/claude-session-mirror"

echo "Checking that the mirror can read your Claude data..."
/usr/bin/python3 "$DIR/claude_session_mirror.py" --status || { echo "Not installed: the check above failed."; exit 1; }

mkdir -p "$HOME/Library/LaunchAgents" "$DATA"
chmod 700 "$DATA"
touch "$DATA/errors.log" && chmod 600 "$DATA/errors.log"
PROG="$DATA/claude_session_mirror.py"
cp "$DIR/claude_session_mirror.py" "$PROG.new"
chmod 600 "$PROG.new"
NEW="$PLIST.new"
/usr/bin/python3 - "$NEW" "$LABEL" "$DATA/claude_session_mirror.py" "$DATA/errors.log" <<'PY'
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
        "Umask": 0o077,
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": err,
    }, f)
PY
plutil -lint "$NEW" >/dev/null || { rm -f "$NEW"; echo "Not installed: the generated plist is invalid."; exit 1; }

# Swap in the new job; if anything fails, put the old one back.
rollback() {
  echo "$1"
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  i=0
  while [ $i -lt 20 ] && launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; do
    sleep 0.5; i=$((i + 1))
  done
  if [ -f "$PROG.old" ]; then mv "$PROG.old" "$PROG"; else rm -f "$PROG"; fi
  if [ -n "$OLD" ]; then
    mv "$OLD" "$PLIST" && launchctl bootstrap "gui/$(id -u)" "$PLIST" && echo "The previous job was restored."
  else
    rm -f "$PLIST"
  fi
  exit 1
}
OLD=""
if [ -f "$PLIST" ]; then OLD="$PLIST.old"; cp -p "$PLIST" "$OLD"; fi
if [ -f "$PROG" ]; then cp -p "$PROG" "$PROG.old"; fi
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
# bootout returns before the job is gone; loading again too early fails with error 5
i=0
while [ $i -lt 20 ] && launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; do
  sleep 0.5; i=$((i + 1))
done
mv "$NEW" "$PLIST" || rollback "Could not put the new plist in place."
mv "$PROG.new" "$PROG" || rollback "Could not put the new program in place."
launchctl bootstrap "gui/$(id -u)" "$PLIST" || rollback "Could not load the new job."
i=0
while [ $i -lt 30 ] && ! launchctl print "gui/$(id -u)/$LABEL" 2>/dev/null | grep -q "state = running"; do
  sleep 1; i=$((i + 1))
done
launchctl print "gui/$(id -u)/$LABEL" 2>/dev/null | grep -q "state = running" \
  || rollback "The new job did not start. Check $DATA/errors.log."
if [ -n "$OLD" ]; then rm -f "$OLD"; fi
rm -f "$PROG.old"
echo "Installed and running. Log: $DATA/mirror.log"
