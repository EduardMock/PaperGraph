"""The sync pipeline: mirror -> snapshot -> lint -> vault, under a per-paper lock. Nothing here pushes."""
from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from papergraph.commands import SetNote, SetSectionMode, SetWordTarget, SyncSnapshot, execute
from papergraph.config import Config, PaperConfig
from papergraph.db import connect
from papergraph.gitmirror import Mirror
from papergraph.lint import bind_units, lint_docs, record_findings
from papergraph.store import SnapshotStats, current_snapshot, current_units, last_stats
from papergraph.textnorm import TEXT_VERSION, to_plain
from papergraph.texitems import bib_files, bib_items, parse_bib_keys
from papergraph.texparse import parse_project
from papergraph.vault.render import NOTE_KINDS, render_vault
from papergraph.vaultview import save_own_note
from papergraph.vault.writer import WriteReport, apply_user_edits, commit_vault, ensure_obsidian_config, write_vault

LINTED_KEY = "linted_snapshot"
BIB_KEY = "bibliography"   # meta: the bib files and inline bibitems of the current snapshot


@dataclass(frozen=True)
class SyncReport:
    key: str
    sha: str
    changed: bool
    stats: SnapshotStats | None
    findings_open: int
    write: WriteReport


class Locked(Exception):
    """Another sync of the same paper holds the lock."""


