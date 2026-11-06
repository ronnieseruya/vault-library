#!/bin/sh
# Run on a Proxmox VE host: creates a small Debian LXC running Vault Library on your tailnet.
#
#   sh create-lxc.sh --remote https://github.com/you/vault.git --authkey tskey-auth-... [--id 140] [--hostname library]
#
# The container gets 1 core, 512 MB RAM, 4 GB disk, DHCP on vmbr0, and /dev/net/tun for Tailscale.
set -eu
CTID=""; HOSTNAME=library; REMOTE=""; AUTHKEY=""; ALLOW=""; STORAGE=local-lvm; BRIDGE=vmbr0
while [ $# -gt 0 ]; do
  case "$1" in
    --id) CTID="$2"; shift 2;;
    --hostname) HOSTNAME="$2"; shift 2;;
    --remote) REMOTE="$2"; shift 2;;
    --authkey) AUTHKEY="$2"; shift 2;;
    --allow) ALLOW="$2"; shift 2;;
    --storage) STORAGE="$2"; shift 2;;
    --bridge) BRIDGE="$2"; shift 2;;
    *) echo "unknown option $1" >&2; exit 2;;
  esac
done
[ -n "$REMOTE" ] && [ -n "$AUTHKEY" ] || { echo "need --remote <vault git url> and --authkey <tailscale auth key>" >&2; exit 2; }
CTID="${CTID:-$(pvesh get /cluster/nextid)}"
pveam update >/dev/null
ARCH=$(dpkg --print-architecture)
TEMPLATE=$(pveam available --section system | awk -v a="_${ARCH}.tar" '/debian-1[23]-standard/ && index($2, a) {print $2}' | sort -V | tail -1)
[ -n "$TEMPLATE" ] || { echo "no Debian 12/13 template for $ARCH found in pveam" >&2; exit 1; }
echo "Using template $TEMPLATE"
pveam list local | grep -q "$TEMPLATE" || pveam download local "$TEMPLATE"
pct create "$CTID" "local:vztmpl/$TEMPLATE" --hostname "$HOSTNAME" --cores 1 --memory 512 --swap 256 \
  --rootfs "$STORAGE:4" --net0 "name=eth0,bridge=$BRIDGE,ip=dhcp" --unprivileged 1 --features nesting=1 --onboot 1 \
  --dev0 /dev/net/tun --description "Vault Library - https://github.com/ronnieseruya/vault-library"
pct start "$CTID"
sleep 8
pct exec "$CTID" -- sh -c "apt-get update -qq && apt-get install -y -qq curl ca-certificates >/dev/null && \
  curl -fsSL https://raw.githubusercontent.com/ronnieseruya/vault-library/main/install.sh | \
  sh -s -- --remote '$REMOTE' --authkey '$AUTHKEY' ${ALLOW:+--allow '$ALLOW'}"
echo "Container $CTID ready."
