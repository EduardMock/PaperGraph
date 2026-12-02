"""Git helpers for tests; they only ever touch repos under tmp_path."""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Repos:
    remote: Path  # bare repo
    source: Path  # clone of remote on branch 'main'


def git(path: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True)
    return r.stdout.strip()


def commit_file(
    repos: Repos,
    relpath: str,
    content: str,
    message: str = "Update on Overleaf.",
    committer: str = "node",
) -> str:
    f = repos.source / relpath
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(content, encoding="utf-8")
    env = {
        **os.environ,
        "GIT_COMMITTER_NAME": committer,
        "GIT_COMMITTER_EMAIL": f"{committer}@example.org",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.org",
    }
    subprocess.run(["git", "-C", str(repos.source), "add", relpath], check=True, capture_output=True, env=env)
    subprocess.run(["git", "-C", str(repos.source), "commit", "-m", message], check=True, capture_output=True, env=env)
    git(repos.source, "push", "origin", "main")
    return git(repos.source, "rev-parse", "HEAD")
