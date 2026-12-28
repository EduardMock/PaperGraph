from __future__ import annotations

import dataclasses
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from papergraph.db import exact_digest, next_id
from papergraph.gitmirror import CommitInfo, build_edits
from papergraph.literature import review_problems, store_reviews, stored_reviews
from papergraph.store import (EDITABLE_KINDS, acceptances, accepted_versions, applied_renderings, apply_snapshot,
                              current_snapshot, open_edit, released, unit_raw)
from papergraph.texparse import ParsedDoc
from papergraph.textnorm import lf, same_tex, text_hash

STALE_MARKER = "\n\n<!-- papergraph: an older edit of this note follows -->\n\n"
MODES = ("observe", "suggest", "live")
EDIT_STATES = ("pending", "conflict", "applied", "rejected", "withdrawn", "reverted")
CLEARED = "<!-- papergraph: the bullets were cleared after this text was started -->"
NO_BULLETS = "none"   # base hash of a unit that has no bullets yet
STALE_EDIT = "the source changed since this edit"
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
class SetBullets:
    unit_id: str
    body: str
    base_hash: str | None  # bullets_base of the bullets the editor started from; None = unconditional


@dataclass(frozen=True)
class AcceptBullets:
    unit_id: str
    digest: str   # exact_digest of the bullets the author has read


@dataclass(frozen=True)
class ReviewRecord:
    """What a proposed prose was written from and who reviewed it. It travels with the edit, and the build makes the
    RecordRendering from it."""
    bullets: str            # bullets_base of the accepted bullets the text was written from
    style: str
    style_digest: str
    procedure_digest: str   # of the instructions the writer followed
    reviewer: str
    review: str             # outcome: only `passed` is taken


@dataclass(frozen=True)
class ProposeEdit:
    unit_id: str
    new_tex: str
    base_hash: str  # raw_hash of the text the edit started from
    origin: str     # vault | cli | mcp
    allow_anchors: bool = False
    record: ReviewRecord | None = None


@dataclass(frozen=True)
class WithdrawEdit:
    unit_id: str
    origin: str = "vault"


@dataclass(frozen=True)
class DecideEdit:
    """Internal: the outcome of an edit, set by the build and the sync."""
    edit_id: str
    status: str  # one of EDIT_STATES
    reason: str | None = None
    commit_sha: str | None = None


@dataclass(frozen=True)
class RecordRendering:
    """What the prose of one applied edit was made from; see dependencies.rendering_state."""
    unit_id: str
    bullet_version: int
    source_base: str               # base_hash of the edit: the source text the candidate replaces
    dependencies: dict[str, str]   # dependencies.unit_dependencies for the candidate
    style: str
    style_digest: str
    procedure_digest: str
    candidate_digest: str          # exact_digest of the edit's new_tex
    review: str                    # outcome of the review: only `passed` is recorded
    reviewer: str                  # who reviewed it
    edit_id: str
    commit_sha: str


@dataclass(frozen=True)
class IngestLiterature:
    files: dict[str, str | None]         # absolute path of a review note -> its text; None takes the stored note out
    sources: dict[str, dict[str, str]]   # name of a source (.bib, Zotero) -> {citation key: DOI}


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


def raw_hash(raw: str) -> str:
    """Base of an edit and of an acceptance: the exact digest of the raw text. The stored text_hash of a unit, which
    collapses white space and blanks comments, only identifies units and never permits a write."""
    return exact_digest(raw)


def bullets_base(body: str | None) -> str:
    """What an editor of the bullets hands back to say which text it started from."""
    return exact_digest(body) if body else NO_BULLETS


def review_record(data: object) -> ReviewRecord:
    """The record that an agent hands in as JSON; ValueError says what is wrong with it."""
    names = [f.name for f in dataclasses.fields(ReviewRecord)]
    if not isinstance(data, dict) or set(data) != set(names) or not all(isinstance(v, str) and v.strip() for v in data.values()):
        raise ValueError(f"a review record is a JSON object with exactly these texts, none of them empty: {', '.join(names)}")
    return ReviewRecord(**data)


