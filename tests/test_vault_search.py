"""The generated vault with the unchanged claude-obsidian plugin: its search index, six questions with fixed answers,
and its lint. Skipped unless $CLAUDE_OBSIDIAN names the folder of the plugin."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from papergraph.sync import sync_paper
from gitutil import git
from roundtrip import with_paper
from test_wiki_vault import index_record, runs, vgit

PLUGIN = Path(os.environ.get("CLAUDE_OBSIDIAN") or "none")
FIXTURE = Path(__file__).parent / "fixtures/search"
QUESTIONS = json.loads((FIXTURE / "questions.json").read_text())
INDEX_CMD = ('PY="$1"; S="$2"; "$PY" "$S/contextual-prefix.py" --vault "$0" --all --no-llm && "$PY" "$S/bm25-index.py" --vault "$0" build '
             '&& echo run >> "$0/../index.log"')
pytestmark = pytest.mark.skipif(not (PLUGIN / "scripts/retrieve.py").is_file(), reason="$CLAUDE_OBSIDIAN names no plugin")


def plugin(script, *args):
    r = subprocess.run([sys.executable, "-B", str(PLUGIN / "scripts" / script), *args], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.fixture
def searched(cfg, repos, monkeypatch):
    """The search fixture as a paper, synced with the index command of config.example.toml."""
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")          # nothing is written into the plugin
    git(repos.source, "rm", "-q", "SI.tex")
    for name in ("main.tex", "references.bib"):
        shutil.copy(FIXTURE / name, repos.source / name)
    git(repos.source, "add", ".")
    git(repos.source, "commit", "-qm", "search")
    git(repos.source, "push", "-q", "origin", "main")
    c = with_paper(cfg, si=None, abstract_macro=None,
                   index_cmd=("sh", "-c", INDEX_CMD, "{vault}", sys.executable, str(PLUGIN / "scripts")))
    sync_paper(c, "MINI")
    return c


def test_six_questions_find_their_notes(searched):
    vault = searched.vault_path("MINI")
    assert index_record(searched) is None and runs(searched) == 1 and (vault / ".vault-meta/bm25/index.json").is_file()
    ranks = {}
    for q in QUESTIONS:
        hits = plugin("retrieve.py", "--vault", str(vault), q["question"], "--top", "10", "--no-rerank")["candidates"]
        pages = [Path(h["page_path"]).stem for h in hits]
        ranks[q["id"]] = pages.index(q["note"]) + 1 if q["note"] in pages else None
    print(ranks)
    assert len(QUESTIONS) == 6 and [q["id"] for q in QUESTIONS if (ranks[q["id"]] or 99) > q["within"]] == [], ranks
    assert vgit(searched, "ls-files", "--", ".vault-meta") == "" and vgit(searched, "status", "--porcelain") == ""


def test_the_plugin_lint_finds_nothing(searched):
    r = plugin("claude-obsidian.py", "lint", "--vault", str(searched.vault_path("MINI")), "--as-of", "2026-12-26")
    summary = r["summary"]
    assert summary["pages_scanned"] > 25 and summary["links_scanned"] > 100
    assert summary["excluded_paths"] == 0 and summary["allowlisted_dangling_links"] == 0
    assert {k: n for k, n in summary["category_counts"].items() if n} == {}
    assert {"dead_links", "missing_frontmatter", "empty_sections"} <= set(summary["category_counts"])
