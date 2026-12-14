#!/usr/bin/env bash
# Prepares one Ubuntu server to be managed by Server Dashboard.
#
# Run it ON THE SERVER as root:
#   sudo bash setup-server.sh [--full-sudo] "ssh-ed25519 AAAA... serverdash@dashboard" [user]
#
# (scripts/prepare-server.sh on the dashboard machine does this for you over SSH.)
#
# What it does:
#   1. creates a locked-down user (default: serverdash) that can only log in with the key
#   2. installs the dashboard's public key for that user
#   3. lets that user run apt-get, snap, docker, reboot and start/stop/restart services
#      through sudo without a password (with --full-sudo: any command, needed for
#      "Run as root" on the Commands page)
#   4. lets that user read the system journal (service logs)
# Running it again is safe, and is how you switch between limited and full sudo.
set -euo pipefail

FULL=0
if [ "${1:-}" = "--full-sudo" ]; then FULL=1; shift; fi
PUBKEY=${1:-}
USER_NAME=${2:-serverdash}

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run this with sudo." >&2
  exit 1
fi
case "$PUBKEY" in
  ssh-ed25519\ *|ssh-rsa\ *|ecdsa-sha2-*\ *|sk-ssh-ed25519@openssh.com\ *) ;;
  *) echo "Usage: sudo bash $0 [--full-sudo] \"<dashboard public key>\" [user]" >&2; exit 1 ;;
esac
if ! [[ "$USER_NAME" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]]; then
  echo "'$USER_NAME' isn't a valid user name." >&2
  exit 1
fi
if ! grep -qi ubuntu /etc/os-release 2>/dev/null; then
  echo "Warning: this doesn't look like Ubuntu. Continuing anyway." >&2
fi

# 1. user ------------------------------------------------------------------
if id "$USER_NAME" >/dev/null 2>&1; then
  echo "* User $USER_NAME already exists"
else
  useradd --create-home --shell /bin/bash --comment "Server Dashboard" "$USER_NAME"
  usermod -p '*' "$USER_NAME"   # no password at all: key login only
  echo "* Created user $USER_NAME"
fi
HOME_DIR=$(getent passwd "$USER_NAME" | cut -d: -f6)

# 2. SSH key ---------------------------------------------------------------
install -d -m 700 -o "$USER_NAME" -g "$USER_NAME" "$HOME_DIR/.ssh"
AUTH="$HOME_DIR/.ssh/authorized_keys"
touch "$AUTH"
if grep -qxF "$PUBKEY" "$AUTH"; then
  echo "* Dashboard key already installed"
else
  printf '%s\n' "$PUBKEY" >> "$AUTH"
  echo "* Installed the dashboard's SSH key"
fi
chown "$USER_NAME:$USER_NAME" "$AUTH"
chmod 600 "$AUTH"

# 3. sudo rules ------------------------------------------------------------
TMP=$(mktemp)
if [ "$FULL" -eq 1 ]; then
  cat > "$TMP" <<EOF
# Managed by Server Dashboard (scripts/setup-server.sh --full-sudo).
# Lets $USER_NAME run any command as root without a password.
Defaults:$USER_NAME env_keep += "DEBIAN_FRONTEND NEEDRESTART_MODE"
$USER_NAME ALL=(root) NOPASSWD: ALL
EOF
else
  cat > "$TMP" <<EOF
# Managed by Server Dashboard (scripts/setup-server.sh).
# Lets $USER_NAME run package tools, reboot and start/stop services without a password. Nothing else.
Defaults:$USER_NAME env_keep += "DEBIAN_FRONTEND NEEDRESTART_MODE"
$USER_NAME ALL=(root) NOPASSWD: /usr/bin/apt-get, /usr/bin/snap, /usr/bin/docker, /snap/bin/docker, /usr/sbin/reboot, \\
  /usr/bin/systemctl start *, /usr/bin/systemctl stop *, /usr/bin/systemctl restart *, /usr/bin/systemctl reload *
EOF
fi
if visudo -cf "$TMP" >/dev/null; then
  install -m 440 -o root -g root "$TMP" /etc/sudoers.d/serverdash
  if [ "$FULL" -eq 1 ]; then
    echo "* sudo rules written to /etc/sudoers.d/serverdash (full sudo)"
  else
    echo "* sudo rules written to /etc/sudoers.d/serverdash (package tools, reboot, services)"
  fi
else
  echo "ERROR: the generated sudo rules didn't validate; nothing was changed." >&2
  rm -f "$TMP"
  exit 1
fi
rm -f "$TMP"

# 4. journal access (service logs on the Health page) ---------------------
if getent group systemd-journal >/dev/null; then
  usermod -aG systemd-journal "$USER_NAME"
  echo "* $USER_NAME can read service logs (systemd-journal group)"
fi

# Warn about sshd settings that would block the new user
if command -v sshd >/dev/null 2>&1; then
  if sshd -T 2>/dev/null | grep -qiE '^(allowusers|allowgroups) '; then
    echo
    echo "NOTE: /etc/ssh/sshd_config limits who can log in (AllowUsers/AllowGroups)."
    echo "      Add $USER_NAME there and run: sudo systemctl reload ssh"
  fi
  if sshd -T 2>/dev/null | grep -qiE '^pubkeyauthentication no'; then
    echo
    echo "NOTE: SSH key logins are turned off (PubkeyAuthentication no). The dashboard needs them."
  fi
fi

echo
echo "Done. Add this server in the dashboard with:"
echo "   Address: $(hostname -I 2>/dev/null | awk '{print $1}') (or $(hostname -f 2>/dev/null || hostname))"
echo "   SSH user: $USER_NAME"
