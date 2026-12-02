"""Vault writer: ingest user edits from tracked notes, write rendered files atomically, commit the vault.

Only paths recorded in `vault_files` are ever compared, rewritten or deleted; every other file in
the vault (user notes, sync-conflict copies, Obsidian settings) is left alone. Hashes are sha256 of
the content after `\\r\\n` -> `\\n` normalisation.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from papergraph.commands import SetNote, execute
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
    skipped: list[str]  # tracked files edited since the last write and not yet ingested; left as they are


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
    notes = _notes(conn)
    out = []
    for path, sha, owner in rows:
        disk = _read(vault / path)
        if disk is None or _sha(disk) == sha:
            continue
        cmd = _user_edit(conn, path, disk, owner, notes, main)
        if cmd is not None:
            out.append(cmd)
    return out


def apply_user_edits(conn: sqlite3.Connection, vault: Path, *, main: str, actor: str) -> int:
    """Ingest and store: execute each note edit found on disk, then record that disk content as
    seen in vault_files. After this, a file that still differs from the stored note differs because
    the note changed elsewhere (page, CLI, a stale-base merge), so write_vault may replace it; only
    content saved after this call counts as an edit that is not ingested yet. Returns the number of edits."""
    vault = Path(vault)
    rows = conn.execute("SELECT path, sha256, owner_id FROM vault_files WHERE owner_id IS NOT NULL ORDER BY path").fetchall()
    count = 0
    for path, sha, owner in rows:
        disk = _read(vault / path)
        if disk is None or _sha(disk) == sha:
            continue
        cmd = _user_edit(conn, path, disk, owner, _notes(conn), main)
        if cmd is not None:
            execute(conn, cmd, actor, "vault")
            count += 1
        conn.execute("UPDATE vault_files SET sha256 = ? WHERE path = ?", (_sha(disk), path))
        conn.commit()
    return count


def _notes(conn: sqlite3.Connection) -> dict[str, str]:
    return {r[0]: r[1] for r in conn.execute("SELECT owner_id, body FROM notes")}


def _user_edit(conn: sqlite3.Connection, path: str, disk: str, owner: str | None, notes: dict[str, str],
               main: str) -> SetNote | None:
    """The note edit that `disk` (a tracked file changed since its last write) carries for `owner`, if any."""
    if owner is None:
        return None
    generated, body = split_notes(disk)
    has_marker = NOTES_MARKER in generated
    if not has_marker:
        body = disk.strip()
    current = owner_of(path, conn, main)
    if current != owner and (not body or body == (notes.get(current) or "").strip()):
        return None
    stored = notes.get(owner)
    if body == (stored or "").strip():
        return None
    if not body and not (has_marker and current == owner):
        return None
    return SetNote(owner, body, text_hash(stored) if stored is not None else None)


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
    tracked files no longer rendered. `main` is the paper's main file (for note owners).

    A tracked file whose disk content changed since its last write and still carries a note edit
    that is not stored (saved after ingest ran) is neither replaced nor deleted; the next sync
    ingests it. Edits to the generated part alone are overwritten, as on every regeneration.
    """
    vault = Path(vault)
    snapshot = current_snapshot(conn)
    snapshot_id = snapshot["id"] if snapshot is not None else None
    tracked = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT path, sha256, owner_id FROM vault_files")}
    notes = _notes(conn)

    def unsaved_edit(path: str, disk: str | None) -> bool:
        if disk is None or path not in tracked or _sha(disk) == tracked[path][0]:
            return False
        return _user_edit(conn, path, disk, tracked[path][1], notes, main) is not None

    written, skipped, unchanged = [], [], 0
    for path in sorted(files):
        content = _normalise(files[path])
        sha = _sha(content)
        disk = _read(vault / path)
        if disk is not None and _sha(disk) == sha:
            unchanged += 1
        elif unsaved_edit(path, disk):
            skipped.append(path)
            continue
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
    deleted = []
    for path in sorted(p for p in tracked if p not in files):
        if unsaved_edit(path, _read(vault / path)):
            skipped.append(path)
            continue
        (vault / path).unlink(missing_ok=True)
        conn.execute("DELETE FROM vault_files WHERE path=?", (path,))
        conn.commit()
        deleted.append(path)
    return WriteReport(written, deleted, unchanged, skipped)


def _run(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(args, check=check, capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})


def _git(git_dir: Path, vault: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return _run(["git", *GIT_IDENTITY, f"--git-dir={git_dir}", f"--work-tree={vault}", *args], check)


# Colours of Obsidian's graph view, written once so a freshly opened vault reads like the app:
# the user's flags first (the first matching group wins), then the kinds of note.
_GRAPH_GROUPS = (("tag:#flag/key", 0xB98300), ("tag:#flag/weak", 0xD2452E), ("tag:#flag/unclear", 0xC2681B),
                 ("tag:#flag/cite", 0x7A52C7), ("tag:#flag/cut", 0x7D7B76), ("tag:#flag/move", 0x2F6FD0),
                 ("tag:#flag/done", 0x2A8F66), ("path:notes", 0xE4572E), ("path:figures", 0x1C8566),
                 ("path:sections", 0x8C877B), ("path:reports", 0x4A4A4A))


def ensure_obsidian_config(vault: Path) -> bool:
    """Create `.obsidian/graph.json` when the vault has no `.obsidian` folder yet. After that the
    folder belongs to Obsidian and the user: it is never read or written again. True when created."""
    conf = Path(vault) / ".obsidian"
    if conf.exists():
        return False
    conf.mkdir(parents=True)
    graph = {"colorGroups": [{"query": q, "color": {"a": 1, "rgb": rgb}} for q, rgb in _GRAPH_GROUPS],
             "showTags": False, "showAttachments": False, "hideUnresolved": True, "showOrphans": True}
    (conf / "graph.json").write_text(json.dumps(graph, indent=2) + "\n", encoding="utf-8")
    return True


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
