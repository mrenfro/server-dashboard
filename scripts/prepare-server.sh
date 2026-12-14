#!/usr/bin/env bash
# Run this ON THE DASHBOARD MACHINE, once per server.
#
#   scripts/prepare-server.sh you@192.168.1.10 [ssh-port]
#   scripts/prepare-server.sh --full-sudo you@192.168.1.10     # also allow "Run as root" commands
#
# It logs in with your normal SSH account (password or key), then runs
# setup-server.sh there with sudo. You'll be asked for your sudo password.
# Run it again any time to update a server's permissions.
set -euo pipefail

FLAG=""
if [ "${1:-}" = "--full-sudo" ]; then FLAG="--full-sudo "; shift; fi
TARGET=${1:-}
PORT=${2:-22}
if [ -z "$TARGET" ] || [[ "$TARGET" == -* ]]; then
  echo "Usage: $0 [--full-sudo] user@server [ssh-port]"
  echo "Example: $0 ubuntu@192.168.1.10"
  exit 1
fi

DIR=$(cd "$(dirname "$0")" && pwd)
KEY=${SERVERDASH_SSH_KEY:-$HOME/.ssh/serverdash_ed25519}

if [ ! -f "$KEY" ]; then
  mkdir -p "$(dirname "$KEY")"
  chmod 700 "$(dirname "$KEY")"
  ssh-keygen -q -t ed25519 -N "" -C "serverdash@$(hostname)" -f "$KEY"
  echo "Created the dashboard's SSH key: $KEY"
fi

PUB=$(cat "$KEY.pub")
B64=$(base64 < "$DIR/setup-server.sh" | tr -d '\n')

echo "Connecting to $TARGET ..."
echo "(You may be asked for your SSH password, then your sudo password on the server.)"
echo
ssh -t -p "$PORT" -- "$TARGET" \
  "f=\$(mktemp) && echo '$B64' | base64 -d > \"\$f\" && sudo bash \"\$f\" $FLAG'$PUB'; rc=\$?; rm -f \"\$f\"; exit \$rc"

HOST=${TARGET#*@}
echo
echo "Checking that the dashboard key works..."
if ssh -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new -i "$KEY" -p "$PORT" -- "serverdash@$HOST" \
     'sudo -n -l /usr/bin/apt-get >/dev/null && echo "OK: logged in as $(whoami) on $(hostname), sudo works."'; then
  echo
  echo "Now add it in the dashboard: address $HOST, port $PORT, user serverdash."
else
  echo "The dashboard key couldn't log in yet. Check the messages above." >&2
  exit 1
fi