def actor() -> str:
    return os.environ.get("USER", "papergraph")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _snapshot(conn: sqlite3.Connection, mirror: Mirror, paper: PaperConfig, who: str,
              store: bool) -> SnapshotStats | None:
    """Parse the branch head, lint it, store it as a snapshot when `store`, and record its findings.

    Lint runs before the snapshot commits, so a lint failure never leaves a stored sha without findings.
    Its location keys are bound to unit ids once the snapshot is stored.
    The meta key LINTED_KEY commits together with the findings; a sync that died in between re-lints.
    Returns stats when a new snapshot was stored.
    """
    commit = mirror.log(paper.branch, limit=1)[0]
    tree = set(mirror.ls(commit.sha))
    docs = parse_project(lambda f: mirror.read(commit.sha, f), tree, paper.main, paper.si,
                         abstract_macro=paper.abstract_macro)
    bib_keys, bib = _bibliography(docs, tree, lambda f: mirror.read(commit.sha, f))
    targets = {r["slug"]: r["word_target"] for r in conn.execute(
        "SELECT u.slug, ss.word_target FROM section_settings ss JOIN units u ON u.id = ss.section_id "
        "WHERE u.kind='section' AND u.retired_snapshot IS NULL AND ss.word_target IS NOT NULL")}
    targets.update(paper.word_targets)
    findings = lint_docs(docs, bib_keys, targets)
    reparse = not store and _text_stale(conn)   # same commit, newer parser or text rules: re-parse it in place
    applied = (store or reparse) and execute(conn, SyncSnapshot(commit, tuple(docs), bib_keys or frozenset(), reparse),
                                             who, "system").status == "applied"
    snapshot_id = current_snapshot(conn)["id"]
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (BIB_KEY, json.dumps(bib)))
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (LINTED_KEY, str(snapshot_id)))
    conn.execute("INSERT INTO meta(key, value) VALUES('text_version', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (TEXT_VERSION,))
    record_findings(conn, snapshot_id, bind_units(conn, findings))  # commits the meta rows with the findings
    return last_stats(conn) if applied else None


def _bibliography(docs, tree, read) -> tuple[frozenset[str] | None, dict]:
    """Cite keys of the .bib files and inline \\bibitem entries, and the meta record the viewer reads
    ({"files": [...], "items": {key: plain text}}). Keys are None when there is no bibliography at all."""
    files, keys = [], set()
    for f in bib_files(docs, tree):
        try:
            keys |= parse_bib_keys(read(f))
            files.append(f)
        except FileNotFoundError:
            pass
    items: dict[str, str] = {}
    for d in docs:
        for k, tex in bib_items(d).items():
            items.setdefault(k, " ".join(to_plain(tex).split()))
    keys |= set(items)
    return (frozenset(keys) if files or items else None), {"files": files, "items": items}


def _text_stale(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM meta WHERE key='text_version'").fetchone()
    return row is not None and row[0] != TEXT_VERSION   # no row yet: the first sync records it


def _linted(conn: sqlite3.Connection, snap: sqlite3.Row) -> bool:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (LINTED_KEY,)).fetchone()
    return row is not None and row[0] == str(snap["id"])


def _apply_settings(conn: sqlite3.Connection, paper: PaperConfig, who: str) -> None:
    """Push config word targets and section modes (keyed by slug) into section_settings when they differ."""
    sections = {r["slug"]: r["id"] for r in current_units(conn, "section")}
    stored = {r["section_id"]: r for r in conn.execute("SELECT * FROM section_settings")}
    for column, values, make in (("word_target", paper.word_targets, SetWordTarget),
                                 ("mode", paper.section_modes, SetSectionMode)):
        for slug, value in values.items():
            uid = sections.get(slug)
            if uid is None:
                print(f"papergraph: {paper.key}: unknown section slug {slug!r} in config {column}",
                      file=sys.stderr)
                continue
            row = stored.get(uid)
            if row is None or row[column] != value:
                execute(conn, make(uid, value), who, "system")


def sync_paper(cfg: Config, key: str, force: bool = False, fetch: bool = True) -> SyncReport:
    paper = cfg.papers[key]
    lock = cfg.lock_path(key)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Locked(key) from None
        return _sync_locked(cfg, paper, force, fetch)


def _sync_locked(cfg: Config, paper: PaperConfig, force: bool, fetch: bool) -> SyncReport:
    key, who, started, sha = paper.key, actor(), _now(), None
    conn = connect(cfg.db_path(key))
    try:
        try:
            mirror = Mirror.ensure(cfg.mirror_path(key), paper.source_clone)
            if fetch:
                mirror.fetch()
            sha = mirror.head(paper.branch)
            vault = cfg.vault_path(key)
            apply_user_edits(conn, vault, main=paper.main, actor=who)
            snap = current_snapshot(conn)
            new_sha = force or snap is None or snap["sha"] != sha
            stats = None
            if new_sha or not _linted(conn, snap) or _text_stale(conn):
                stats = _snapshot(conn, mirror, paper, who, store=new_sha)
            changed = stats is not None
            _apply_settings(conn, paper, who)
            write = write_vault(conn, vault, render_vault(conn, paper), main=paper.main)
            ensure_obsidian_config(vault)
            commit_vault(vault, cfg.vault_git_path(key), f"papergraph: {key}: {sha}")
            findings_open = conn.execute("SELECT count(*) FROM findings WHERE status='open'").fetchone()[0]
        except BaseException:
            try:
                if conn.in_transaction:
                    conn.rollback()
                _record_run(conn, started, sha, None, "error")
            except Exception:
                pass  # the original failure is what matters
            raise
        _record_run(conn, started, sha, len(write.written), "ok")
    finally:
        conn.close()
    return SyncReport(key, sha, changed, stats, findings_open, write)


def web_command(cfg: Config, key: str, cmd: object, wait: float = 20.0) -> tuple[str, str | None]:
    """Run one command from the viewer and bring the vault in step, under the sync lock.

    Vault edits are ingested first, so a note changed in Obsidian meanwhile is never overwritten:
    with a stale base both texts are kept. Returns the command's (status, reason)."""
    paper = cfg.papers[key]
    lock = cfg.lock_path(key)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as fh:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Locked(key) from None
                time.sleep(0.2)
        conn = connect(cfg.db_path(key))
        try:
            who, vault = actor(), cfg.vault_path(key)
            apply_user_edits(conn, vault, main=paper.main, actor=who)
            res = execute(conn, cmd, who, "web")
            if res.status == "applied":
                write_vault(conn, vault, render_vault(conn, paper), main=paper.main)
                commit_vault(vault, cfg.vault_git_path(key), f"papergraph: {key}: {type(cmd).__name__}")
        finally:
            conn.close()
    return res.status, res.reason


def save_own(cfg: Config, key: str, path: str, content: str, base_sha: str | None) -> tuple[str, str | None]:
    """Create or replace one of the user's own notes under notes/ and commit the vault, under the sync lock."""
    lock = cfg.lock_path(key)
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        vault = cfg.vault_path(key)
        status, reason = save_own_note(vault, path, content, base_sha)
        if status == "applied":
            commit_vault(vault, cfg.vault_git_path(key), f"papergraph: {key}: note {path}")
    return status, reason


def edit_note(cfg: Config, key: str, owner_id: str, body: str, base_hash: str | None) -> tuple[str, str | None]:
    """Store a note typed in the viewer; notes belong to the units that have a vault note."""
    conn = connect(cfg.db_path(key))
    try:
        unit = conn.execute("SELECT kind FROM units WHERE id = ?", (owner_id,)).fetchone()
    finally:
        conn.close()
    if unit is None or unit["kind"] not in NOTE_KINDS:
        raise ValueError(f"{owner_id!r} is not a section, paragraph, figure or table")
    return web_command(cfg, key, SetNote(owner_id, body.strip(), base_hash))


def _record_run(conn: sqlite3.Connection, started: str, sha: str | None, files_written: int | None, status: str) -> None:
    conn.execute("INSERT INTO sync_runs(started_at, finished_at, sha, files_written, status) VALUES(?,?,?,?,?)",
                 (started, _now(), sha, files_written, status))
    conn.commit()
