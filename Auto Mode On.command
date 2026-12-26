#!/bin/bash
# Mac: double-click once. The app then runs by itself every trading day (NIFTY + CRUDE OIL):
# starts 08:45 IST, presses START at 09:00 (WebSocket + strike mapping), stops at 23:30, and sends
# everything to the web dashboard. It starts again by itself after a restart or login.
# Turn it off with "Auto Mode Off.command".
DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON=""
for p in /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
         /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
         /usr/local/bin/python3 /opt/homebrew/bin/python3 "$(which python3 2>/dev/null)"; do
    if [ -n "$p" ] && [ -x "$p" ]; then PYTHON="$p"; break; fi
done
[ -z "$PYTHON" ] && { echo "Python 3 not found. Install it from https://www.python.org/downloads/"; read -r; exit 1; }
PLIST="$HOME/Library/LaunchAgents/com.pivotreversal.auto.plist"
mkdir -p "$HOME/Library/LaunchAgents" "$DIR/logs"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.pivotreversal.auto</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/caffeinate</string><string>-ims</string>
    <string>$PYTHON</string><string>$DIR/auto_runner.py</string>
  </array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$DIR/logs/auto_runner.out</string>
  <key>StandardErrorPath</key><string>$DIR/logs/auto_runner.out</string>
</dict></plist>
PL
launchctl unload "$PLIST" 2>/dev/null
launchctl load -w "$PLIST" && echo "✅ Auto mode is ON. The app runs by itself every trading day, 09:00 to 23:30." \
                            || echo "❌ Could not turn on auto mode."
echo "   Keep the Mac plugged in and online. The lid can be closed only with an external screen."
echo "   Logs: $DIR/logs/<date>/engine.log"
read -r -p "Press Enter to close..."
