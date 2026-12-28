#!/bin/bash
# ═══════════════════════════════════════════════════════════════
#  Start today: the one command to run every day (AJ, 28 Dec).
#      bash ~/Downloads/"Pivot Reversal Strategy"/start_today.command
#  or double-click it in Finder. It starts the app if it is not running (or starts it fresh when
#  it is yesterday's), and every scanner (NIFTY, CRUDE OIL, SENSEX, BANKNIFTY ... and the futures
#  watchlist), so today's strikes, levels and planned trades (entry, SL, targets) are mapped
#  without pressing START on each page. Orders keep their own TEST / LIVE and AUTO-TRADE setting.
#  Safe to run again at any time: a running app is kept, a trade that is open is never restarted.
# ═══════════════════════════════════════════════════════════════
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR" || exit 1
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
    exit 1
fi
"$PYTHON" "$SCRIPT_DIR/start_today.py" "$@"
