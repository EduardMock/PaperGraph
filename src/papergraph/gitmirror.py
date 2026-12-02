"""Read-only bare mirror of the Overleaf remote. Nothing here pushes."""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

_FETCH_REFSPEC = "+refs/heads/*:refs/remotes/origin/*"
_FS = "\x1f"
_RS = "\x1e"


@dataclass(frozen=True)
class CommitInfo:
    sha: str
    parent: str | None
    author: str
    committer: str
    committed_at: str
    message: str


_ENV = {**os.environ, "LC_ALL": "C"}
_CRED = re.compile(r"(\w+://)[^/@\s]*@")
_REMOTE_FILE = "config.remote"


def _redact(text: str) -> str:
    return _CRED.sub(r"\1***@", text)


def _sub(args: list[str]) -> str:
    """Name of the git subcommand in args, skipping -C/--git-dir options."""
    i = 1
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in ("-C", "--git-dir") else 1
    return args[i] if i < len(args) else "?"


def _run(args: list[str], **kw) -> subprocess.CompletedProcess:
    """Run git; failures never expose argv or credentials."""
    try:
        return subprocess.run(args, check=True, capture_output=True, env=_ENV, **kw)
    except subprocess.CalledProcessError as e:
        err = e.stderr.decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        raise RuntimeError(f"git {_sub(args)} failed: {_redact(err.strip())}") from None


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(text)


class Mirror:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        return _run(["git", "--git-dir", str(self.path), *args])

    @classmethod
    def ensure(cls, path: Path, source_clone: Path) -> "Mirror":
        path = Path(path)
        url = _run(
            ["git", "-C", str(source_clone), "config", "--get", "remote.origin.url"], text=True
        ).stdout.strip()
        if not path.exists():
            _run(["git", "init", "--bare", str(path)])
        m = cls(path)
        # The URL may hold a token: keep it out of argv, in a private include file.
        remote = path / _REMOTE_FILE
        want = f'[remote "origin"]\n\turl = {url}\n'
        if not remote.exists() or remote.read_text() != want:
            _write_private(remote, want)
        remote.chmod(0o600)
        have = subprocess.run(
            ["git", "--git-dir", str(path), "config", "--get", "include.path"],
            capture_output=True, text=True, env=_ENV,
        ).stdout.split()
        if _REMOTE_FILE not in have:
            m._git("config", "--add", "include.path", _REMOTE_FILE)
        (path / "config").chmod(0o600)
        return m

    def fetch(self) -> None:
        self._git("fetch", "--prune", "origin", _FETCH_REFSPEC)

    def head(self, branch: str) -> str:
        return self._git("rev-parse", "--verify", f"refs/remotes/origin/{branch}").stdout.decode().strip()

    def read(self, sha: str, relpath: str) -> str:
        r = subprocess.run(
            ["git", "--git-dir", str(self.path), "show", f"{sha}:{relpath}"],
            capture_output=True, env=_ENV,
        )
        if r.returncode != 0:
            err = r.stderr.decode(errors="replace")
            if "does not exist" in err or "exists on disk, but not in" in err:
                raise FileNotFoundError(relpath)
            raise RuntimeError(f"git show failed: {_redact(err.strip())}")
        return r.stdout.decode("utf-8", errors="replace")

    def read_bytes(self, sha: str, relpath: str) -> bytes:
        """Raw content of a file at `sha` (figures); FileNotFoundError when absent."""
        r = subprocess.run(["git", "--git-dir", str(self.path), "cat-file", "blob", f"{sha}:{relpath}"],
                           capture_output=True, env=_ENV)
        if r.returncode != 0:
            raise FileNotFoundError(relpath)
        return r.stdout

    def ls(self, sha: str) -> list[str]:
        """All file paths in the tree at `sha`."""
        return _run(["git", "--git-dir", str(self.path), "ls-tree", "-r", "--name-only", "-z", sha],
                    ).stdout.decode("utf-8", errors="replace").split("\0")[:-1]

    def log(self, branch: str, limit: int = 300) -> list[CommitInfo]:
        fmt = _FS.join(["%H", "%P", "%an", "%cn", "%cI", "%B"]) + _RS
        out = self._git(
            "log", f"--max-count={limit}", f"--format={fmt}", f"refs/remotes/origin/{branch}"
        ).stdout.decode("utf-8", errors="replace")
        commits = []
        for rec in out.split(_RS):
            if not rec.strip():
                continue
            sha, parents, author, committer, at, msg = rec.lstrip("\n").split(_FS, 5)
            first = parents.split()[0] if parents else None
            commits.append(CommitInfo(sha, first, author, committer, at, msg.strip()))
        return commits

    def export(self, sha: str, dest: Path) -> None:
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        archive = subprocess.Popen(
            ["git", "--git-dir", str(self.path), "archive", sha],
            stdout=subprocess.PIPE, env=_ENV,
        )
        try:
            _run(["tar", "-x", "-C", str(dest)], stdin=archive.stdout)
        finally:
            archive.stdout.close()
            rc = archive.wait()
        if rc != 0:
            raise RuntimeError("git archive failed")


def classify_origin(c: CommitInfo) -> str:
    if c.message.startswith("papergraph:"):
        return "papergraph"
    if c.committer == "node":
        return "overleaf"
    return "local"
