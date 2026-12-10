#!/bin/sh
# Stop claude-session-mirror and remove its login item. Session files and the log stay as they are.
set -u
LABEL="local.claude-session-mirror"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
if launchctl print "gui/$(id -u)/$LABEL" >/dev/null 2>&1; then
  echo "Could not stop $LABEL. The plist was left in place: $PLIST"
  exit 1
fi
if ! rm -f "$PLIST" || [ -e "$PLIST" ]; then
  echo "Stopped, but could not remove $PLIST"
  exit 1
fi
echo "Removed. The log stays in: $HOME/Library/Application Support/claude-session-mirror"
