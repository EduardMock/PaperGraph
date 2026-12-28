from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from papergraph.textnorm import lf, text_hash

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE id_seq(prefix TEXT PRIMARY KEY, next INTEGER NOT NULL);
CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, actor TEXT NOT NULL,
  surface TEXT NOT NULL, command TEXT NOT NULL, payload TEXT NOT NULL, base_sha TEXT, span_hash TEXT,
  result TEXT NOT NULL, reason TEXT);
CREATE TABLE snapshots(id INTEGER PRIMARY KEY, sha TEXT UNIQUE NOT NULL, parent_sha TEXT, committed_at TEXT,
  committer TEXT, message TEXT, origin TEXT NOT NULL, synced_seq INTEGER NOT NULL);
CREATE TABLE units(id TEXT PRIMARY KEY, kind TEXT NOT NULL, slug TEXT, file TEXT NOT NULL, parent_id TEXT,
  ord INTEGER NOT NULL, start_off INTEGER, end_off INTEGER, line_start INTEGER, line_end INTEGER,
  title TEXT, label TEXT, level INTEGER, text_hash TEXT NOT NULL, text_plain TEXT,
  words INTEGER NOT NULL DEFAULT 0, extra TEXT,
  first_snapshot INTEGER NOT NULL, last_snapshot INTEGER NOT NULL, retired_snapshot INTEGER);
CREATE TABLE sentences(id TEXT PRIMARY KEY, unit_id TEXT NOT NULL, ord INTEGER NOT NULL,
  start_off INTEGER NOT NULL, end_off INTEGER NOT NULL, line INTEGER NOT NULL,
  text_hash TEXT NOT NULL, text_plain TEXT NOT NULL,
  anchor_exact TEXT NOT NULL, anchor_prefix TEXT NOT NULL, anchor_suffix TEXT NOT NULL, role TEXT,
  first_snapshot INTEGER NOT NULL, last_snapshot INTEGER NOT NULL, retired_snapshot INTEGER);
CREATE TABLE unit_history(unit_id TEXT, snapshot_id INTEGER, text_hash TEXT, parent_id TEXT, ord INTEGER,
  PRIMARY KEY(unit_id, snapshot_id));
CREATE TABLE refs(id INTEGER PRIMARY KEY, sentence_id TEXT NOT NULL, kind TEXT NOT NULL,
  target TEXT NOT NULL, resolved INTEGER NOT NULL);
CREATE TABLE todos(id INTEGER PRIMARY KEY, file TEXT, line INTEGER, state TEXT NOT NULL, macro TEXT,
  text TEXT, section_id TEXT, pg_id TEXT);
CREATE TABLE dormant(id INTEGER PRIMARY KEY, file TEXT, line_start INTEGER, line_end INTEGER,
  section_id TEXT, text_plain TEXT, text_hash TEXT, headings TEXT, labels TEXT);
CREATE TABLE findings(fp TEXT PRIMARY KEY, rule TEXT NOT NULL, severity TEXT NOT NULL, file TEXT, line INTEGER,
  unit_id TEXT, message TEXT NOT NULL, first_snapshot INTEGER, last_snapshot INTEGER,
  status TEXT NOT NULL, dismissed_seq INTEGER);
CREATE TABLE notes(owner_id TEXT PRIMARY KEY, body TEXT NOT NULL, updated_seq INTEGER NOT NULL);
CREATE TABLE section_settings(section_id TEXT PRIMARY KEY, mode TEXT, word_target INTEGER,
  todo_cap INTEGER NOT NULL DEFAULT 3);
CREATE TABLE vault_files(path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, owner_id TEXT, snapshot_id INTEGER);
CREATE TABLE sync_runs(id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT, sha TEXT,
  files_written INTEGER, status TEXT);
