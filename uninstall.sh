#!/bin/sh
# Stop claude-session-mirror and remove its login item. Session files, the log, the ledger and kept
# versions stay in ~/Library/Application Support/claude-session-mirror.
set -u
LABEL="local.claude-session-mirror"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
gone() {  # launchctl print exits 113 when there is no such job; any other failure proves nothing
  launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1
  [ $? -eq 113 ]
}
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
i=0
while [ $i -lt 20 ] && ! gone; do
  sleep 0.5; i=$((i + 1))
done
if ! gone; then
  echo "Could not confirm that $LABEL stopped. The plist was left in place: $PLIST"
  exit 1
fi
if ! rm -f "$PLIST" || [ -e "$PLIST" ]; then
  echo "Stopped, but could not remove $PLIST"
  exit 1
fi
echo "Removed. The log, ledger and kept versions stay in: $HOME/Library/Application Support/claude-session-mirror"
