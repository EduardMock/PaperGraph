import json
import shutil
import subprocess
from pathlib import Path

import pytest

from papergraph.config import Config, PaperConfig, load_config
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


@pytest.fixture
def cfg(tmp_path, repos) -> Config:
    path = tmp_path / "config.toml"
    path.write_text(
        'state_dir = "state"\n'
        f"vaults_root = {json.dumps(str(tmp_path / 'vaults'))}\n\n"
        "[[paper]]\n"
        'key = "MINI"\n'
        'overleaf_id = "mini"\n'
        'branch = "main"\n'
        'main = "main.tex"\n'
        'si = "SI.tex"\n'
        f"source_clone = {json.dumps(str(repos.source))}\n"
        'abstract_macro = "normalsize"\n'
    )
    c = load_config(path)
    c.state_dir.mkdir(parents=True)
    return c


@pytest.fixture
def synced_cfg(cfg) -> Config:
    from papergraph.sync import sync_paper
    sync_paper(cfg, "MINI")
    return cfg


@pytest.fixture
def built(cfg, repos) -> Config:
    """A synced paper with a work clone, so `papergraph build` can run."""
    from papergraph.sync import sync_paper
    work = cfg.root / "work"
    subprocess.run(["git", "clone", str(repos.remote), str(work)], check=True, capture_output=True)
    git(work, "config", "user.name", "Test")
    git(work, "config", "user.email", "test@example.org")
    path = cfg.root / "config.toml"
    path.write_text(path.read_text() + f"work_clone = {json.dumps(str(work))}\n")
    c = load_config(path)
    sync_paper(c, "MINI")
    return c
