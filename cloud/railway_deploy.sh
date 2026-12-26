#!/bin/bash
# Puts the app on Railway's free plan (no card) so NIFTY + Crude run with the Mac off.
# Run on the Mac (Terminal):
#   bash cloud/railway_deploy.sh <ENGINE_TOKEN>            (from the app folder)
# What it does, with nothing typed by hand:
#   1. installs the Railway command-line tool (Homebrew, or Railway's installer) and signs you in
#      (a browser window opens once)
#   2. links your Railway project (the one whose name has "pivot"; creates "PivotReversal" only if
#      there is none)
#   3. copies every key from this folder's .env (and Dhan keys from config.json) into Railway's
#      variables. Values go through stdin: they are never printed or put on a command line.
#   4. uploads the latest app from GitHub and starts it: python auto_runner.py, in server mode
#      (09:00 START for NIFTY and Crude, 23:30 stop, orders in TEST, data to the web dashboard)
#   5. adds PIVOT_ENGINE_TOKEN to this Mac's .env, so the Mac can take over if the cloud stops
# Run it again any time to update the cloud copy with the newest app and keys.
set -e
TOKEN="${1:-}"
APP="${APP:-$(cd "$(dirname "$0")/.." && pwd)}"
BRANCH="${BRANCH:-main}"
LINK_DIR="$HOME/.pivot_railway"
SERVICE="engine"     # only used when it has to create the project

[ -f "$APP/.env" ] || { echo "❌ No .env in $APP. Run this from the app folder (where .env is)."; exit 1; }
if [ -z "$TOKEN" ]; then
  TOKEN="$(grep -E '^PIVOT_ENGINE_TOKEN=' "$APP/.env" | tail -1 | cut -d= -f2-)"
fi
[ -n "$TOKEN" ] || { echo "❌ Engine token missing: bash cloud/railway_deploy.sh <ENGINE_TOKEN>"; exit 1; }

echo "1/5  Railway command-line tool"
if ! command -v railway >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then brew install railway >/dev/null
  else bash <(curl -fsSL https://railway.com/install.sh) >/dev/null; export PATH="$HOME/.railway/bin:$PATH"; fi
fi
command -v railway >/dev/null 2>&1 || { echo "❌ Railway tool did not install"; exit 1; }
railway whoami >/dev/null 2>&1 || railway login
echo "     signed in as: $(railway whoami 2>/dev/null | tail -1)"

echo "2/5  Latest app from GitHub ($BRANCH)"
mkdir -p "$LINK_DIR"
SRC="$(mktemp -d)"
curl -fsSL "https://codeload.github.com/RaviBhardawaj/PivotReversal/tar.gz/refs/heads/$BRANCH" | tar -xz -C "$SRC" --strip-components=1
[ -f "$SRC/auto_runner.py" ] && [ -f "$SRC/railway.json" ] || { echo "❌ Download incomplete"; exit 1; }
# keep Railway's link (.railway) and replace the code
find "$LINK_DIR" -mindepth 1 -maxdepth 1 ! -name ".railway" -exec rm -rf {} +
cp -R "$SRC"/. "$LINK_DIR"/
rm -rf "$SRC"
cd "$LINK_DIR"

echo "3/5  Railway project"
if ! railway status >/dev/null 2>&1; then
  # Use the project you already made on Railway (its name has "pivot"), never a second one
  PID="$(railway list --json 2>/dev/null | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    sys.exit(0)
items = d if isinstance(d, list) else (d.get("projects") or d.get("data") or [])
for p in items:
    p = p.get("node", p) if isinstance(p, dict) else {}
    if "pivot" in str(p.get("name", "")).lower():
        print(p.get("id", "")); break
')"
  if [ -n "$PID" ]; then
    echo "     found your Railway project; pick its service if asked"
    railway link -p "$PID"
  else
    railway init --name PivotReversal >/dev/null
    railway add --service "$SERVICE" >/dev/null
    railway link -p PivotReversal -s "$SERVICE" >/dev/null 2>&1 || true
    echo "     created project PivotReversal, service $SERVICE"
  fi
else
  echo "     using the linked project"
fi
railway status >/dev/null 2>&1 || { echo "❌ Not linked to a Railway project"; exit 1; }

echo "4/5  Keys from .env → Railway variables (values not shown)"
APP_DIR="$APP" ENGINE_TOKEN="$TOKEN" python3 - <<'PY'
import json, os, subprocess
app = os.environ["APP_DIR"]
vals = {}
for line in open(os.path.join(app, ".env"), encoding="utf-8", errors="ignore"):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    k, v = line.split("=", 1)
    k, v = k.strip(), v.strip()
    k = k[7:].strip() if k.startswith("export ") else k
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    # never copied: anything that would allow LIVE orders or change how the server runs
    if k and v and k not in ("PIVOT_FORCE_LOCAL", "PIVOT_SERVER", "GLASS_DASHBOARD_PORT", "PIVOT_FORCE_TEST",
                             "PIVOT_WEB_ALLOW_LIVE", "PIVOT_RUN_FROM", "PIVOT_RUN_UNTIL", "GLASS_AUTOSTART_AT"):
        vals[k] = v
try:   # Dhan keys kept in config.json instead of .env
    cfg = json.load(open(os.path.join(app, "config.json")))
    for k, c in (("DHAN_CLIENT_ID", "client_id"), ("DHAN_PIN", "pin"), ("DHAN_TOTP_SECRET", "totp_secret")):
        if not vals.get(k) and cfg.get(c):
            vals[k] = str(cfg[c]).strip()
except Exception:
    pass
vals.update({"PIVOT_ENGINE_TOKEN": os.environ["ENGINE_TOKEN"], "PIVOT_SERVER": "1", "PIVOT_FORCE_TEST": "1",
             "PIVOT_KEEP_SYMBOLS": "NIFTY,CRUDEOIL", "TZ": "Asia/Kolkata", "PYTHONUNBUFFERED": "1"})
bad = []
for k, v in vals.items():
    r = subprocess.run(["railway", "variable", "set", k, "--stdin", "--skip-deploys"],
                       input=v, text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if r.returncode:
        bad.append(k)
print(f"     {len(vals) - len(bad)} keys set" + (f"; not set: {', '.join(bad)}" if bad else ""))
names = sorted(vals)
print("     names only: " + ", ".join(n for n in names))
PY

echo "5/5  Upload and start"
railway up --detach >/dev/null
grep -q '^PIVOT_ENGINE_TOKEN=' "$APP/.env" || printf '\nPIVOT_ENGINE_TOKEN=%s\n' "$TOKEN" >> "$APP/.env"
echo ""
echo "✅ Deployed. Railway builds it in 2-3 minutes, then the engine waits for 09:00 on trading days."
echo "   Web dashboard: https://pivotreversal.pages.dev   ·   Railway: https://railway.com/dashboard"
echo "   Your Mac's auto mode (if on) now waits while the cloud copy runs, and takes over if it stops."
