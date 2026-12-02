import shutil
import subprocess
from pathlib import Path

import pytest

from papergraph.db import connect
from gitutil import Repos, git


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
