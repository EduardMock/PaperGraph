#!/usr/bin/env bash
# Mount the server's Obsidian folder on THIS machine, so Obsidian here can open the paper vaults.
# Run it on the machine where Obsidian runs, not on the server.
#
#   mount-vaults.sh USER@HOST:/path/to/vaults            mount now
#   mount-vaults.sh USER@HOST:/path/to/vaults --auto     also mount at every login (systemd user service)
#   mount-vaults.sh --off                                unmount and remove the login service
#
# HOST is the name you ssh to (a Tailscale name works from anywhere); the path is `vaults_root` from the
# server's config.toml. The folder is mounted at ~/obsidian; set OBSIDIAN_MOUNT to use another place.
# Needs sshfs (Debian/Ubuntu: sudo apt install sshfs).
set -euo pipefail
LOCAL="${OBSIDIAN_MOUNT:-$HOME/obsidian}"
UNIT="$HOME/.config/systemd/user/obsidian-mount.service"
OPTS="reconnect,ServerAliveInterval=15,ServerAliveCountMax=3"
TARGET="" AUTO=0 OFF=0
for a in "$@"; do
  case "$a" in --auto) AUTO=1 ;; --off) OFF=1 ;; -h|--help) sed -n '2,12p' "$0" 2>/dev/null; exit 0 ;; *) TARGET="$a" ;; esac
done
unmount() { fusermount3 -u "$LOCAL" 2>/dev/null || fusermount -u "$LOCAL" 2>/dev/null || true; }

if [ "$OFF" = 1 ]; then
  systemctl --user disable --now obsidian-mount.service 2>/dev/null || true
  rm -f "$UNIT"; unmount
  echo "unmounted $LOCAL"; exit 0
fi
case "$TARGET" in *:/*) ;; *) echo "usage: $0 USER@HOST:/path/to/vaults [--auto]" >&2; exit 2 ;; esac
HOST="${TARGET%%:*}" REMOTE="${TARGET#*:}"
command -v sshfs >/dev/null || { echo "sshfs is not installed (Debian/Ubuntu: sudo apt install sshfs)" >&2; exit 1; }
mkdir -p "$LOCAL"

if [ "$AUTO" = 1 ]; then
  # The service cannot ask for a password: the login must work with a key (ssh-copy-id) or an agent.
  ssh -o BatchMode=yes -o ConnectTimeout=8 "$HOST" true 2>/dev/null \
    || { echo "ssh $HOST needs a password. Set up a key first: ssh-copy-id $HOST" >&2; exit 1; }
  unmount
  mkdir -p "$(dirname "$UNIT")"
  cat > "$UNIT" <<UNITFILE
[Unit]
Description=Obsidian folder from $HOST (sshfs)
After=network-online.target

[Service]
ExecStart=$(command -v sshfs) -f $HOST:$REMOTE $LOCAL -o $OPTS,BatchMode=yes
ExecStop=/bin/sh -c 'fusermount3 -u $LOCAL || fusermount -u $LOCAL'
Restart=on-failure
RestartSec=20

[Install]
WantedBy=default.target
UNITFILE
  systemctl --user daemon-reload
  systemctl --user enable --now obsidian-mount.service
  sleep 2
elif ! mountpoint -q "$LOCAL"; then
  sshfs "$HOST:$REMOTE" "$LOCAL" -o "$OPTS"
fi

mountpoint -q "$LOCAL" || { echo "the mount did not come up; see: systemctl --user status obsidian-mount.service" >&2; exit 1; }
echo "mounted $HOST:$REMOTE at $LOCAL:"
ls "$LOCAL"
echo "In Obsidian: vault list -> Open folder as vault -> pick a folder under $LOCAL (once per vault)."
