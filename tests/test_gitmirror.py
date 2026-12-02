import os
import stat
import subprocess

import pytest

from papergraph.gitmirror import CommitInfo, Mirror, classify_origin
from gitutil import commit_file, git


def state(p): return (git(p, "rev-parse", "HEAD"), git(p, "status", "--porcelain"), sorted(os.listdir(p / ".git")))

def test_source_untouched(repos, tmp_path):
    before = state(repos.source)
    m = Mirror.ensure(tmp_path / "m.git", repos.source); m.fetch()
    assert state(repos.source) == before

def test_head_and_read(repos, tmp_path):
    m = Mirror.ensure(tmp_path / "m.git", repos.source); m.fetch()
    old = m.head("main")
    commit_file(repos, "main.tex", "changed")
    m.fetch()
    assert m.head("main") != old and m.read(old, "main.tex").startswith("\\documentclass") and m.read(m.head("main"), "main.tex") == "changed"

def test_missing_file(repos, tmp_path):
    m = Mirror.ensure(tmp_path / "m.git", repos.source); m.fetch()
    with pytest.raises(FileNotFoundError): m.read(m.head("main"), "nope.tex")

def test_config_private_and_not_mirror(repos, tmp_path):
    m = Mirror.ensure(tmp_path / "m.git", repos.source)
    assert stat.S_IMODE((m.path / "config").stat().st_mode) == 0o600
    assert subprocess.run(["git", "--git-dir", str(m.path), "config", "remote.origin.mirror"]).returncode != 0

def test_ensure_is_idempotent(repos, tmp_path):
    Mirror.ensure(tmp_path / "m.git", repos.source); Mirror.ensure(tmp_path / "m.git", repos.source)

def test_classify(repos, tmp_path):
    commit_file(repos, "main.tex", "x", committer="node")
    commit_file(repos, "main.tex", "y", message="Intro: fix", committer="Ada Author")
    m = Mirror.ensure(tmp_path / "m.git", repos.source); m.fetch()
    assert [classify_origin(c) for c in m.log("main", limit=2)] == ["local", "overleaf"]
    assert classify_origin(CommitInfo("a", None, "x", "x", "t", "papergraph: K: abc")) == "papergraph"
