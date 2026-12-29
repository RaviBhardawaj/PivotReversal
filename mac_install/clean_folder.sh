#!/bin/bash
# Clean the app folder: keep only the app's code (exactly what is on GitHub main) plus your own
# data, keys and settings. Everything else (old scripts, update packages, zips, screenshots,
# _backup_* folders, __pycache__) is MOVED, not deleted, to a folder next to the app:
#   ~/Downloads/Pivot Reversal old files <date>/        (with restore.sh to put it all back)
# Run it after the update (install.sh):
#   curl -fsSL https://raw.githubusercontent.com/RaviBhardawaj/PivotReversal/main/mac_install/clean_folder.sh | bash
# Kept, always: every file on GitHub main, .env and other dot files (.venv, .dhan_token, ...),
# credentials.json, token.pickle, all .json / .csv / .pkl / .pickle / .log / .txt data files, and
# the logs/, reports/ and instances/ folders. Afterwards it compiles the app and runs every test;
# if the app does not compile, everything is moved back on its own.
# Options: CLEAN_YES=1 skips the question. APP=/path/to/folder for another folder.
set -e
APP="${APP:-$HOME/Downloads/Pivot Reversal Strategy}"
BRANCH="${BRANCH:-main}"
cd "$APP" || { echo "Folder not found: $APP"; exit 1; }
echo "Cleaning: $APP"

PY="$(command -v python3)"
for p in /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 /Library/Frameworks/Python.framework/Versions/3.11/bin/python3; do [ -x "$p" ] && PY="$p" && break; done
[ -n "$PY" ] || { echo "python3 not found. Nothing was changed."; exit 1; }

# 1. The list of app files: GitHub main, downloaded fresh.
if [ -z "$SRC" ]; then
  SRC="$(mktemp -d)"
  curl -fsSL "https://codeload.github.com/RaviBhardawaj/PivotReversal/tar.gz/refs/heads/$BRANCH" | tar -xz -C "$SRC" --strip-components=1 \
    || curl -fsSL "https://github.com/RaviBhardawaj/PivotReversal/archive/refs/heads/$BRANCH.tar.gz" | tar -xz -C "$SRC" --strip-components=1 \
    || { command -v gh >/dev/null && curl -fsSL -H "Authorization: Bearer $(gh auth token)" "https://api.github.com/repos/RaviBhardawaj/PivotReversal/tarball/$BRANCH" | tar -xz -C "$SRC" --strip-components=1; } \
    || { echo "Download failed. Nothing was changed."; exit 1; }
fi
[ -f "$SRC/Options-angel_live-ok.py" ] || { echo "Download looks incomplete. Nothing was changed."; exit 1; }
[ -f "$APP/Options-angel_live-ok.py" ] || { echo "This folder has no Options-angel_live-ok.py; is it the app folder? Nothing was changed."; exit 1; }

OUT="$(dirname "$APP")/Pivot Reversal old files $(date +%Y%m%d_%H%M%S)"
LIST="$(mktemp)"

# 2. What would be moved (decided in Python: same rules on every Mac, names with spaces are safe).
"$PY" - "$APP" "$SRC" "$LIST" <<'PYEOF'
import os, sys
app, src, out = sys.argv[1:4]
code = set()
for root, dirs, files in os.walk(src):
    for f in files:
        code.add(os.path.relpath(os.path.join(root, f), src))
KEEP_DIRS = {"logs", "reports", "instances", "futures_lab", ".venv", "venv", ".git"}
DATA_EXT = (".json", ".csv", ".pkl", ".pickle", ".log", ".txt", ".env")
JUNK_DIRS = ("__pycache__",)
moves = []
def junk_dir(rel):
    parts = rel.split(os.sep)
    return any(p in JUNK_DIRS or p.startswith("_backup") for p in parts)