def dependency_digest(dependencies: dict[str, str]) -> str:
    return exact_digest(json.dumps(dependencies, sort_keys=True))


def _set_bullets(conn: sqlite3.Connection, cmd: SetBullets, seq: int) -> tuple[str, str | None]:
    if not _is_unit(conn, cmd.unit_id):
        return "rejected", "unknown unit"
    row = conn.execute("SELECT body FROM bullets WHERE unit_id=?", (cmd.unit_id,)).fetchone()
    body, reason = lf(cmd.body).strip(), None
    now = row[0] if row else ""
    if now == body:
        return "noop", None
    if cmd.base_hash is not None and cmd.base_hash != bullets_base(now):   # both texts stay, and neither is accepted
        body, reason = (body + STALE_MARKER + now if now else f"{body}\n\n{CLEARED}"), "stale-base"
    conn.execute("INSERT INTO bullets(unit_id, body, updated_seq) VALUES(?,?,?) ON CONFLICT(unit_id) "
                 "DO UPDATE SET body=excluded.body, updated_seq=excluded.updated_seq", (cmd.unit_id, body, seq))
    return "applied", reason


def _accept_bullets(conn: sqlite3.Connection, cmd: AcceptBullets, seq: int) -> tuple[str, str | None]:
    row = conn.execute("SELECT body FROM bullets WHERE unit_id=?", (cmd.unit_id,)).fetchone()
    if row is None or not row[0]:
        return "rejected", "the unit has no bullets"
    if exact_digest(row[0]) != cmd.digest:
        return "rejected", "the bullets changed; look at them again"
    if STALE_MARKER.strip() in row[0] or CLEARED in row[0]:
        return "rejected", "the bullets hold two versions after a conflict; keep one of them"
    raw = unit_raw(conn, cmd.unit_id)
    if raw is None:   # unit_raw has the live paragraphs and abstracts only
        return "rejected", "only the bullets of a live paragraph or abstract can be accepted"
    last, snap = accepted_versions(conn).get(cmd.unit_id), current_snapshot(conn)
    # The same bullets accepted for another text are a new version: it permits to replace that text.
    rendered, now = applied_renderings(conn).get(cmd.unit_id), raw_hash(raw.strip())
    if acceptances(conn).get(cmd.unit_id) == "yes" and \
            (released(last, rendered, now) or rendered is not None and rendered["candidate_digest"] == now):
        return "noop", f"already accepted as version {last['version']}"
    conn.execute("INSERT INTO bullet_versions(unit_id, version, body, digest, sha, seq, source) VALUES(?,?,?,?,?,?,?)",
                 (cmd.unit_id, last["version"] + 1 if last is not None else 1, row[0], cmd.digest,
                  snap["sha"] if snap else None, seq, raw_hash(raw.strip())))
    return "applied", None


