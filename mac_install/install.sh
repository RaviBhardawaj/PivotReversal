#!/bin/bash
# One-step update for the Pivot Reversal app on the Mac.
#   curl -fsSL https://raw.githubusercontent.com/RaviBhardawaj/PivotReversal/main/mac_install/install.sh | bash
# It installs the whole app from the GitHub archive (codeload.github.com). If raw.githubusercontent.com
# is blocked by the ISP, start it from the archive instead (SRC = unpacked folder):
#   T=$(mktemp -d) && curl -fsSL https://codeload.github.com/RaviBhardawaj/PivotReversal/tar.gz/refs/heads/main | tar -xz -C "$T" --strip-components=1 && SRC="$T" bash "$T/mac_install/install.sh"
# Use the Glass dashboard only (./run_glass_dashboard.command); the old launcher (run.sh,
# run_option_chain.command) is closed by this update.
# Installs (incl. S1-first BUY: S1 first try, S2 second try): advanced strategy removed (fixes the startup crash), faster dashboards,
# current-expiry orders only, strike deletes that stick until Restore, and the redesigned
# glass dashboard (live trades panel, current-expiry watchlist), and unfilled smart-limit
# entries chased (step to the ask, then MARKET), and the S1 continuation BUY (17 Nov):
# the S2 structure is also traded at S1 when price pulls back only to S1 and S2 is untouched.
# Strike levels without a Dhan data plan (2 Dec): the day's candle is rebuilt from Angel One
# Strike levels from NSE (7 Dec): after the close, NSE's own day quote builds tomorrow's levels when Angel
# refuses and Dhan has no data plan; SmartApi no longer writes the API key / IP into the log.
# 1-minute candles when the daily candle is not out yet; Dhan (DH-902, free plan) is skipped for 6 hours.
# Dhan + Angel only (20 Dec): NSE and Yahoo removed. Live prices, strike levels and the 15M/1H index
# pivots come from Dhan first and Angel One as the backup; 4 BUY strikes per timeframe (2 CE + 2 PE);
# SELL strikes hidden until SELL is switched on in Entry levels. Installs requirements.txt.
# Setup insights (5 Dec): ATM/near-ITM strike highlights (rising, rejected at P, held P), index liquidity
# sweeps of prior highs/lows and a daily report at 15:35 (reports/daily_DATE.json + .md).
# Entry levels (5 Dec): CE BUY / PE BUY at S1 (default), S2, S1 then S2, or off; SELL at R2, R1 or off,
# set on the glass dashboard (card "Entry levels").
# Crude Oil (21 Dec): MCX Crude Oil options with the same strategy, in the same dashboard (NIFTY / CRUDE OIL
# switch in the header; Crude's engine runs next to NIFTY's on port 8781 with its own trades and orders).
# Web version removed (28 Dec): the app runs on this Mac only; old web files and .env web settings
# are moved to the backup folder.
# Production clean-up (28 Dec): the old option-chain window's launchers (run.sh, run_option_chain.command)
# and finished one-off fix scripts are moved to the backup; main.py (the old cloud server's
# placeholder, removed once the Railway project was deleted) too. User scripts find the app's Python themselves (app_python.py).
# AI analyst removed (28 Dec): ai_analyst.py and its demo go to the backup; the top boxes show today's
# forward-test trades in TEST (broker OFF) and the real Dhan orders in LIVE.
# Every replaced file is backed up first; advanced_strategy* files are moved to the backup.
# One square-off (1 Jan 2027), TEST and LIVE alike: NSE / BSE 15:00, Crude 23:00 (30 min before an MCX
# early close). CLOSE_DAY=YYYY-MM-DD [CLOSE_AT="MCX=17:00"] also closes that day's TEST trades left open.
set -e
APP="${APP:-$HOME/Downloads/Pivot Reversal Strategy}"
BRANCH="${BRANCH:-main}"

mkdir -p "$APP"
cd "$APP" || { echo "Folder not found: $APP"; exit 1; }
echo "Updating: $APP"

# 1. Get the whole app (GitHub archive from codeload.github.com, which works where
#    raw.githubusercontent.com is blocked); change nothing unless it arrived and compiles.
if [ -z "$SRC" ]; then
  SRC="$(mktemp -d)"
  curl -fsSL "https://codeload.github.com/RaviBhardawaj/PivotReversal/tar.gz/refs/heads/$BRANCH" | tar -xz -C "$SRC" --strip-components=1 \
    || curl -fsSL "https://github.com/RaviBhardawaj/PivotReversal/archive/refs/heads/$BRANCH.tar.gz" | tar -xz -C "$SRC" --strip-components=1 \
    || { command -v gh >/dev/null && curl -fsSL -H "Authorization: Bearer $(gh auth token)" "https://api.github.com/repos/RaviBhardawaj/PivotReversal/tarball/$BRANCH" | tar -xz -C "$SRC" --strip-components=1; } \
    || { echo "Download failed. Nothing was changed."; exit 1; }
