#!/usr/bin/env bash
# Keep the PaperGraph viewer reachable on the tailnet. Idempotent: safe to run from cron as a watchdog.
#   tailscaled (userspace, no root)  -> tmux session TAILSCALED
#   papergraph serve on 127.0.0.1    -> tmux session PAPERGRAPH-SERVE
# `tailscale serve` maps https://<server>.<tailnet>.ts.net/ to 127.0.0.1:$PORT; that mapping is stored
# in tailscaled's state and survives restarts, so it is set up once, not here.
set -euo pipefail
PAPER="${1:-MyPaper}"
PORT="${PAPERGRAPH_PORT:-8770}"
REPO=/path/to/PaperGraph
TS=/path/to/tailscale
BIN=/path/to/storage/bin

mkdir -p "$TS/state" "$REPO/logs"
if ! tmux has-session -t TAILSCALED 2>/dev/null; then
  tmux new-session -d -s TAILSCALED \
    "$BIN/tailscaled --tun=userspace-networking --statedir=$TS/state --socket=$TS/tailscaled.sock --port=0 >> $TS/tailscaled.log 2>&1"
  echo "$(date -Is) started tailscaled"
fi
if ! tmux has-session -t PAPERGRAPH-SERVE 2>/dev/null; then
  tmux new-session -d -s PAPERGRAPH-SERVE \
    "cd $REPO && $BIN/micromamba run -n papergraph papergraph --config $REPO/config.toml serve $PAPER --port $PORT >> $REPO/logs/serve.log 2>&1"
  echo "$(date -Is) started papergraph serve $PAPER on 127.0.0.1:$PORT"
fi