CREATE VIRTUAL TABLE fts USING fts5(owner_id UNINDEXED, kind UNINDEXED, text);
CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
"""

# Tables added after phase 1. Created on every connect, so an older database gains them in place.
EXTRA_SCHEMA = """
CREATE TABLE IF NOT EXISTS flags(owner_id TEXT PRIMARY KEY, flag TEXT NOT NULL, updated_seq INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS user_links(id TEXT PRIMARY KEY, src TEXT NOT NULL, dst TEXT NOT NULL,
  label TEXT NOT NULL DEFAULT '', created_seq INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS unit_raw(unit_id TEXT PRIMARY KEY, raw TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bullets(unit_id TEXT PRIMARY KEY, body TEXT NOT NULL, updated_seq INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS bullet_versions(unit_id TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL,
  digest TEXT NOT NULL, sha TEXT, seq INTEGER NOT NULL, source TEXT, PRIMARY KEY(unit_id, version));
CREATE TABLE IF NOT EXISTS edits(id TEXT PRIMARY KEY, unit_id TEXT NOT NULL, base_hash TEXT NOT NULL,
  new_tex TEXT NOT NULL, origin TEXT NOT NULL, allow_anchors INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
  reason TEXT, commit_sha TEXT, created_seq INTEGER NOT NULL, decided_seq INTEGER, record TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS edits_open ON edits(unit_id) WHERE status IN ('pending', 'conflict');
CREATE TABLE IF NOT EXISTS identity_hints(text_hash TEXT NOT NULL, kind TEXT NOT NULL, unit_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS prepared_files(file TEXT PRIMARY KEY, prep_id TEXT NOT NULL, before TEXT NOT NULL,
  after TEXT NOT NULL, units TEXT NOT NULL, given_up INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS build_baselines(sha TEXT PRIMARY KEY, undefined INTEGER, pages INTEGER, ok INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS renderings(id INTEGER PRIMARY KEY, unit_id TEXT NOT NULL, bullet_version INTEGER NOT NULL,
  source_base TEXT NOT NULL, dependencies TEXT NOT NULL, dependency_digest TEXT NOT NULL, style TEXT NOT NULL,
  style_digest TEXT NOT NULL, procedure_digest TEXT NOT NULL, candidate_digest TEXT NOT NULL, review TEXT NOT NULL,
  reviewer TEXT NOT NULL, edit_id TEXT NOT NULL UNIQUE, commit_sha TEXT NOT NULL, seq INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS evidence_values(kind TEXT NOT NULL, name TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(kind, name));
CREATE TABLE IF NOT EXISTS unit_content(unit_id TEXT PRIMARY KEY, digest TEXT NOT NULL, snapshot_id INTEGER);
CREATE TABLE IF NOT EXISTS literature_notes(file TEXT PRIMARY KEY, body TEXT NOT NULL, seq INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS literature_refs(id TEXT PRIMARY KEY, doi TEXT NOT NULL, key TEXT NOT NULL, title TEXT NOT NULL,
  seq INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS splits(unit_id TEXT PRIMARY KEY, origin_id TEXT NOT NULL, origin_hash TEXT NOT NULL, seq INTEGER NOT NULL);
""" + "".join(f"""
CREATE TRIGGER IF NOT EXISTS {t}_no_{what.lower()} BEFORE {what} ON {t} BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END;"""
              for t in ("bullet_versions", "renderings") for what in ("UPDATE", "DELETE")) + "".join(f"""
CREATE TRIGGER IF NOT EXISTS {t}_no_replace BEFORE INSERT ON {t} WHEN EXISTS (SELECT 1 FROM {t} WHERE {same})
  BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END;"""
              for t, same in (("events", "seq = NEW.seq"), ("renderings", "id = NEW.id OR edit_id = NEW.edit_id"),
                              ("bullet_versions", "unit_id = NEW.unit_id AND version = NEW.version OR seq = NEW.seq")))

OLD_BASE = "the base of this edit is from an older version of PaperGraph; compare it with the source and propose it again"


def exact_digest(text: str) -> str:
    """Digest of a text whose every character counts; only the kind of line end does not. Bullets, candidates
    and sheets are compared with it. textnorm.text_hash, which collapses white space, identifies units."""
    return hashlib.sha256(lf(text).encode("utf-8")).hexdigest()


def _accepted_to_versions(conn: sqlite3.Connection) -> None:
    """Move the table `acceptances` of an older database, one hash per unit, into bullet_versions, and drop it;
    the event log keeps every acceptance. Only a body that was not touched after its acceptance becomes a
    version: the old hash ignored line breaks, so it cannot say that a later body is the one the author saw.
    Each row must have its event, and an event gives one version, also when both tables exist. Anything else
    stops the start with the old table still there."""
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='acceptances'").fetchone() is None:
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='acceptances'").fetchone() is None:
            return   # another process was faster
        for unit, body_hash, seq in conn.execute("SELECT unit_id, body_hash, accepted_seq FROM acceptances").fetchall():
            e = conn.execute("SELECT payload FROM events WHERE seq=? AND command='AcceptBullets' AND result='applied'", (seq,)).fetchone()
            if e is None or json.loads(e[0]) != {"unit_id": unit, "body_hash": body_hash}:
                raise ValueError(f"the acceptance of {unit} has no matching event {seq}; restore a backup of the database")
        for unit, body, body_hash, sha, seq in conn.execute(
                "SELECT a.unit_id, b.body, a.body_hash, a.sha, a.accepted_seq FROM acceptances a JOIN bullets b "
                "ON b.unit_id = a.unit_id WHERE b.updated_seq < a.accepted_seq").fetchall():
            done = conn.execute("SELECT unit_id, body, digest FROM bullet_versions WHERE seq=?", (seq,)).fetchone()
            if done is not None:
                if tuple(done) != (unit, body, exact_digest(body)):
                    raise ValueError(f"event {seq} accepted other bullets than the stored version; restore a backup of the database")
            elif text_hash(body) == body_hash:
                conn.execute("INSERT INTO bullet_versions(unit_id, version, body, digest, sha, seq) SELECT ?, "
                             "coalesce(max(version), 0) + 1, ?, ?, ?, ? FROM bullet_versions WHERE unit_id=?",
                             (unit, body, exact_digest(body), sha, seq, unit))
        conn.execute("DROP TABLE acceptances")


def _exact_bases(conn: sqlite3.Connection) -> None:
    """Once per database: the column that holds the source text of an acceptance, and an end to the pending edits
    whose base is the old hash. That hash ignored line breaks, so it cannot say which text an edit started from."""
    done = lambda: conn.execute("PRAGMA user_version").fetchone()[0] >= 1
    if done():
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if done():
            return   # another process was faster
        if "source" not in {r[1] for r in conn.execute("PRAGMA table_info(bullet_versions)")}:
            conn.execute("ALTER TABLE bullet_versions ADD COLUMN source TEXT")
        for edit_id, in conn.execute("SELECT id FROM edits WHERE status='pending' ORDER BY id").fetchall():
            payload = json.dumps({"edit_id": edit_id, "status": "conflict", "reason": OLD_BASE, "commit_sha": None}, sort_keys=True)
            seq = conn.execute("INSERT INTO events(ts, actor, surface, command, payload, result) VALUES(?,?,?,?,?,?)",
                               (datetime.now(timezone.utc).isoformat(timespec="seconds"), "papergraph", "system", "DecideEdit",
                                payload, "applied")).lastrowid
            conn.execute("UPDATE edits SET status='conflict', reason=?, decided_seq=? WHERE id=?", (OLD_BASE, seq, edit_id))
        conn.execute("PRAGMA user_version=1")


def _edit_records(conn: sqlite3.Connection) -> None:
    """The column that holds the review record of an edit, for a database from before it."""
    has = lambda: "record" in {r[1] for r in conn.execute("PRAGMA table_info(edits)")}
    if has():
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if not has():   # else another process was faster
            conn.execute("ALTER TABLE edits ADD COLUMN record TEXT")


def connect(path: Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA recursive_triggers=ON")   # so that REPLACE runs into the triggers against DELETE
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
    if not exists:
        conn.executescript(SCHEMA)
    conn.executescript(EXTRA_SCHEMA)
    _accepted_to_versions(conn)
    _exact_bases(conn)
    _edit_records(conn)
    return conn


def next_id(conn: sqlite3.Connection, prefix: str, width: int = 4) -> str:
    """Allocate the next id for prefix; never reuses a number.

    Joins the caller's transaction if one is open; otherwise commits its own.
    """
    own = not conn.in_transaction
    n = conn.execute(
        "INSERT INTO id_seq(prefix, next) VALUES(?, 2) "
        "ON CONFLICT(prefix) DO UPDATE SET next = next + 1 RETURNING next - 1",
        (prefix,),
    ).fetchone()[0]
    if own:
        conn.commit()
    return f"{prefix}{n:0{width}d}"
