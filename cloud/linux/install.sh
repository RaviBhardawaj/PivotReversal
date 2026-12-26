#!/bin/bash
# Linux server (for example Oracle Cloud Always Free, Ubuntu): installs the app and runs it in auto
# mode as a service that starts at boot. Run from the app folder:  bash cloud/linux/install.sh
# Then put your .env (and token files) in the app folder and: sudo systemctl restart pivot-auto
set -e
DIR="$(cd "$(dirname "$0")/../.." && pwd)"
USER_NAME="$(id -un)"
sudo apt-get update -y && sudo apt-get install -y python3 python3-venv python3-pip tzdata
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q --upgrade pip
"$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"
sudo tee /etc/systemd/system/pivot-auto.service >/dev/null <<UNIT
[Unit]
Description=Pivot Reversal auto mode (NIFTY + CRUDE OIL)
After=network-online.target
Wants=network-online.target

[Service]
User=$USER_NAME
WorkingDirectory=$DIR
Environment=TZ=Asia/Kolkata
ExecStart=$DIR/.venv/bin/python $DIR/auto_runner.py
Restart=always
RestartSec=30

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now pivot-auto
echo "✅ Auto mode service installed and started. Status: systemctl status pivot-auto"
echo "   Logs: $DIR/logs/<date>/engine.log"
