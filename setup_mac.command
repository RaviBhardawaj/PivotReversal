#!/bin/bash
# First-time setup on any Mac, after:  git clone https://github.com/RaviBhardawaj/pivotreversal.git
# Double-click it (or: bash setup_mac.command). Installs the Python packages, fixes Python's SSL
# certificates (needed by the Dhan WebSocket), creates .env from .env.example and runs the Dhan check.
cd "$(dirname "$0")"
PY=""
for p in /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
         /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
         /opt/homebrew/bin/python3 /usr/local/bin/python3 "$(command -v python3)"; do
    if [ -n "$p" ] && [ -x "$p" ]; then PY="$p"; break; fi
done
[ -z "$PY" ] && { echo "Python 3 not found. Install Python 3.12 from https://www.python.org/downloads/"; read -r -p "Press Enter..."; exit 1; }
echo "Python: $PY ($("$PY" --version 2>&1))"
"$PY" -m pip install --upgrade -r requirements.txt || "$PY" -m pip install --user --upgrade -r requirements.txt
# python.org builds ship without CA certificates until this runs (fixes CERTIFICATE_VERIFY_FAILED)
V="$("$PY" -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
CERT="/Applications/Python $V/Install Certificates.command"
[ -f "$CERT" ] && bash "$CERT" >/dev/null 2>&1 && echo "SSL certificates installed for Python $V"
if [ ! -f .env ]; then
    cp .env.example .env && chmod 600 .env
    echo ""
    echo "Created .env — open it and fill in your Dhan and Angel One keys, then run this again."
    open -e .env 2>/dev/null
    read -r -p "Press Enter to close..."; exit 0
fi
echo ""
echo "Checking the Dhan API with your keys (read-only, no orders)..."
"$PY" dhan_api_check.py
echo ""
echo "Setup done. Start the app with run_glass_dashboard.command (or run_option_chain.command)."
read -r -p "Press Enter to close..."
