from __future__ import annotations

import dataclasses
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from papergraph.db import next_id
from papergraph.gitmirror import CommitInfo
from papergraph.store import apply_snapshot
from papergraph.texparse import ParsedDoc
from papergraph.textnorm import text_hash

STALE_MARKER = "\n\n<!-- papergraph: an older edit of this note follows -->\n\n"
MODES = ("observe", "suggest", "live")
FLAGS = ("key", "weak", "unclear", "cite", "cut", "move", "done")   # the user's own marks on a unit


@dataclass(frozen=True)
class SetNote:
    owner_id: str
    body: str
    base_hash: str | None  # text_hash of the body the editor started from; None = unconditional


@dataclass(frozen=True)
class DismissFinding:
    fp: str
    reason: str


@dataclass(frozen=True)
class SetWordTarget:
    section_id: str
    words: int | None


@dataclass(frozen=True)
class SetSectionMode:
    section_id: str
    mode: str  # observe | suggest | live


@dataclass(frozen=True)
class SetFlag:
    owner_id: str
    flag: str | None  # one of FLAGS; None clears


@dataclass(frozen=True)
class AddLink:
    src: str
    dst: str
    label: str


@dataclass(frozen=True)
class RemoveLink:
    link_id: str


@dataclass(frozen=True)
class SyncSnapshot:
    commit: CommitInfo
    docs: tuple[ParsedDoc, ...]
    bib_keys: frozenset[str]
    reparse: bool = False   # same commit, newer parser: update the stored units in place


@dataclass(frozen=True)
class Result:
    seq: int
    status: str  # applied | noop | rejected
    reason: str | None


Handler = Callable[[sqlite3.Connection, Any, int], tuple[str, str | None]]


def _set_note(conn: sqlite3.Connection, cmd: SetNote, seq: int) -> tuple[str, str | None]:
    row = conn.execute("SELECT body FROM notes WHERE owner_id=?", (cmd.owner_id,)).fetchone()
    body, reason = cmd.body, None
    if row is not None:
        existing = row[0]
        if existing == cmd.body:
            return "noop", None
        if cmd.base_hash is not None and cmd.base_hash != text_hash(existing):
            body, reason = cmd.body + STALE_MARKER + existing, "stale-base"
    conn.execute(
        "INSERT INTO notes(owner_id, body, updated_seq) VALUES(?,?,?) "
        "ON CONFLICT(owner_id) DO UPDATE SET body=excluded.body, updated_seq=excluded.updated_seq",
        (cmd.owner_id, body, seq),
    )
    return "applied", reason


def _dismiss_finding(conn: sqlite3.Connection, cmd: DismissFinding, seq: int) -> tuple[str, str | None]:
    row = conn.execute("SELECT status FROM findings WHERE fp=?", (cmd.fp,)).fetchone()
    if row is None:
        return "rejected", "unknown finding"
    if row[0] == "dismissed":
        return "noop", None
    conn.execute("UPDATE findings SET status='dismissed', dismissed_seq=? WHERE fp=?", (seq, cmd.fp))
    return "applied", None


def _upsert_setting(conn: sqlite3.Connection, section_id: str, column: str, value: Any) -> tuple[str, str | None]:
    row = conn.execute(f"SELECT {column} FROM section_settings WHERE section_id=?", (section_id,)).fetchone()
    if row is not None and row[0] == value:
        return "noop", None
    if row is None and value is None:
        return "noop", None
    conn.execute(
        f"INSERT INTO section_settings(section_id, {column}) VALUES(?,?) "
        f"ON CONFLICT(section_id) DO UPDATE SET {column}=excluded.{column}",
        (section_id, value),
    )
    return "applied", None


def _set_word_target(conn: sqlite3.Connection, cmd: SetWordTarget, seq: int) -> tuple[str, str | None]:
    return _upsert_setting(conn, cmd.section_id, "word_target", cmd.words)


def _set_section_mode(conn: sqlite3.Connection, cmd: SetSectionMode, seq: int) -> tuple[str, str | None]:
    if cmd.mode not in MODES:
        return "rejected", f"invalid mode {cmd.mode!r}"
    return _upsert_setting(conn, cmd.section_id, "mode", cmd.mode)


def _is_unit(conn: sqlite3.Connection, uid: str) -> bool:
    return conn.execute("SELECT 1 FROM units WHERE id=?", (uid,)).fetchone() is not None


