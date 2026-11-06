#!/bin/sh
# Install Vault Library as a systemd service on Debian/Ubuntu (bare metal, VM or Proxmox LXC).
#
#   curl -fsSL https://raw.githubusercontent.com/ronnieseruya/vault-library/main/install.sh | sudo sh -s -- \
#        --remote https://github.com/you/your-vault.git        # or: --vault /path/to/vault
#        [--tailscale] [--allow you@example.com] [--title "My Library"]
#
# --tailscale publishes it at https://<hostname>.<tailnet>.ts.net with `tailscale serve`
# (the machine must already be logged in to Tailscale, or pass --authkey tskey-...).
set -eu
REMOTE=""; VAULT=""; TAILSCALE=0; ALLOW=""; TITLE="Vault Library"; AUTHKEY=""; PORT=8793
REPO="${LIBRARY_REPO:-https://github.com/ronnieseruya/vault-library.git}"
while [ $# -gt 0 ]; do
  case "$1" in
    --remote) REMOTE="$2"; shift 2;;
    --vault) VAULT="$2"; shift 2;;
    --tailscale) TAILSCALE=1; shift;;
    --authkey) AUTHKEY="$2"; TAILSCALE=1; shift 2;;
    --allow) ALLOW="$2"; shift 2;;
    --title) TITLE="$2"; shift 2;;
    --port) PORT="$2"; shift 2;;
    *) echo "unknown option $1" >&2; exit 2;;
  esac
done
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)" >&2; exit 1; }
[ -n "$REMOTE$VAULT" ] || { echo "pass --remote <git url> or --vault <folder>" >&2; exit 2; }

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq && apt-get install -y -qq python3 git curl ca-certificates >/dev/null
id library >/dev/null 2>&1 || useradd --system --home /var/lib/library --shell /usr/sbin/nologin library
mkdir -p /var/lib/library /etc/library && chown library:library /var/lib/library

if [ -d /opt/vault-library/.git ]; then git -C /opt/vault-library pull -q; else git clone -q "$REPO" /opt/vault-library; fi

if [ -n "$REMOTE" ]; then VAULT_DIR=/var/lib/library/vault; else VAULT_DIR="$VAULT"; fi
umask 077
cat > /etc/library/library.env <<ENV
LIBRARY_VAULT=$VAULT_DIR
LIBRARY_REMOTE=$REMOTE
LIBRARY_PORT=$PORT
LIBRARY_TITLE=$TITLE
LIBRARY_ALLOWED_USERS=$ALLOW
ENV
chmod 640 /etc/library/library.env; chgrp library /etc/library/library.env

RW=/var/lib/library
cat > /etc/systemd/system/vault-library.service <<UNIT
[Unit]
Description=Vault Library
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
User=library
Group=library
EnvironmentFile=/etc/library/library.env
ExecStart=/usr/bin/python3 /opt/vault-library/server.py
Restart=always
RestartSec=5
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$RW
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload && systemctl enable -q --now vault-library && systemctl restart vault-library

if [ "$TAILSCALE" = 1 ]; then
  command -v tailscale >/dev/null || curl -fsSL https://tailscale.com/install.sh | sh >/dev/null 2>&1
  [ -n "$AUTHKEY" ] && tailscale up --authkey="$AUTHKEY" --hostname="$(hostname)"
  tailscale serve --bg "$PORT" >/dev/null
  echo "Vault Library: $(tailscale serve status 2>/dev/null | head -1 | awk '{print $1}')"
else
  echo "Vault Library: http://127.0.0.1:$PORT  (put a reverse proxy or Tailscale in front to reach it remotely)"
fi
