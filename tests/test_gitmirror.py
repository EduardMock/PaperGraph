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

def test_fetch_error_hides_credentials(repos, tmp_path):
    git(repos.source, "remote", "set-url", "origin", "https://user:SECRET@127.0.0.1:9/x.git")
    m = Mirror.ensure(tmp_path / "m.git", repos.source)
    assert "SECRET" not in (m.path / "config").read_text()
    assert stat.S_IMODE((m.path / "config.remote").stat().st_mode) == 0o600
    with pytest.raises(RuntimeError) as ei:
        m.fetch()
    assert "SECRET" not in str(ei.value) and "SECRET" not in repr(ei.value.args)
    assert ei.value.__cause__ is None and ei.value.__suppress_context__

def test_ensure_updates_changed_url(repos, tmp_path):
    m = Mirror.ensure(tmp_path / "m.git", repos.source)
    git(repos.source, "remote", "set-url", "origin", str(repos.remote) + "/")
    m = Mirror.ensure(tmp_path / "m.git", repos.source)
    assert git(m.path, "config", "--get", "remote.origin.url") == str(repos.remote) + "/"

def test_config_private_after_fetch(repos, tmp_path):
    m = Mirror.ensure(tmp_path / "m.git", repos.source); m.fetch()
    assert stat.S_IMODE((m.path / "config").stat().st_mode) == 0o600

def test_export(repos, tmp_path):
    m = Mirror.ensure(tmp_path / "m.git", repos.source); m.fetch()
    m.export(m.head("main"), tmp_path / "out" / "x")
    assert (tmp_path / "out" / "x" / "main.tex").read_text().startswith("\\documentclass")
