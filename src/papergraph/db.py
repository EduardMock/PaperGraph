from __future__ import annotations

import sqlite3
from pathlib import Path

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

PHASE1_TABLES: frozenset[str] = frozenset({
    "meta", "id_seq", "events", "snapshots", "units", "sentences", "unit_history", "refs", "todos",
    "dormant", "findings", "notes", "section_settings", "vault_files", "sync_runs", "fts",
})


# Tables added after phase 1. Created on every connect, so an older database gains them in place.
EXTRA_SCHEMA = """
CREATE TABLE IF NOT EXISTS flags(owner_id TEXT PRIMARY KEY, flag TEXT NOT NULL, updated_seq INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS user_links(id TEXT PRIMARY KEY, src TEXT NOT NULL, dst TEXT NOT NULL,
  label TEXT NOT NULL DEFAULT '', created_seq INTEGER NOT NULL);
"""


def connect(path: Path) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
    if not exists:
        conn.executescript(SCHEMA)
    conn.executescript(EXTRA_SCHEMA)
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
