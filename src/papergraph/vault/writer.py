"""Vault writer: ingest user edits from tracked notes, write rendered files atomically, commit the vault.

Only paths recorded in `vault_files` are ever compared, rewritten or deleted; every other file in
the vault (user notes, sync-conflict copies, Obsidian settings) is left alone. Hashes are sha256 of
the content after `\\r\\n` -> `\\n` normalisation.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from papergraph.commands import SetNote
from papergraph.store import current_snapshot
from papergraph.textnorm import text_hash
from papergraph.vault.render import NOTES_MARKER, owner_of, split_notes

TMP_PREFIX = ".pg-tmp-"
GIT_EXCLUDE = (".obsidian/workspace*.json", f"{TMP_PREFIX}*")
GIT_IDENTITY = ("-c", "user.name=PaperGraph", "-c", "user.email=papergraph@localhost")


@dataclass(frozen=True)
class WriteReport:
    written: list[str]
    deleted: list[str]
    unchanged: int


def _normalise(content: str) -> str:
    return content.replace("\r\n", "\n")


def _sha(content: str) -> str:
    return hashlib.sha256(_normalise(content).encode("utf-8")).hexdigest()


def _read(path: Path) -> str | None:
    try:
        return _normalise(path.read_bytes().decode("utf-8", errors="replace"))
    except FileNotFoundError:
        return None


def ingest_user_edits(conn: sqlite3.Connection, vault: Path, *, main: str) -> list[SetNote]:
    """One SetNote per tracked note whose user body differs from the stored note.

    Edits are attributed to the owner recorded in vault_files. When the path's current owner
    differs (an interrupted write may have left our own render for the new owner on disk), a body
    that is empty or equals the current owner's note is not an edit. Clearing a note is accepted
    only with the marker intact and no owner change.
    """
    vault = Path(vault)
    rows = conn.execute("SELECT path, sha256, owner_id FROM vault_files WHERE owner_id IS NOT NULL ORDER BY path").fetchall()
    notes = {r[0]: r[1] for r in conn.execute("SELECT owner_id, body FROM notes")}
    out = []
    for path, sha, owner in rows:
        disk = _read(vault / path)
        if disk is None or _sha(disk) == sha:
            continue
        generated, body = split_notes(disk)
        has_marker = NOTES_MARKER in generated
        if not has_marker:
            body = disk.strip()
        current = owner_of(path, conn, main)
        if current != owner and (not body or body == (notes.get(current) or "").strip()):
            continue
        stored = notes.get(owner)
        if body == (stored or "").strip():
            continue
        if not body and not (has_marker and current == owner):
            continue
        out.append(SetNote(owner, body, text_hash(stored) if stored is not None else None))
    return out


def _write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content.encode("utf-8"))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_vault(conn: sqlite3.Connection, vault: Path, files: dict[str, str], *, main: str) -> WriteReport:
    """Write rendered files whose content differs from disk, track them in vault_files, delete
    tracked files no longer rendered. `main` is the paper's main file (for note owners)."""
    vault = Path(vault)
    snapshot = current_snapshot(conn)
    snapshot_id = snapshot["id"] if snapshot is not None else None
    written, unchanged = [], 0
    for path in sorted(files):
        content = _normalise(files[path])
        sha = _sha(content)
        disk = _read(vault / path)
        if disk is not None and _sha(disk) == sha:
            unchanged += 1
        else:
            _write_atomic(vault / path, content)
            written.append(path)
        # Commit per file so a crash leaves at most one file out of step with vault_files.
        conn.execute(
            "INSERT INTO vault_files(path, sha256, owner_id, snapshot_id) VALUES(?,?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET sha256=excluded.sha256, owner_id=excluded.owner_id, "
            "snapshot_id=excluded.snapshot_id",
            (path, sha, owner_of(path, conn, main), snapshot_id),
        )
        conn.commit()
    deleted = sorted(r[0] for r in conn.execute("SELECT path FROM vault_files") if r[0] not in files)
    for path in deleted:
        (vault / path).unlink(missing_ok=True)
        conn.execute("DELETE FROM vault_files WHERE path=?", (path,))
        conn.commit()
    return WriteReport(written, deleted, unchanged)


def _run(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(args, check=check, capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})


def _git(git_dir: Path, vault: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return _run(["git", *GIT_IDENTITY, f"--git-dir={git_dir}", f"--work-tree={vault}", *args], check)


def commit_vault(vault: Path, git_dir: Path, message: str) -> str | None:
    """Commit the vault into a git dir kept outside it; returns the new sha, or None when nothing changed."""
    vault, git_dir = Path(vault).resolve(), Path(git_dir).resolve()
    if not (git_dir / "HEAD").exists():
        git_dir.parent.mkdir(parents=True, exist_ok=True)
        _run(["git", "init", "--bare", str(git_dir)])
        _run(["git", f"--git-dir={git_dir}", "config", "core.bare", "false"])
    (git_dir / "info").mkdir(exist_ok=True)
    (git_dir / "info" / "exclude").write_text("\n".join(GIT_EXCLUDE) + "\n")
    _git(git_dir, vault, "add", "-A")
    diff = _git(git_dir, vault, "diff", "--cached", "--quiet", check=False)
    if diff.returncode == 0:
        return None
    if diff.returncode != 1:
        raise subprocess.CalledProcessError(diff.returncode, diff.args, diff.stdout, diff.stderr)
    _git(git_dir, vault, "commit", "-q", "-m", message)
    return _git(git_dir, vault, "rev-parse", "HEAD").stdout.strip()