fi
[ -f "$SRC/Options-angel_live-ok.py" ] || { echo "Download looks incomplete. Nothing was changed."; exit 1; }
# Every app file, minus old snapshots, Windows-only files and repo settings. Your own settings
# (.json files already in the folder), .env, credentials.json and token.pickle are never replaced.
ALL=()
while IFS= read -r -d '' f; do
  f="${f#./}"
  case "$f" in
    "PIVOT PROJECT FINAL BACKUP"/*|windows_install/*|.github/*|.vscode/*|LiveOptionChain.app/*|*.bat|.git/*) continue;;
    .env|credentials.json|token.pickle) continue;;
    *.csv|*.pkl|*.pickle|*.log|*.pyc|*__pycache__/*|instances/*|reports/*|_backup_*|.DS_Store) continue;;   # your data stays
  esac
  case "$f" in *.json) [ -e "$APP/$f" ] && continue;; esac
  ALL+=("$f")
done < <(cd "$SRC" && find . -type f -print0)
TMP="$SRC"
PY="$(command -v python3)"
for p in /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 /Library/Frameworks/Python.framework/Versions/3.11/bin/python3; do [ -x "$p" ] && PY="$p" && break; done
for f in Options-angel_live-ok.py glass_server.py glass_dashboard.py trading_calendar.py headless_tk.py brokers/engine.py; do
  "$PY" -m py_compile "$TMP/$f" || { echo "Check failed: $f. Nothing was changed."; exit 1; }
done

# Packages for the Dhan + Angel data (websocket-client and certifi for the Dhan live feed).
"$PY" -m pip install --quiet -r "$TMP/requirements.txt" || "$PY" -m pip install --quiet --user -r "$TMP/requirements.txt" \
  || echo "Note: some packages did not install; run: $PY -m pip install -r requirements.txt"


# 2. Back up, then install.
BK="_backup_$(date +%Y%m%d_%H%M%S)_oneclick"
mkdir -p "$BK"
for f in "${ALL[@]}"; do
  if [ -e "$f" ]; then
    cmp -s "$f" "$TMP/$f" && continue      # unchanged
    mkdir -p "$BK/$(dirname "$f")"; cp -p "$f" "$BK/$f"
  fi
  mkdir -p "$(dirname "$f")"; cp "$TMP/$f" "$f"
done
chmod +x ./*.command 2>/dev/null || true
if [ ! -f .env ] && [ -f .env.example ]; then
  cp .env.example .env
  echo "Created .env: fill in your Angel One / Dhan keys (or copy .env, credentials.json, token.pickle from your other Mac)."
fi
# tests/test_feed_failover.py tested a Dhan backup feed that is not in this app: it can only fail.
# Launch clean-up (22 Dec): old one-off scripts and the old 8055 web dashboard, no longer in the app
# (order.py placed sample Dhan orders).
for f in order.py "live_market_data Dhan.py" replay_s1_continuation.py changes_20261007.md web_server.py web run_web.sh tests/test_eod_plan_expiries.py run_crude_dashboard.command "Start Crude Oil.bat" nse_feed.py tests/test_nse_feed.py advanced_strategy advanced_strategy_* tests/test_advanced_strategy.py tests/test_feed_failover.py tests/test_buy_at_s1_only.py; do
  [ -e "$f" ] && mv "$f" "$BK/" && echo "Moved $f to $BK/"
done
# Web version removed (28 Dec): the web dashboard, database sync and cloud server files, and their
# settings in .env (the old .env is kept in the backup folder). Dhan and Angel keys are untouched.
for f in cloud cloud_sync.py main.py .python-version railway.json tests/test_cloud_sync.py tests/test_dhan_token_store.py .autopilot_off; do
  [ -e "$f" ] && mv "$f" "$BK/" && echo "Moved $f to $BK/ (web version removed)"
done
# AI analyst removed (28 Dec)
for f in ai_analyst.py tests/run_insights_demo.py; do
  [ -e "$f" ] && mkdir -p "$BK/$(dirname "$f")" && mv "$f" "$BK/$f" && echo "Moved $f to $BK/ (AI analyst removed)"
done
if [ -f .env ] && grep -qE '^(PIVOT_CLOUD|PIVOT_ENGINE_TOKEN|PIVOT_WEB_ALLOW_LIVE|PIVOT_SERVER|SUPABASE_)' .env; then
  cp -p .env "$BK/.env"
  grep -vE '^(PIVOT_CLOUD|PIVOT_ENGINE_TOKEN|PIVOT_WEB_ALLOW_LIVE|PIVOT_SERVER|SUPABASE_)' "$BK/.env" > .env
  echo "Removed the web dashboard settings from .env (copy of the old one: $BK/.env)"
fi
echo "Installed ${#ALL[@]} files (from GitHub $BRANCH)."
echo "Installed. Old files are in: $APP/$BK"

# 3. The old Python launcher (Options-angel_live-ok.py window) is replaced by the Glass dashboard:
#    close it and its restart loop (run.sh / run_option_chain.command) first, so it doesn't come back
#    and the dashboard doesn't show "The Python launcher is running".
LOOPS='run_option_chain[.]command|(^|[ /])run[.]sh( |$)'
if pgrep -f "$LOOPS" >/dev/null || pgrep -f "[Pp]ython.*Options-angel_live-ok.py" >/dev/null; then
  pkill -f "$LOOPS" || true                                  # the restart loop first
  sleep 1
  pkill -f "[Pp]ython.*Options-angel_live-ok.py" || true     # then the launcher itself
  sleep 2
  pkill -9 -f "[Pp]ython.*Options-angel_live-ok.py" 2>/dev/null || true
  echo "Closed the old Python launcher and its restart loop. Use the Glass dashboard from now on."
fi

# Production clean-up (28 Dec): the old window's launchers and finished one-off fix scripts.
# Moved after the launcher is closed, so a running run.sh loop is stopped first.
for f in run.sh run_option_chain.command redo_today_s1.py backfill_missed_entries.py tests/test_backfill_expiries.py; do
  [ -e "$f" ] && mv "$f" "$BK/" && echo "Moved $f to $BK/ (no longer used)"
done

# Restart the dashboard with the new files, and START every scanner again (28 Dec).
AUTO=0
launchctl list com.pivotreversal.auto >/dev/null 2>&1 && AUTO=1
WAS_RUNNING=0
if pgrep -f "glass_server[.]py" >/dev/null || pgrep -f "run_glass_dashboard[.]command" >/dev/null; then
  WAS_RUNNING=1
  # The running window's loop is the old run_glass_dashboard.command: stop it too, so the app
  # comes back from the new one (which presses START by itself) in a new Terminal window
  [ "$AUTO" = "1" ] || pkill -f "run_glass_dashboard[.]command" || true
  pkill -INT -f "glass_server[.]py" || true
  for _ in $(seq 1 30); do
    pgrep -f "glass_server[.]py" >/dev/null || break
    sleep 2
  done
  pkill -9 -f "glass_server[.]py" 2>/dev/null || true
  sleep 1
fi
# With the app stopped: close the TEST trades of CLOSE_DAY left open after their market's close
# (1 Jan 2027: CLOSE_DAY=2027-01-01 CLOSE_AT="MCX=17:00"). LIVE trades are only listed.
if [ -n "$CLOSE_DAY" ]; then
  _AT=(); for x in $CLOSE_AT; do _AT+=(--at "$x"); done
  "$PY" "$APP/close_day_trades.py" --date "$CLOSE_DAY" "${_AT[@]}" || echo "Closing the trades of $CLOSE_DAY did not finish: see above."
fi
if [ "$AUTO" = "1" ]; then
  # Auto mode runs the app: it starts it again within a minute (and it presses START by itself)
  echo "Auto mode: the app restarts by itself with the new files in about a minute."
elif [ "$WAS_RUNNING" = "1" ]; then
  echo "Restarting the app with the new files..."
  open "$APP/run_glass_dashboard.command"
else
  open "$APP/run_glass_dashboard.command"
  echo "Started ./run_glass_dashboard.command in a new Terminal window."
fi
# Wait for it, then check every symbol's scanner (START where the market is open, levels mapped
# before 09:00) and show the planned trades. Never restarts it again, never changes TEST / LIVE.
sleep 8
"$PY" "$APP/start_today.py" --after-update || echo "Check the Glass Dashboard Terminal window."
echo ""
echo "Every day from now on, run:   bash ~/Downloads/\"Pivot Reversal Strategy\"/start_today.command"
