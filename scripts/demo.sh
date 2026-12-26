#!/usr/bin/env bash
# Try PaperGraph without Overleaf: builds a throwaway git repository from examples/demo (a made-up
# paper), syncs it and serves the viewer. Everything lives in a temporary directory.
#   scripts/demo.sh [port]        then open http://127.0.0.1:<port>
# With PAPERGRAPH_DEMO_DIR=<absolute path> the files go there and stay for the next run (README, "Five minutes with the
# demo paper"). `papergraph build` works on them too: the "remote" is a bare repository in the same directory.
# If `papergraph` is not on your PATH, set PAPERGRAPH_RUN, e.g. PAPERGRAPH_RUN="micromamba run -n papergraph".
set -euo pipefail
PORT="${1:-8791}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
[ -f "$REPO/local/app.env" ] && . "$REPO/local/app.env"     # optional local settings, e.g. PAPERGRAPH_RUN
RUN="${PAPERGRAPH_RUN:-}"                                    # e.g. "micromamba run -n papergraph"; empty: papergraph is on PATH
T="${PAPERGRAPH_DEMO_DIR:-$(mktemp -d)}"
export GIT_AUTHOR_NAME=demo GIT_AUTHOR_EMAIL=demo@example.org GIT_COMMITTER_NAME=node GIT_COMMITTER_EMAIL=node@example.org
if [ ! -d "$T/remote.git" ]; then
  git init -q --bare -b main "$T/remote.git"
  git clone -q "$T/remote.git" "$T/clone" 2>/dev/null
  cp -r "$REPO/examples/demo/." "$T/clone/"
  git -C "$T/clone" config user.name demo        # `papergraph build` commits in this clone
  git -C "$T/clone" config user.email demo@example.org
  git -C "$T/clone" add -A
  git -C "$T/clone" commit -q -m "Update on Overleaf."
  git -C "$T/clone" push -q origin HEAD:main
  cat > "$T/config.toml" <<TOML
state_dir = "state"
vaults_root = "$T/vaults"

[[paper]]
key = "SeedSort"
overleaf_id = "demo"
branch = "main"
main = "main.tex"
si = "SI.tex"
source_clone = "$T/clone"
work_clone = "$T/clone"
default_mode = "observe"
[paper.word_targets]
introduction = 90
TOML
fi
$RUN papergraph --config "$T/config.toml" sync --paper SeedSort
echo "demo files: $T"
exec $RUN papergraph --config "$T/config.toml" serve SeedSort --port "$PORT"
