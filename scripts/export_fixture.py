"""Export a paper's tree at a commit into state/fixtures/<KEY>/<sha>/ for the acceptance tests.

Usage: python scripts/export_fixture.py KEY [SHA]   (SHA defaults to the branch head)

Uses the read-only mirror (fetches from the Overleaf remote); never pushes, never touches the user's clone
beyond reading its remote URL.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from papergraph.config import load_config
from papergraph.gitmirror import Mirror


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="export_fixture")
    p.add_argument("key")
    p.add_argument("sha", nargs="?")
    p.add_argument("--config", type=Path,
                   default=Path(os.environ.get("PAPERGRAPH_CONFIG") or "config.toml"))
    a = p.parse_args(argv)
    cfg = load_config(a.config)
    paper = cfg.papers[a.key]
    mirror = Mirror.ensure(cfg.mirror_path(a.key), paper.source_clone)
    mirror.fetch()
    sha = a.sha or mirror.head(paper.branch)
    dest = cfg.state_dir / "fixtures" / a.key / sha
    mirror.export(sha, dest)
    print(dest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
