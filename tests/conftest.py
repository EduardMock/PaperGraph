import shutil
import subprocess
from pathlib import Path

import pytest

from papergraph.config import PaperConfig
from papergraph.db import connect
from papergraph.lint import lint_docs, record_findings
from papergraph.texparse import parse_tex
from gitutil import Repos, git
from helpers import snap


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "t.sqlite")
    yield c
    c.close()


@pytest.fixture
def mini_dir() -> Path:
    return Path(__file__).parent / "fixtures" / "mini"


@pytest.fixture
def repos(tmp_path, mini_dir) -> Repos:
    remote = tmp_path / "remote.git"
    source = tmp_path / "source"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(remote), str(source)], check=True, capture_output=True)
    git(source, "config", "user.name", "Test")
    git(source, "config", "user.email", "test@example.org")
    git(source, "checkout", "-B", "main")
    for name in ("main.tex", "SI.tex", "references.bib"):
        shutil.copy(mini_dir / name, source / name)
    git(source, "add", ".")
    git(source, "commit", "-m", "init")
    git(source, "push", "origin", "main")
    return Repos(remote=remote, source=source)


@pytest.fixture
def paper() -> PaperConfig:
    return PaperConfig(key="MINI", overleaf_id="abc", branch="main", main="main.tex", si="SI.tex",
                       source_clone=Path("/nonexistent"), abstract_macro="normalsize", default_mode="observe",
                       word_targets={}, section_modes={})


@pytest.fixture
def synced(conn, mini_dir):
    snap(conn, (mini_dir / "main.tex").read_text(), "a1")
    docs = [parse_tex((mini_dir / f).read_text(), f, abstract_macro="normalsize") for f in ("main.tex", "SI.tex")]
    record_findings(conn, 1, lint_docs(docs, frozenset({"kim2020", "fisher1936", "unused2001"})))
    assert not conn.in_transaction
    return conn
