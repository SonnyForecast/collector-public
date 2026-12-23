#!/usr/bin/env bash
# Installs the collector service on a Raspberry Pi (Raspberry Pi OS 64-bit). Run as your normal user:
#   bash <(curl -fsSL https://raw.githubusercontent.com/SonnyForecast/collector-public/main/pi/setup.sh)
# Safe to run again: it updates the code and keeps the tokens (press Enter to keep one).
set -euo pipefail
[ "$(id -u)" -ne 0 ] || { echo "Run this as your normal user, without sudo."; exit 1; }
[ "$(getconf LONG_BIT)" = 64 ] || { echo "This needs the 64-bit Raspberry Pi OS."; exit 1; }
BASE="${PI_HOME:-$HOME/hpfc-pi}"; CODE="$BASE/code"; ENVF="$BASE/tokens.env"
BRANCH="${PI_BRANCH:-main}"

echo "1/4 Installing system packages"
sudo apt-get update -qq
sudo apt-get install -y -qq git python3-venv curl unattended-upgrades >/dev/null
sudo timedatectl set-ntp true || true

echo "2/4 Getting the collector code"
mkdir -p "$BASE"
if [ -d "$CODE/.git" ]; then git -C "$CODE" pull -q --ff-only
else git clone -q --depth 1 -b "$BRANCH" https://github.com/SonnyForecast/collector-public.git "$CODE"; fi
[ -d "$BASE/venv" ] || python3 -m venv "$BASE/venv"
"$BASE/venv/bin/pip" install -q --upgrade pip
"$BASE/venv/bin/pip" install -q requests pandas huggingface_hub

echo "3/4 Tokens (they stay on this Pi; nothing shows while you paste)"
umask 077
touch "$ENVF"; chmod 600 "$ENVF"
ask() {   # ask NAME "description"
  local old new; old=$(sed -n "s/^$1=//p" "$ENVF")
  if [ "${PI_NONINTERACTIVE:-0}" = 1 ]; then new="${!1:-}"
  else read -r -s -p "  $2$([ -n "$old" ] && echo ' [Enter = keep]' || echo ' [Enter = skip]'): " new </dev/tty; echo; fi
  new=$(printf '%s' "${new:-$old}" | tr -d '[:space:]')
  { grep -v "^$1=" "$ENVF" || true; echo "$1=$new"; } > "$ENVF.new"; mv "$ENVF.new" "$ENVF"
}
ask HF_TOKEN "Hugging Face token"
ask ENTSOE_TOKEN "ENTSO-E token"
ask JAO_TOKEN "JAO token"

echo "4/4 Starting the service"
sudo tee /etc/systemd/system/hpfc-pi.service >/dev/null <<X
[Unit]
Description=Energy data collector
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
User=$USER
Environment=PI_HOME=$BASE PYTHONUNBUFFERED=1
EnvironmentFile=$ENVF
ExecStart=$BASE/venv/bin/python $CODE/pi/pi_collect.py run
Restart=always
RestartSec=20
TimeoutStopSec=60
NoNewPrivileges=true
ProtectSystem=full
PrivateTmp=true

[Install]
WantedBy=multi-user.target
X
sudo systemctl daemon-reload
sudo systemctl enable -q hpfc-pi
sudo systemctl restart hpfc-pi
echo
set -a; . "$ENVF"; set +a
if PI_HOME="$BASE" "$BASE/venv/bin/python" "$CODE/pi/pi_collect.py" check; then echo; echo "Done. The Pi collects from now on, also after a restart."
else echo; echo "Not finished: fix the line marked FAILED, then run the same command again."; exit 1; fi
