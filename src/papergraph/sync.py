"""The sync pipeline: mirror -> snapshot -> lint -> vault, under a per-paper lock. Nothing here pushes."""
from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from papergraph.commands import STALE_EDIT, DecideEdit, IngestLiterature, SetNote, SetSectionMode, SetWordTarget, SyncSnapshot, execute, raw_hash
from papergraph.config import Config, PaperConfig
from papergraph.db import connect
from papergraph.dependencies import refresh_evidence
from papergraph.gitmirror import Mirror
from papergraph.lint import bind_units, lint_docs, record_findings
from papergraph.literature import (LEVELS, Library, read_dois, read_review, refresh_dois, review_files, review_problems,
                                   stored_reviews)
from papergraph.store import EDITABLE_KINDS, SnapshotStats, current_snapshot, current_units, last_stats, unit_raw
from papergraph.textnorm import TEXT_VERSION, same_tex, text_hash, to_plain
from papergraph.texitems import bib_files, bib_items, parse_bib_keys
from papergraph.texparse import parse_project
from papergraph.vault.render import JOBS_KEY, NOTE_KINDS, render_vault
from papergraph.vaultview import save_own_note
from papergraph.vault.writer import (WriteReport, apply_user_edits, commit_vault, ensure_obsidian_config, index_problem,
                                     is_moving, refresh_index, write_vault)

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
    docs, bib_keys, bib = parse_commit(mirror, paper, commit.sha)
    findings = lint_docs(docs, bib_keys, word_targets(conn, paper))
    reparse = not store and _text_stale(conn)   # same commit, newer parser or text rules: re-parse it in place
    applied = (store or reparse) and execute(conn, SyncSnapshot(commit, tuple(docs), bib_keys or frozenset(), reparse),
                                             who, "system").status == "applied"
    snapshot_id = current_snapshot(conn)["id"]
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (BIB_KEY, json.dumps(bib)))
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (JOBS_KEY, json.dumps(paragraph_jobs(conn, docs))))
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (LINTED_KEY, str(snapshot_id)))
    conn.execute("INSERT INTO meta(key, value) VALUES('text_version', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (TEXT_VERSION,))
    record_findings(conn, snapshot_id, bind_units(conn, findings))  # commits the meta rows with the findings
    return last_stats(conn) if applied else None


def paragraph_jobs(conn: sqlite3.Connection, docs) -> dict[str, list[str]]:
    """Unit id -> its `% job:` lines: the comment right after a marker `% --- paragraph ---` says what the paragraph
    is for. It is kept beside the store: comments are no part of a unit's hash, words or plain text."""
    from papergraph.prepare import _JOB, regions   # prepare builds on this module
    units = {(r["file"], r["start_off"]): r["id"] for r in current_units(conn, "paragraph")}
    out: dict[str, list[str]] = {}
    for d in docs:
        at, on_line = {}, {}
        for c in d.lex.comments:
            if c.full_line:
                at[c.span.start], on_line[c.line] = c, c
        for r in regions(d):
            job = on_line.get(at[r.span.start].line + 1) if r.marker and r.span.start in at else None
            if job is None or not _JOB.fullmatch(job.text):
                continue
            block = next((b for b in d.blocks if b.kind == "paragraph" and b.span.end > r.span.start and b.span.start < r.span.end), None)
            uid = units.get((d.file, block.span.start)) if block is not None else None
            if uid is not None:
                out.setdefault(uid, []).append(job.text.partition("job:")[2].strip())
    return out


def parse_commit(mirror: Mirror, paper: PaperConfig, sha: str, overlay: dict[str, str] | None = None):
    """(docs, bib keys, bibliography record) of the paper at a commit; `overlay` replaces file contents."""
    tree = set(mirror.ls(sha))
    read = lambda f: overlay[f] if overlay and f in overlay else mirror.read(sha, f)
    docs = parse_project(read, tree, paper.main, paper.si, abstract_macro=paper.abstract_macro)
    return docs, *_bibliography(docs, tree, read)


def word_targets(conn: sqlite3.Connection, paper: PaperConfig) -> dict[str, int]:
    """Word target per section slug: the stored settings, then the config."""
    targets = {r["slug"]: r["word_target"] for r in conn.execute(
        "SELECT u.slug, ss.word_target FROM section_settings ss JOIN units u ON u.id = ss.section_id "
        "WHERE u.kind='section' AND u.retired_snapshot IS NULL AND ss.word_target IS NOT NULL")}
    return {**targets, **paper.word_targets}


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
    if row is not None and row[0] != TEXT_VERSION:   # no row yet: the first sync records it
        return True
    if row is not None and conn.execute("SELECT 1 FROM meta WHERE key=?", (JOBS_KEY,)).fetchone() is None:
        return True                                  # a store from before the job lines were kept
    # a store from before raw texts were kept
    return conn.execute(f"SELECT 1 FROM units WHERE kind IN ({','.join('?' * len(EDITABLE_KINDS))}) AND "
                        "retired_snapshot IS NULL AND id NOT IN (SELECT unit_id FROM unit_raw)",
                        EDITABLE_KINDS).fetchone() is not None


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


@contextmanager
def paper_lock(cfg: Config, key: str, wait: float = 0.0) -> Iterator[None]:
    """Hold the sync lock of a paper; Locked when another process still has it after `wait` seconds."""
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
        yield


def sync_paper(cfg: Config, key: str, force: bool = False, fetch: bool = True) -> SyncReport:
    with paper_lock(cfg, key):
        return sync_locked(cfg, cfg.papers[key], force, fetch)


def _open_raws(conn: sqlite3.Connection) -> dict[str, str | None]:
    return {r[0]: unit_raw(conn, r[0]) for r in conn.execute("SELECT unit_id FROM edits WHERE status='pending'")}


def _flag_conflicts(conn: sqlite3.Connection, before: dict[str, str | None], who: str) -> None:
    """Pending edits whose unit is gone or has another source text than the edit started from become
    conflicts. An edit whose text already is the source is left to the build that applied it."""
    for e in conn.execute("SELECT * FROM edits WHERE status='pending' ORDER BY id").fetchall():
        raw, old = unit_raw(conn, e["unit_id"]), before.get(e["unit_id"])
        if raw is not None and (same_tex(raw, e["new_tex"]) or
                                raw_hash(raw) == e["base_hash"] and (old is None or same_tex(raw, old))):
            continue
        execute(conn, DecideEdit(e["id"], "conflict", STALE_EDIT if raw is not None else "the unit left the paper"),
                who, "system")


def write_projection(conn: sqlite3.Connection, cfg: Config, paper: PaperConfig, message: str) -> WriteReport:
    """Render the vault, write what changed and commit it. After a sync or a build, also refresh the search
    index. Its failure is a warning: the paper, the store and the vault are in step without it. The notes say
    that the index is out of date from the first failure to the next success."""
    vault, git_dir = cfg.vault_path(paper.key), cfg.vault_git_path(paper.key)

    def project(message: str) -> WriteReport:
        report = write_vault(conn, vault, render_vault(conn, paper), main=paper.main)
        ensure_obsidian_config(vault)
        if is_moving(conn):                    # a move below wiki/ is one commit or none
            print(f"papergraph: {paper.key}: notes were edited while the vault moved below wiki/; the next sync finishes it",
                  file=sys.stderr)
        else:
            commit_vault(vault, git_dir, f"papergraph: {paper.key}: {message}")
        return report
    shown = index_problem(conn) is not None
    report = last = project(message)
    if message not in ("build", current_snapshot(conn)["sha"]):   # not after a single command: the index takes some seconds
        return report
    while True:
        problem = refresh_index(conn, vault, git_dir, paper.index_cmd, last)
        if problem:
            print(f"papergraph: {paper.key}: warning: {problem}", file=sys.stderr)
        if shown == (problem is not None):
            return report
        shown = problem is not None            # the notes say so too, and a good index is one of these notes
        last = project("the search index is out of date" if problem else "the search index is refreshed")
        report = WriteReport([*report.written, *(p for p in last.written if p not in report.written)], report.deleted,
                             report.unchanged, last.skipped)
        if problem:
            return report


def sync_locked(cfg: Config, paper: PaperConfig, force: bool, fetch: bool) -> SyncReport:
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
            stats, before = None, _open_raws(conn)
            if new_sha or not _linted(conn, snap) or _text_stale(conn):
                stats = _snapshot(conn, mirror, paper, who, store=new_sha)
            refresh_evidence(conn, mirror, paper)
            changed = stats is not None
            refresh_dois(conn, mirror, current_snapshot(conn)["sha"])
            _flag_conflicts(conn, before, who)
            _apply_settings(conn, paper, who)
            write = write_projection(conn, cfg, paper, sha)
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


def run_command(cfg: Config, key: str, make: Callable[[sqlite3.Connection], object], surface: str,
                wait: float = 20.0) -> tuple[str, str | None]:
    """Run the command `make` returns and bring the vault in step, under the sync lock.

    Vault edits are ingested first (`make` sees them), so a note changed in Obsidian meanwhile is never
    overwritten: with a stale base both texts are kept. Returns the command's (status, reason)."""
    paper = cfg.papers[key]
    with paper_lock(cfg, key, wait):
        conn = connect(cfg.db_path(key))
        try:
            who, vault = actor(), cfg.vault_path(key)
            ingested, message = apply_user_edits(conn, vault, main=paper.main, actor=who), None
            try:
                cmd = make(conn)
                res = execute(conn, cmd, who, surface)
                if res.status != "rejected":   # a noop ProposeEdit can withdraw an edit
                    message = type(cmd).__name__
            finally:                           # what was read from the vault is stored, so the notes have to show it
                if message or ingested:
                    write_projection(conn, cfg, paper, message or "edits of the vault")
        finally:
            conn.close()
    return res.status, res.reason


def save_own(cfg: Config, key: str, path: str, content: str, base_sha: str | None) -> tuple[str, str | None]:
    """Create or replace one of the user's own notes under notes/ and commit the vault, under the sync lock."""
    with paper_lock(cfg, key, wait=20.0):
        vault = cfg.vault_path(key)
        status, reason = save_own_note(vault, path, content, base_sha)
        if status == "applied":
            conn = connect(cfg.db_path(key))
            try:
                moving = is_moving(conn)       # then the next sync commits the note
            finally:
                conn.close()
            if not moving:
                commit_vault(vault, cfg.vault_git_path(key), f"papergraph: {key}: note {path}")
    return status, reason


def _check_note_owner(conn: sqlite3.Connection, owner_id: str) -> None:
    """Notes belong to the units that have a vault note."""
    unit = conn.execute("SELECT kind FROM units WHERE id = ?", (owner_id,)).fetchone()
    if unit is None or unit["kind"] not in NOTE_KINDS:
        raise ValueError(f"{owner_id!r} is not a section, paragraph, figure, table or equation")


def edit_note(cfg: Config, key: str, owner_id: str, body: str, base_hash: str | None) -> tuple[str, str | None]:
    """Store a note typed in the viewer."""
    conn = connect(cfg.db_path(key))
    try:
        _check_note_owner(conn, owner_id)
    finally:
        conn.close()
    return run_command(cfg, key, lambda conn: SetNote(owner_id, body.strip(), base_hash), "web")


def append_note(cfg: Config, key: str, owner_id: str, text: str, base_hash: str | None, surface: str) -> tuple[str, str | None]:
    """Add a paragraph to the note of a unit; what is there stays. `base_hash` is the hash of the note the
    writer has read (None: there was none); ValueError when the note is another one by now."""
    if not text.strip():
        raise ValueError("the text is empty")

    def make(conn: sqlite3.Connection) -> SetNote:
        _check_note_owner(conn, owner_id)
        row = conn.execute("SELECT body FROM notes WHERE owner_id=?", (owner_id,)).fetchone()
        if (text_hash(row[0]) if row else None) != base_hash:
            raise ValueError(f"the note of {owner_id} is not the one you have read; read the unit again")
        return SetNote(owner_id, f"{row[0] if row else ''}\n\n{text}".strip(), base_hash)
    return run_command(cfg, key, make, surface)


def ingest_reviews(cfg: Config, key: str, path: Path, surface: str, *, check: bool = False, remove: bool = False) -> tuple[str, list[str]]:
    """Take in the literature review notes at `path`, a file or a folder. `check` only looks for problems, `remove` takes the
    stored notes of this path out again. Returns (status, lines); all files are taken or none."""
    path, mirror = Path(os.path.abspath(path.expanduser())), Mirror(cfg.mirror_path(key))
    texts, left_out = ({}, []) if remove else review_files(path)
    here = lambda conn: [f for f in stored_reviews(conn) if f == str(path) or Path(f).is_relative_to(path)]

    def make(conn: sqlite3.Connection) -> IngestLiterature:
        if (snap := current_snapshot(conn)) is None:
            raise ValueError(f"{key} has no snapshot yet. Run sync first")
        if remove:
            if not here(conn):
                raise ValueError(f"no stored review note at {path}")
            return IngestLiterature(dict.fromkeys(here(conn)), {})
        keys = {p["key"] for t in texts.values() for p in read_review(t)[0] if p["key"]}
        dois = (read_dois if check else refresh_dois)(conn, mirror, snap["sha"])
        return IngestLiterature(texts, {"the .bib": dois, "Zotero": {k: i["doi"] for k, i in Library(cfg.zotero_dir).items(keys).items()}})
    conn = connect(cfg.db_path(key))
    try:
        gone = [f for f in here(conn) if not remove and f not in texts]
        if check:
            problems = review_problems({**stored_reviews(conn), **texts}, set(texts), make(conn).sources)
            status, reason = ("rejected", "\n".join([f"{len(problems)} problems", *problems])) if problems else ("ok", "nothing was stored")
    finally:
        conn.close()
    if not check:
        status, reason = run_command(cfg, key, make, surface)
    read = [read_review(t) for t in texts.values()]
    levels = Counter(c["source"] for papers, _, _ in read for p in papers for c in p["claims"])
    lines = [f"{status}" + (f": {reason}" if reason else "")]
    if texts:
        lines.append(f"{len(texts)} files: {sum(len(p) for p, _, _ in read)} entries, {sum(levels.values())} claims "
                     f"({', '.join(f'{levels[x]} {x}' for x in LEVELS)}), {sum(len(f) for _, f, _ in read)} findings")
    lines += [f"left out, no `type: literature-review`: {', '.join(left_out)}"] if left_out else []
    lines += [f"still stored, but not at this place any more: {f} (take it out with --remove)" for f in gone]
    return status, lines


def _record_run(conn: sqlite3.Connection, started: str, sha: str | None, files_written: int | None, status: str) -> None:
    conn.execute("INSERT INTO sync_runs(started_at, finished_at, sha, files_written, status) VALUES(?,?,?,?,?)",
                 (started, _now(), sha, files_written, status))
    conn.commit()
