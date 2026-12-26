#!/bin/bash
# Puts the app on Railway's free plan (no card) so NIFTY + Crude run with the Mac off.
# Run on the Mac (Terminal):
#   bash cloud/railway_deploy.sh <ENGINE_TOKEN>            (from the app folder)
# What it does, with nothing typed by hand:
#   1. installs the Railway command-line tool (Homebrew, or Railway's installer) and signs you in
#      (a browser window opens once)
#   2. links the Railway project whose service is connected to this GitHub repo (it rebuilds
#      by itself when main changes); only if there is none does it upload the code
#   3. copies every key from this folder's .env (and Dhan keys from config.json) into Railway's
#      variables. Values go through stdin: they are never printed or put on a command line.
#   4. restarts it with the keys: python auto_runner.py, in server mode
#      (09:00 START for NIFTY and Crude, 23:30 stop, orders in TEST, data to the web dashboard)
#   5. adds PIVOT_ENGINE_TOKEN to this Mac's .env, so the Mac can take over if the cloud stops
# Run it again any time to update the cloud copy with the newest app and keys.
set -e
TOKEN="${1:-}"
APP="${APP:-$(cd "$(dirname "$0")/.." && pwd)}"
BRANCH="${BRANCH:-main}"
LINK_DIR="$HOME/.pivot_railway_gh"
SERVICE="engine"     # only used when it has to create the project

[ -f "$APP/.env" ] || { echo "❌ No .env in $APP. Run this from the app folder (where .env is)."; exit 1; }
if [ -z "$TOKEN" ]; then
  TOKEN="$(grep -E '^PIVOT_ENGINE_TOKEN=' "$APP/.env" | tail -1 | cut -d= -f2-)"
fi
[ -n "$TOKEN" ] || { echo "❌ Engine token missing: bash cloud/railway_deploy.sh <ENGINE_TOKEN>"; exit 1; }

echo "1/4  Railway command-line tool"
if ! command -v railway >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then brew install railway >/dev/null
  else bash <(curl -fsSL https://railway.com/install.sh) >/dev/null; export PATH="$HOME/.railway/bin:$PATH"; fi
fi
command -v railway >/dev/null 2>&1 || { echo "❌ Railway tool did not install"; exit 1; }
railway whoami >/dev/null 2>&1 || railway login
echo "     signed in as: $(railway whoami 2>/dev/null | tail -1)"

echo "2/4  Railway project"
# Prefer the project whose service is connected to the GitHub repo: it rebuilds by itself
# whenever main changes, so no upload is needed. Falls back to uploading the code.
mkdir -p "$LINK_DIR"; cd "$LINK_DIR"
FOUND="$(railway list --json 2>/dev/null | python3 -c '
import json, subprocess, sys
def walk(o):
    if isinstance(o, dict):
        yield o
        for v in o.values(): yield from walk(v)
    elif isinstance(o, list):
        for v in o: yield from walk(v)
try:
    projects = [p for p in walk(json.load(sys.stdin)) if p.get("id") and p.get("name") and "environments" in p]
except Exception:
    projects = []
pick = None
for p in projects:
    try:
        st = json.loads(subprocess.run(["railway", "status", "-p", p["id"], "-e", "production", "--json"],
                                       capture_output=True, text=True, timeout=60).stdout or "{}")
    except Exception:
        continue
    for n in walk(st):
        src = n.get("source") or {}
        if n.get("serviceName") and "pivotreversal" in str(src.get("repo") or "").lower():
            meta = (n.get("latestDeployment") or {}).get("meta") or {}
            pick = (p["id"], p["name"], n["serviceName"], str(meta.get("branch") or "?"))
            break
    if pick: break
if pick: print("\t".join(pick))
')"
UPLOAD=0
if [ -n "$FOUND" ]; then
  IFS=$'\t' read -r PID PNAME SVC GBRANCH <<<"$FOUND"
  railway link -p "$PID" -e production -s "$SVC" >/dev/null
  echo "     using project \"$PNAME\", service \"$SVC\" (GitHub, branch $GBRANCH)"
  [ "$GBRANCH" = "main" ] || [ "$GBRANCH" = "?" ] || echo "     ⚠ it builds from $GBRANCH; set it to main in the service's Settings → Source"
else
  UPLOAD=1
  echo "     no GitHub-connected project found; uploading the code instead"
  SRC="$(mktemp -d)"
  curl -fsSL "https://codeload.github.com/RaviBhardawaj/PivotReversal/tar.gz/refs/heads/$BRANCH" | tar -xz -C "$SRC" --strip-components=1
  [ -f "$SRC/auto_runner.py" ] && [ -f "$SRC/main.py" ] || { echo "❌ Download incomplete"; exit 1; }
  find "$LINK_DIR" -mindepth 1 -maxdepth 1 ! -name ".railway" -exec rm -rf {} +
  cp -R "$SRC"/. "$LINK_DIR"/; rm -rf "$SRC"
  if ! railway status >/dev/null 2>&1; then
    railway init --name PivotReversal >/dev/null
    railway add --service "$SERVICE" >/dev/null
    railway link -p PivotReversal -s "$SERVICE" >/dev/null 2>&1 || true
  fi
fi
railway status >/dev/null 2>&1 || { echo "❌ Not linked to a Railway project"; exit 1; }

echo "3/4  Keys from .env → Railway variables (values not shown)"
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

echo "4/4  Start"
if [ "$UPLOAD" = 1 ]; then railway up --detach >/dev/null; else railway redeploy -y >/dev/null; fi
grep -q '^PIVOT_ENGINE_TOKEN=' "$APP/.env" || printf '\nPIVOT_ENGINE_TOKEN=%s\n' "$TOKEN" >> "$APP/.env"

echo "     Forward-test trades from your Google Sheet → web report"
IMP="$(mktemp -d)"
for f in cloud_sync.py cloud/import_sheet.py; do
  curl -fsSL "https://raw.githubusercontent.com/RaviBhardawaj/PivotReversal/$BRANCH/$f" -o "$IMP/$(basename "$f")" || true
done
PY="python3"
for p in /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 /usr/local/bin/python3 /opt/homebrew/bin/python3; do
  [ -x "$p" ] && { PY="$p"; break; }
done
PIVOT_APP="$APP" "$PY" "$IMP/import_sheet.py" || echo "     (report import skipped; run again later)"
rm -rf "$IMP"
echo ""
echo "✅ Deployed. Railway builds it in 2-3 minutes, then the engine waits for 09:00 on trading days."
echo "   Web dashboard: https://pivotreversal.pages.dev   ·   Railway: https://railway.com/dashboard"
echo "   Your Mac's auto mode (if on) now waits while the cloud copy runs, and takes over if it stops."
