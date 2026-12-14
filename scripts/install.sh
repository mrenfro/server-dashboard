#!/usr/bin/env bash
# Installs Server Dashboard on THIS machine (Linux, macOS, or Windows via WSL).
#   cd server-dashboard && scripts/install.sh
set -euo pipefail
cd "$(dirname "$0")/.."
APP_DIR=$(pwd)
PY=${PYTHON:-python3}
PORT=${PORT:-8800}

command -v "$PY" >/dev/null || { echo "Python 3.10 or newer is required. On Ubuntu: sudo apt install python3 python3-venv"; exit 1; }
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || { echo "Python 3.10 or newer is required (found $("$PY" --version))."; exit 1; }
command -v ssh >/dev/null || { echo "The OpenSSH client is required. On Ubuntu: sudo apt install openssh-client"; exit 1; }

echo "==> Installing Python packages into .venv"
if [ ! -x .venv/bin/python ]; then
  "$PY" -m venv .venv || { echo "Couldn't create a virtual environment. On Ubuntu: sudo apt install python3-venv"; exit 1; }
fi
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt

KEY=$HOME/.ssh/serverdash_ed25519
if [ ! -f "$KEY" ]; then
  echo "==> Creating the dashboard's SSH key ($KEY)"
  mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
  ssh-keygen -q -t ed25519 -N "" -C "serverdash@$(hostname)" -f "$KEY"
fi

if [ ! -f data/auth.json ]; then
  echo "==> Setting the dashboard password"
  .venv/bin/python -m serverdash --set-password
fi

echo
read -r -p "Open the dashboard to other devices on your network, like your phone? [Y/n] " ans
HOST=0.0.0.0
case "$ans" in [nN]*) HOST=127.0.0.1 ;; esac

STARTED=""
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  read -r -p "Start the dashboard automatically when this machine boots? [Y/n] " ans2
  case "$ans2" in
    [nN]*) ;;
    *)
      sudo tee /etc/systemd/system/serverdash.service >/dev/null <<EOF
[Unit]
Description=Server Dashboard
After=network-online.target
Wants=network-online.target

[Service]
User=$(id -un)
WorkingDirectory=$APP_DIR
Environment=HOME=$HOME
ExecStart="$APP_DIR/.venv/bin/python" -m serverdash --host $HOST --port $PORT
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF
      sudo systemctl daemon-reload
      sudo systemctl enable --now serverdash
      STARTED=1
      echo "==> Installed and started the serverdash service (sudo systemctl status serverdash)"
      ;;
  esac
fi

IP=$("$PY" -c 'import socket
s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    s.connect(("10.255.255.255", 1)); print(s.getsockname()[0])
except OSError:
    print("127.0.0.1")')
[ "$HOST" = "127.0.0.1" ] && IP=127.0.0.1

echo
if [ -z "$STARTED" ]; then
  echo "Start the dashboard with:"
  echo "   .venv/bin/python -m serverdash --host $HOST --port $PORT"
fi
echo "Then open http://$IP:$PORT"
echo
echo "Next, prepare each Ubuntu server (once per server):"
echo "   scripts/prepare-server.sh you@SERVER_ADDRESS"