def _record_rendering(conn: sqlite3.Connection, cmd: RecordRendering, seq: int) -> tuple[str, str | None]:
    """Only what belongs together and is in the paper is recorded. A build records after its sync and marks the
    edit as applied last: the record counts from then on, and an interrupted build repeats both."""
    row = {**dataclasses.asdict(cmd), "dependencies": json.dumps(cmd.dependencies, sort_keys=True),
           "dependency_digest": dependency_digest(cmd.dependencies)}
    old = conn.execute("SELECT * FROM renderings WHERE edit_id=?", (cmd.edit_id,)).fetchone()
    if old is not None:
        return ("noop", None) if all(old[k] == v for k, v in row.items()) else ("rejected", "the edit has another record")
    if cmd.review != "passed" or not all(x.strip() for x in (cmd.reviewer, cmd.style, cmd.style_digest, cmd.procedure_digest)):
        return "rejected", "a record needs a passed review with its reviewer, the style and the procedure"
    edit = conn.execute("SELECT * FROM edits WHERE id=? AND unit_id=?", (cmd.edit_id, cmd.unit_id)).fetchone()
    if edit is None or edit["status"] in ("rejected", "reverted"):
        return "rejected", "the unit has no edit with this id that a build can have applied"
    if cmd.candidate_digest != exact_digest(edit["new_tex"]):
        return "rejected", "the candidate is not the text of the edit"
    if cmd.source_base != edit["base_hash"]:
        return "rejected", "the edit started from another source text"
    if edit["commit_sha"] not in (None, cmd.commit_sha):
        return "rejected", "the edit was applied in another commit"
    commit, raw = conn.execute("SELECT * FROM snapshots WHERE sha=?", (cmd.commit_sha,)).fetchone(), unit_raw(conn, cmd.unit_id)
    if commit is None or cmd.edit_id not in build_edits(commit["message"] or ""):
        return "rejected", "the commit is not a synced build of this edit"
    if commit["id"] == current_snapshot(conn)["id"] and raw_hash((raw or "").strip()) != cmd.candidate_digest:
        return "rejected", "the paper does not have the candidate at this commit"
    versions = {r["version"]: r for r in conn.execute(
        "SELECT * FROM bullet_versions WHERE unit_id=? AND seq < ? ORDER BY version", (cmd.unit_id, commit["synced_seq"]))}
    if cmd.bullet_version not in versions or versions[cmd.bullet_version]["digest"] != versions[max(versions)]["digest"]:
        return "rejected", "this version of the bullets was not the accepted one at the commit"
    from papergraph.dependencies import Evidence   # it imports this module
    if not cmd.dependencies and raw is not None and \
            Evidence(conn).dependencies(cmd.unit_id, edit["new_tex"], versions[cmd.bullet_version]["body"]):
        return "rejected", "the dependencies are missing"
    conn.execute(f"INSERT INTO renderings({', '.join(row)}, seq) VALUES({', '.join('?' * len(row))}, ?)", (*row.values(), seq))
    return "applied", None


def _close_edit(conn: sqlite3.Connection, edit_id: str, status: str, reason: str | None, seq: int,
                commit_sha: str | None = None) -> None:
    conn.execute("UPDATE edits SET status=?, reason=?, commit_sha=coalesce(?, commit_sha), decided_seq=? WHERE id=?",
                 (status, reason, commit_sha, seq, edit_id))


_AUTHORS_EDIT = "{} is an open edit that the author made in the vault; the author builds it or restores the text in the note first"


def _propose_edit(conn: sqlite3.Connection, cmd: ProposeEdit, seq: int) -> tuple[str, str | None]:
    unit = conn.execute("SELECT kind, retired_snapshot FROM units WHERE id=?", (cmd.unit_id,)).fetchone()
    if unit is None or unit["retired_snapshot"] is not None:
        return "rejected", "unknown or retired unit"
    if unit["kind"] not in EDITABLE_KINDS:
        return "rejected", "only paragraphs and the abstract can be edited"
    raw = unit_raw(conn, cmd.unit_id)
    if raw is None:
        return "rejected", "the raw text is not stored yet; run a sync first"
    if cmd.record is not None and cmd.record.review != "passed":
        return "rejected", "only a text whose review passed can carry a review record"
    record = json.dumps(dataclasses.asdict(cmd.record), sort_keys=True) if cmd.record is not None else None
    # A unit never starts or ends with white space (see texparse._trim), so neither does its new text.
    new, old = lf(cmd.new_tex).strip(), open_edit(conn, cmd.unit_id)
    if old is not None and old["origin"] == "vault" and cmd.origin != "vault":
        return "rejected", _AUTHORS_EDIT.format(old["id"])
    if same_tex(new, raw):
        if old is not None:
            _close_edit(conn, old["id"], "withdrawn", "the text is the source text again", seq)
        return "noop", "the text is the same as in the paper"
    if old is not None and (old["new_tex"], old["base_hash"], bool(old["allow_anchors"]), old["record"]) == \
            (new, cmd.base_hash, bool(cmd.allow_anchors), record):
        return "noop", f"already queued as {old['id']}"
    stale = cmd.base_hash != raw_hash(raw)
    edit_id = next_id(conn, "e")
    if old is not None:
        _close_edit(conn, old["id"], "withdrawn", f"replaced by {edit_id}", seq)
    conn.execute("INSERT INTO edits(id, unit_id, base_hash, new_tex, origin, allow_anchors, status, reason, created_seq, record) "
                 "VALUES(?,?,?,?,?,?,?,?,?,?)", (edit_id, cmd.unit_id, cmd.base_hash, new, cmd.origin,
                                               int(cmd.allow_anchors), "conflict" if stale else "pending",
                                               STALE_EDIT if stale else None, seq, record))
    return "applied", "stale-base" if stale else None


