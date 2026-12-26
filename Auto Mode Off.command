#!/bin/bash
# Mac: turns auto mode off (the app no longer starts by itself).
PLIST="$HOME/Library/LaunchAgents/com.pivotreversal.auto.plist"
launchctl unload -w "$PLIST" 2>/dev/null; rm -f "$PLIST"
echo "Auto mode is OFF."
read -r -p "Press Enter to close..."
