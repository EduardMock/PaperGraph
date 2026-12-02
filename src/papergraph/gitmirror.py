"""Read-only bare mirror of the Overleaf remote. Nothing here pushes."""
from __future__ import annotations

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


def _run(args: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(args, check=True, capture_output=True, **kw)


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
        have = subprocess.run(
            ["git", "--git-dir", str(path), "config", "--get", "remote.origin.url"],
            capture_output=True, text=True,
        )
        if have.returncode != 0:
            m._git("remote", "add", "origin", url)
        elif have.stdout.strip() != url:
            m._git("remote", "set-url", "origin", url)
        (path / "config").chmod(0o600)
        return m

    def fetch(self) -> None:
        self._git("fetch", "--prune", "origin", _FETCH_REFSPEC)

    def head(self, branch: str) -> str:
        return self._git("rev-parse", "--verify", f"refs/remotes/origin/{branch}").stdout.decode().strip()

    def read(self, sha: str, relpath: str) -> str:
        r = subprocess.run(
            ["git", "--git-dir", str(self.path), "show", f"{sha}:{relpath}"], capture_output=True
        )
        if r.returncode != 0:
            err = r.stderr.decode(errors="replace")
            if "does not exist" in err or "exists on disk, but not in" in err:
                raise FileNotFoundError(relpath)
            raise subprocess.CalledProcessError(r.returncode, r.args, r.stdout, r.stderr)
        return r.stdout.decode("utf-8", errors="replace")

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
            ["git", "--git-dir", str(self.path), "archive", sha], stdout=subprocess.PIPE
        )
        try:
            _run(["tar", "-x", "-C", str(dest)], stdin=archive.stdout)
        finally:
            archive.stdout.close()
            rc = archive.wait()
        if rc != 0:
            raise subprocess.CalledProcessError(rc, "git archive")


def classify_origin(c: CommitInfo) -> str:
    if c.message.startswith("papergraph:"):
        return "papergraph"
    if c.committer == "node":
        return "overleaf"
    return "local"
