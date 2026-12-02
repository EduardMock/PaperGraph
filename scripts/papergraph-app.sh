#!/usr/bin/env bash
# Keep the PaperGraph app running for one paper. Idempotent: safe to run from cron as a watchdog.
#
#   scripts/papergraph-app.sh [KEY]
#
#   papergraph serve on 127.0.0.1:$PAPERGRAPH_PORT          -> tmux session PAPERGRAPH-SERVE
#   optionally a userspace tailscaled (no root needed)       -> tmux session TAILSCALED
#
# Settings come from the environment or from local/app.env (git-ignored):
#   PAPER                     default paper key when none is given
#   PAPERGRAPH_PORT           default 8770
#   PAPERGRAPH_RUN            command prefix that makes `papergraph` available, e.g. "micromamba run -n papergraph"
#   PAPERGRAPH_TAILSCALED     path to tailscaled; set it together with
#   PAPERGRAPH_TAILSCALE_DIR  a folder for its state and socket, to reach the app over a tailnet.
#                             Map the port once with: tailscale --socket=$DIR/tailscaled.sock serve --bg $PORT
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="${PAPERGRAPH_ENV:-$REPO/local/app.env}"
[ -f "$ENV_FILE" ] && . "$ENV_FILE"
PAPER="${1:-${PAPER:-}}"
[ -n "$PAPER" ] || { echo "usage: $0 KEY   (or set PAPER in local/app.env)" >&2; exit 2; }
PORT="${PAPERGRAPH_PORT:-8770}"
RUN="${PAPERGRAPH_RUN:-}"
CONFIG="${PAPERGRAPH_CONFIG:-$REPO/config.toml}"
command -v tmux >/dev/null || { echo "tmux is needed to keep the app running" >&2; exit 1; }

mkdir -p "$REPO/logs"
if [ -n "${PAPERGRAPH_TAILSCALED:-}" ] && [ -n "${PAPERGRAPH_TAILSCALE_DIR:-}" ] && ! tmux has-session -t TAILSCALED 2>/dev/null; then
  TS="$PAPERGRAPH_TAILSCALE_DIR"
  mkdir -p "$TS/state"
  tmux new-session -d -s TAILSCALED \
    "$PAPERGRAPH_TAILSCALED --tun=userspace-networking --statedir=$TS/state --socket=$TS/tailscaled.sock --port=0 >> $TS/tailscaled.log 2>&1"
  echo "$(date -Is) started tailscaled"
fi
if ! tmux has-session -t PAPERGRAPH-SERVE 2>/dev/null; then
  tmux new-session -d -s PAPERGRAPH-SERVE \
    "cd $REPO && $RUN papergraph --config $CONFIG serve $PAPER --port $PORT >> $REPO/logs/serve.log 2>&1"
  echo "$(date -Is) started papergraph serve $PAPER on 127.0.0.1:$PORT"
fi