for root, dirs, files in os.walk(app):
    rel_root = os.path.relpath(root, app)
    rel_root = "" if rel_root == "." else rel_root
    top = rel_root.split(os.sep)[0] if rel_root else ""
    if top in KEEP_DIRS or (top.startswith(".") and top != ""):
        dirs[:] = []
        continue
    keep_dirs = []
    for d in dirs:
        rel = os.path.join(rel_root, d)
        if junk_dir(rel):
            moves.append(rel)                       # whole folder: _backup_*, __pycache__
        elif (not rel_root and (d in KEEP_DIRS or d.startswith("."))) or d.endswith(".app"):
            continue                                 # data / hidden / macOS app bundle: untouched
        elif not any(c == rel or c.startswith(rel + os.sep) for c in code) and not rel_root:
            # a top-level folder with no app file in it: move it, unless it only holds data files
            data_only = all(f.lower().endswith(DATA_EXT) for _, _, fs in os.walk(os.path.join(app, rel)) for f in fs)
            if data_only and any(os.scandir(os.path.join(app, rel))):
                continue
            moves.append(rel)
        else:
            keep_dirs.append(d)
    dirs[:] = keep_dirs
    for f in files:
        rel = os.path.join(rel_root, f)
        if rel in code:
            continue
        if f == ".DS_Store":
            moves.append(rel); continue
        if f.startswith(".") or f.lower().endswith(DATA_EXT) or ".pickle" in f or f.endswith(".tmp"):
            continue                                  # keys, tokens, settings, trades, caches, logs
        moves.append(rel)
with open(out, "w") as fh:
    for m in sorted(set(moves)):
        fh.write(m + "\n")
PYEOF

N=$(grep -c . "$LIST" || true)
if [ "$N" = "0" ]; then
  echo "Nothing to clean: the folder already holds only the app and your data."
  exit 0
fi
echo ""
echo "These $N item(s) are not part of the app and will be MOVED to:"
echo "  $OUT"
sed 's/^/   - /' "$LIST"
echo ""
echo "Kept: all app files from GitHub, .env and keys, settings (.json), trades and logs (.csv/.log), caches."
if [ "$CLEAN_YES" != "1" ]; then
  printf "Move them now? (y/N) "
  read -r ans < /dev/tty || ans=""
  case "$ans" in y|Y|yes|YES) ;; *) echo "Nothing was changed."; exit 0;; esac
fi

# 3. Move (keeping each item's path), and write restore.sh to undo it.
mkdir -p "$OUT"
printf '#!/bin/bash\n# Puts every moved item back into the app folder.\nAPP=%q\nHERE="$(cd "$(dirname "$0")" && pwd)"\n' "$APP" > "$OUT/restore.sh"
while IFS= read -r rel; do
  [ -e "$APP/$rel" ] || continue
  mkdir -p "$OUT/$(dirname "$rel")"
  mv "$APP/$rel" "$OUT/$rel"
  printf 'mkdir -p "$APP"/%q && mv "$HERE"/%q "$APP"/%q && echo restored %q\n' \
    "$(dirname "$rel")" "$rel" "$rel" "$rel" >> "$OUT/restore.sh"
done < "$LIST"
chmod +x "$OUT/restore.sh"
echo "Moved $N item(s). To undo: bash \"$OUT/restore.sh\""

# 4. Check the app still works: compile every app file, then run the automated tests.
echo ""
echo "Checking the app..."
if ! "$PY" -m py_compile Options-angel_live-ok.py glass_server.py glass_dashboard.py trading_calendar.py headless_tk.py brokers/*.py; then
  echo "❌ The app does not compile after the clean-up. Putting everything back..."
  bash "$OUT/restore.sh" >/dev/null
  echo "Restored. Nothing is changed."
  exit 1
fi
if "$PY" run_tests.py; then
  echo ""
  echo "✅ Folder cleaned and every test passed. Start the app as usual."
else
  echo ""
  echo "⚠️ Some tests failed (see above). The clean-up only moved files that are not part of the app;"
  echo "   to undo it anyway: bash \"$OUT/restore.sh\""
fi
echo "When you are happy with the app, you can delete: $OUT"