def _set_flag(conn: sqlite3.Connection, cmd: SetFlag, seq: int) -> tuple[str, str | None]:
    if cmd.flag is not None and cmd.flag not in FLAGS:
        return "rejected", f"invalid flag {cmd.flag!r}"
    if not _is_unit(conn, cmd.owner_id):
        return "rejected", "unknown unit"
    row = conn.execute("SELECT flag FROM flags WHERE owner_id=?", (cmd.owner_id,)).fetchone()
    if (row["flag"] if row else None) == cmd.flag:
        return "noop", None
    if cmd.flag is None:
        conn.execute("DELETE FROM flags WHERE owner_id=?", (cmd.owner_id,))
    else:
        conn.execute("INSERT INTO flags(owner_id, flag, updated_seq) VALUES(?,?,?) ON CONFLICT(owner_id) "
                     "DO UPDATE SET flag=excluded.flag, updated_seq=excluded.updated_seq", (cmd.owner_id, cmd.flag, seq))
    return "applied", None


def _add_link(conn: sqlite3.Connection, cmd: AddLink, seq: int) -> tuple[str, str | None]:
    if cmd.src == cmd.dst or not _is_unit(conn, cmd.src) or not _is_unit(conn, cmd.dst):
        return "rejected", "a link needs two different known units"
    label = " ".join(cmd.label.split())[:200]
    if conn.execute("SELECT 1 FROM user_links WHERE src=? AND dst=? AND label=?", (cmd.src, cmd.dst, label)).fetchone():
        return "noop", None
    conn.execute("INSERT INTO user_links(id, src, dst, label, created_seq) VALUES(?,?,?,?,?)",
                 (next_id(conn, "l"), cmd.src, cmd.dst, label, seq))
    return "applied", None


def _remove_link(conn: sqlite3.Connection, cmd: RemoveLink, seq: int) -> tuple[str, str | None]:
    if conn.execute("DELETE FROM user_links WHERE id=?", (cmd.link_id,)).rowcount == 0:
        return "rejected", "unknown link"
    return "applied", None


def _sync_snapshot(conn: sqlite3.Connection, cmd: SyncSnapshot, seq: int) -> tuple[str, str | None]:
    if conn.execute("SELECT 1 FROM snapshots WHERE sha=?", (cmd.commit.sha,)).fetchone() and not cmd.reparse:
        return "noop", "known sha"
    apply_snapshot(conn, seq, cmd)
    return "applied", None


HANDLERS: dict[type, Handler] = {
    SetNote: _set_note,
    DismissFinding: _dismiss_finding,
    SetWordTarget: _set_word_target,
    SetSectionMode: _set_section_mode,
    SyncSnapshot: _sync_snapshot,
    SetFlag: _set_flag,
    AddLink: _add_link,
    RemoveLink: _remove_link,
}

# Event payload per command type; the default is dataclasses.asdict. Never paper text.
PAYLOADS: dict[type, Callable[[Any], dict]] = {
    SetNote: lambda c: {"owner_id": c.owner_id, "len": len(c.body), "base_hash": c.base_hash},
    SyncSnapshot: lambda c: {
        "sha": c.commit.sha,
        "files": [d.file for d in c.docs],
        "sections": sum(len(d.sections) for d in c.docs),
        "blocks": sum(len(d.blocks) for d in c.docs),
        "sentences": sum(len(b.sentences) for d in c.docs for b in d.blocks),
    },
}


def execute(conn: sqlite3.Connection, cmd: Any, actor: str, surface: str) -> Result:
    handler = HANDLERS.get(type(cmd))
    if handler is None:
        raise TypeError(f"unknown command type: {type(cmd).__name__}")
    payload = json.dumps(PAYLOADS.get(type(cmd), dataclasses.asdict)(cmd), sort_keys=True)
    if conn.in_transaction:
        raise RuntimeError("execute() needs a connection with no open transaction")
    conn.execute("BEGIN IMMEDIATE")
    try:
        seq = conn.execute("SELECT coalesce(max(seq),0)+1 FROM events").fetchone()[0]
        status, reason = handler(conn, cmd, seq)
        conn.execute(
            "INSERT INTO events(seq, ts, actor, surface, command, payload, result, reason) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (seq, datetime.now(timezone.utc).isoformat(timespec="seconds"), actor, surface,
             type(cmd).__name__, payload, status, reason),
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return Result(seq, status, reason)
