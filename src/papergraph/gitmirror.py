"""Read-only bare mirror of the paper's remote, and the work clone that `papergraph build` commits in.

The mirror never pushes. The work clone pushes to its `origin`, which must be a repository on this machine."""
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


# GIT_DIR and friends (set inside git hooks) would redirect every command to another repository.
_GIT_LOCATION = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                 "GIT_NAMESPACE", "GIT_PREFIX")
_ENV = {**{k: v for k, v in os.environ.items() if k not in _GIT_LOCATION}, "LC_ALL": "C"}
_CRED = re.compile(r"(\w+://)[^/@\s]*@")
_REMOTE_FILE = "config.remote"


def _redact(text: str) -> str:
    return _CRED.sub(r"\1***@", text)


def _sub(args: list[str]) -> str:
    """Name of the git subcommand in args, skipping -C/-c/--git-dir options."""
    i = 1
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in ("-C", "-c", "--git-dir") else 1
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


BUILD_TRAILER = "PaperGraph-Build:"


def is_local_url(url: str) -> bool:
    """Whether git reads url as a path on this machine: no scheme, no `host:path`."""
    return bool(url) and "://" not in url and not re.match(r"[^/]*:", url)


def build_edits(message: str) -> list[str]:
    """Edit ids in the trailer of a build commit; empty for any other commit."""
    last = message.strip().rsplit("\n\n", 1)[-1]
    m = re.search(rf"^{BUILD_TRAILER}(.*)$", last, re.M)
    return re.findall(r"e\d+", m.group(1)) if m else []


class WorkClone:
    """The clone `papergraph build` works in. Hooks are off, so nothing but the explicit push leaves it."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _git(self, *args: str, **kw) -> bytes:
        return _run(["git", "--literal-pathspecs", "-c", "core.hooksPath=/dev/null", "-C", str(self.path), *args],
                    **kw).stdout

    def _text(self, *args: str) -> str:
        return self._git(*args).decode("utf-8", errors="replace").strip()

    def is_toplevel(self) -> bool:
        try:
            return Path(self._text("rev-parse", "--show-toplevel")).resolve() == self.path.resolve()
        except (RuntimeError, OSError):
            return False

    def origin_urls(self) -> list[str]:
        """Every URL git would fetch from or push to for `origin`, after pushurl and insteadOf rewrites."""
        try:
            return [*self._text("remote", "get-url", "--all", "origin").splitlines(),
                    *self._text("remote", "get-url", "--push", "--all", "origin").splitlines()]
        except RuntimeError:
            return []

    def branch(self) -> str:
        return self._text("rev-parse", "--abbrev-ref", "HEAD")

    def status(self) -> str:
        return self._text("status", "--porcelain")

    def head(self) -> str:
        return self._text("rev-parse", "HEAD")

    def parents(self, sha: str) -> list[str]:
        return self._text("log", "-1", "--format=%P", sha).split()

    def message(self, sha: str) -> str:
        return self._text("log", "-1", "--format=%B", sha)

    def hub_head(self, branch: str) -> str | None:
        """Head of the branch in the hub itself, not the remote-tracking copy."""
        out = self._text("ls-remote", "origin", f"refs/heads/{branch}").split()
        return out[0] if out else None

    def blob(self, relpath: str, rev: str = "HEAD") -> bytes:
        """Content at rev; rev "" is the index."""
        return self._git("cat-file", "blob", f"{rev}:{relpath}")

    def stage(self, relpaths: list[str]) -> list[str]:
        """Stage the files and return every path that now differs from HEAD in the index."""
        self._git("add", "--", *relpaths)
        return self._git("diff", "--cached", "--name-only", "-z", "HEAD").decode("utf-8", errors="replace").split("\0")[:-1]

    def _identity(self) -> tuple[str, ...]:
        try:
            self._git("var", "GIT_COMMITTER_IDENT")
            return ()
        except RuntimeError:   # no name configured for this clone
            return "-c", "user.name=PaperGraph", "-c", "user.email=papergraph@localhost"

    def commit(self, message: str) -> str:
        self._git(*self._identity(), "commit", "-q", "-F", "-", input=message.encode("utf-8"))
        return self.head()

    def revert_head(self) -> str:
        self._git(*self._identity(), "revert", "--no-edit", "HEAD")
        return self.head()

    def reset(self, sha: str) -> None:
        self._git("reset", "-q", "--hard", sha)

    def push(self, branch: str) -> None:
        if not all(is_local_url(u) for u in self.origin_urls() or [""]):
            raise RuntimeError("git push refused: origin is not a local path")
        self._git("push", "-q", "--recurse-submodules=no", "origin", f"HEAD:refs/heads/{branch}")


def classify_origin(c: CommitInfo) -> str:
    if build_edits(c.message):
        return "build"
    if c.message.startswith("papergraph:"):
        return "papergraph"
    if c.committer == "node":
        return "overleaf"
    return "local"
