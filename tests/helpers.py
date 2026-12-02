"""Shared test helpers (no git, no fixtures)."""
from __future__ import annotations

from papergraph.commands import SyncSnapshot, execute
from papergraph.gitmirror import CommitInfo
from papergraph.store import last_stats
from papergraph.texparse import parse_tex


def snap(conn, repos_text, sha, parent=None):
    doc = parse_tex(repos_text, "main.tex", abstract_macro="normalsize")
    cmd = SyncSnapshot(CommitInfo(sha, parent, "a", "node", "2026-12-02T10:00:00Z", "Update on Overleaf."), (doc,), frozenset({"kim2020", "fisher1936"}))
    execute(conn, cmd, "system", "system"); return last_stats(conn)
