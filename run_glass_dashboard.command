#!/bin/bash
# ═══════════════════════════════════════════════════════════════
#  Glass Dashboard — the project's web dashboard, on its own.
#  Double-click in Finder. Opens http://127.0.0.1:8780 in your browser.
#  The app's only launcher on the Mac (the old option-chain window is gone).
# ═══════════════════════════════════════════════════════════════
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"
echo -e "\033]0;Trap Reversal — Glass Dashboard\007"

PYTHON=""
for p in \
    "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3" \
    "/Library/Frameworks/Python.framework/Versions/3.11/bin/python3" \
    "/usr/local/bin/python3" \
    "/opt/homebrew/bin/python3" \
    "$(which python3 2>/dev/null)"; do
    if [ -n "$p" ] && [ -x "$p" ]; then PYTHON="$p"; break; fi
done
if [ -z "$PYTHON" ]; then
    echo "❌  Python 3 not found. Install it from https://www.python.org/downloads/"
    read -r -p "Press Enter to exit..."; exit 1
fi
if [ ! -f "$SCRIPT_DIR/.env" ]; then
    echo "⚠️  .env file not found in $SCRIPT_DIR (Angel One keys are needed)."
    read -r -p "Press Enter to exit..."; exit 1
fi
if pgrep -f "Options-angel_live-ok.py" >/dev/null 2>&1; then
    echo "⚠️  The Python launcher (Options-angel_live-ok.py) is running."
    echo "    The dashboard opens, but START and AUTO-TRADE stay blocked until you close the launcher."
    echo ""
fi
# Auto mode already runs the app (every symbol) on this Mac: don't start a second copy (it would log
# in to Dhan again and double the feed, sheet and orders). Open the running dashboard instead.
if curl -s -m 3 "http://127.0.0.1:${GLASS_DASHBOARD_PORT:-8780}/api/health" 2>/dev/null | grep -q '"ok"'; then
    echo "  ✅ The app is already running (auto mode). Opening its dashboard: http://127.0.0.1:${GLASS_DASHBOARD_PORT:-8780}/"
    open "http://127.0.0.1:${GLASS_DASHBOARD_PORT:-8780}/" 2>/dev/null
    read -r -t 15 -p "  (this window closes by itself)"; exit 0
fi
# START by itself (AJ, 28 Dec): every enabled symbol's scanner starts at 09:00 IST on a trading day,
# or at once when the app starts later in a session (also after an update or crash restart), so
# the strikes, levels and planned trades are mapped without pressing START on each page.
# Only START: orders keep their own TEST / LIVE and AUTO-TRADE setting. GLASS_AUTOSTART=0 turns it off.
GLASS_AUTOSTART="${GLASS_AUTOSTART:-1}"; export GLASS_AUTOSTART
echo "  Python : $PYTHON ($("$PYTHON" --version 2>&1))"
echo "  URL    : http://127.0.0.1:${GLASS_DASHBOARD_PORT:-8780}/"
[ "$GLASS_AUTOSTART" = "1" ] && echo "  START  : by itself at ${GLASS_AUTOSTART_AT:-09:00} IST on a trading day (at once later in a session)"
echo ""
# caffeinate keeps the Mac awake while the dashboard runs (same as the launcher).
# A crash or freeze (exit code != 0) restarts it after 5 s; Ctrl+C ends it.
while true; do
    caffeinate -dimsu "$PYTHON" glass_server.py
    CODE=$?
    if [ $CODE -eq 0 ] || [ $CODE -eq 130 ]; then break; fi
    echo "  ⚠️  Dashboard exited with code $CODE at $(date '+%H:%M:%S'), restarting in 5 s (Ctrl+C to stop)"
    GLASS_NO_BROWSER=1; export GLASS_NO_BROWSER
    sleep 5
done
echo ""
read -r -p "  Glass dashboard stopped. Press Enter to close this window..."