def _withdraw_edit(conn: sqlite3.Connection, cmd: WithdrawEdit, seq: int) -> tuple[str, str | None]:
    old = open_edit(conn, cmd.unit_id)
    if old is None:
        return "rejected", "no pending edit"
    if old["origin"] == "vault" and cmd.origin != "vault":
        return "rejected", _AUTHORS_EDIT.format(old["id"])
    _close_edit(conn, old["id"], "withdrawn", None, seq)
    return "applied", None


def _decide_edit(conn: sqlite3.Connection, cmd: DecideEdit, seq: int) -> tuple[str, str | None]:
    row = conn.execute("SELECT status FROM edits WHERE id=?", (cmd.edit_id,)).fetchone()
    if row is None:
        return "rejected", "unknown edit"
    if cmd.status not in EDIT_STATES:
        return "rejected", f"invalid status {cmd.status!r}"
    if row["status"] == cmd.status:
        return "noop", None
    # An interrupted build can find its edit withdrawn by a newer one; its commit holds the text all the same.
    if row["status"] not in ("pending", "conflict") and \
            (row["status"], cmd.status) not in (("applied", "reverted"), ("withdrawn", "applied"), ("withdrawn", "reverted")):
        return "rejected", f"the edit is already {row['status']}"
    _close_edit(conn, cmd.edit_id, cmd.status, cmd.reason, seq, cmd.commit_sha)
    return "applied", None


def _ingest_literature(conn: sqlite3.Connection, cmd: IngestLiterature, seq: int) -> tuple[str, str | None]:
    """All files or none: a finding of one file can rest on an entry of another."""
    old = stored_reviews(conn)
    if unknown := sorted(f for f, body in cmd.files.items() if body is None and f not in old):
        return "rejected", f"no stored review note {', '.join(unknown)}"
    now = {f: body for f, body in {**old, **cmd.files}.items() if body is not None}
    if now == old:
        return "noop", "the review notes are the stored ones"
    if problems := review_problems(now, {f for f, body in now.items() if old.get(f) != body}, cmd.sources):
        return "rejected", "\n".join([f"{len(problems)} problems, nothing was stored", *problems])
    store_reviews(conn, now, seq)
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
    SetBullets: _set_bullets,
    AcceptBullets: _accept_bullets,
    RecordRendering: _record_rendering,
    ProposeEdit: _propose_edit,
    WithdrawEdit: _withdraw_edit,
    DecideEdit: _decide_edit,
    IngestLiterature: _ingest_literature,
}

# Event payload per command type; the default is dataclasses.asdict. Never paper text.
PAYLOADS: dict[type, Callable[[Any], dict]] = {
    SetNote: lambda c: {"owner_id": c.owner_id, "len": len(c.body), "base_hash": c.base_hash},
    SetBullets: lambda c: {"unit_id": c.unit_id, "len": len(c.body), "base_hash": c.base_hash},
    ProposeEdit: lambda c: {"unit_id": c.unit_id, "len": len(c.new_tex), "base_hash": c.base_hash,
                            "origin": c.origin, "allow_anchors": bool(c.allow_anchors),
                            **({"record": dataclasses.asdict(c.record)} if c.record is not None else {})},
    IngestLiterature: lambda c: {"files": {f: exact_digest(b) if b is not None else None for f, b in c.files.items()}},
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
