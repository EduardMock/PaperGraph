"""Snapshot store: turn parsed LaTeX into persistent, id-stable rows, and search them.

`apply_snapshot` runs inside the transaction that `commands.execute` owns and never commits.
docs[0] of a snapshot is the main file; the others are the files it includes and the
supplementary (SI) file with its includes, each marked by ParsedDoc.part.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import asdict, dataclass, replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from papergraph.anchors import make_anchor
from papergraph.db import next_id
from papergraph.gitmirror import classify_origin
from papergraph.identity import Item, match_items
from papergraph.texitems import extract_dormant, extract_refs, extract_todos
from papergraph.texlex import line_of
from papergraph.texparse import ParsedDoc, block_section, section_parent, with_parts
from papergraph.textnorm import count_words, normalize, text_hash, text_macros, to_plain

if TYPE_CHECKING:
    from papergraph.commands import SyncSnapshot

_KIND_RANK = {"section": 0, "figure": 1, "table": 1}  # blocks rank 2: a float precedes its caption
_UNIT_COLS = ("kind", "slug", "file", "parent_id", "ord", "start_off", "end_off", "line_start", "line_end",
              "title", "label", "level", "text_hash", "text_plain", "words", "extra")
_SENT_COLS = ("unit_id", "ord", "start_off", "end_off", "line", "text_hash", "text_plain",
              "anchor_exact", "anchor_prefix", "anchor_suffix")
_SI_KIND = {"Figure": "figure", "Fig.": "figure", "Table": "table"}


@dataclass(frozen=True)
class SnapshotStats:
    snapshot_id: int
    units_new: int
    units_kept: int
    units_retired: int
    sentences_new: int
    sentences_kept: int
    sentences_retired: int


@dataclass
class _Unit:
    key: str
    parent_key: str | None
    slug_base: str | None
    row: dict  # _UNIT_COLS except slug, parent_id and ord


def slugify(label: str | None, title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (label or title).lower()).strip("-")
    return slug or "untitled"


def _macros(docs) -> dict[str, str]:
    """Text shorthands of all files; the main file's preamble defines most of them, and it wins."""
    out: dict[str, str] = {}
    for d in docs:
        for k, v in text_macros(d.lex.source).items():
            out.setdefault(k, v)
    return out


def _all_units(docs) -> list[_Unit]:
    """Units of every doc, keyed `<doc>:<s|b|f><index>`. A section or block of an included file that
    has no parent in its own file hangs under the section open at the include point. `ord` runs over
    the whole paper in reading order (main part first, included files at their include point)."""
    macros = _macros(docs)
    units: list[_Unit] = []
    pos: dict[str, tuple] = {}
    words: dict[tuple[int, int], int] = {}
    key = lambda ref: None if ref is None else f"{ref[0]}:s{ref[1]}"
    for di, doc in enumerate(docs):
        lx, m = doc.lex, doc.lex.masked
        end_line = lambda sp: line_of(lx, max(sp.start, sp.end - 1))
        here: list[_Unit] = []
        for bi, b in enumerate(doc.blocks):
            tex = m[b.span.start:b.span.end]
            n = count_words(tex, macros)
            sec = block_section(docs, di, b.section)
            if sec is not None and b.kind in ("paragraph", "abstract"):
                words[sec] = words.get(sec, 0) + n
            here.append(_Unit(f"{di}:b{bi}", key(sec), None, {
                "kind": b.kind, "start_off": b.span.start, "end_off": b.span.end, "line_start": b.line_start,
                "line_end": b.line_end, "title": None, "label": None, "level": None, "text_hash": text_hash(tex),
                "text_plain": to_plain(tex, macros), "words": n, "extra": None}))
        for i, s in enumerate(doc.sections):
            here.append(_Unit(f"{di}:s{i}", key(section_parent(docs, di, i)), slugify(s.label, s.title), {
                "kind": "section", "start_off": s.span.start, "end_off": s.span.end, "line_start": s.line,
                "line_end": end_line(s.span), "title": s.title, "label": s.label, "level": s.level,
                "text_hash": text_hash(s.label or s.title), "text_plain": None, "words": 0, "extra": None}))
        for fi, f in enumerate(doc.floats):
            first = f.graphics[0] if f.graphics else None
            here.append(_Unit(f"{di}:f{fi}", key(block_section(docs, di, f.section)),
                              slugify(f.label, PurePosixPath(first).stem if first else "figure"), {
                "kind": f.kind, "start_off": f.span.start, "end_off": f.span.end, "line_start": f.line,
                "line_end": end_line(f.span), "title": None, "label": f.label, "level": None,
                "text_hash": text_hash(f.label or first or ""), "text_plain": None, "words": 0,
                "extra": json.dumps({"graphics": f.graphics, "src": f.src})}))
        here.sort(key=lambda u: (u.row["start_off"], _KIND_RANK.get(u.row["kind"], 2)))
        seen: set[str] = set()
        for u in here:
            u.row.update(file=doc.file, slug=None)
            pos[u.key] = (doc.part != "main", (*doc.order, u.row["start_off"]), _KIND_RANK.get(u.row["kind"], 2))
            if u.slug_base is not None:
                slug, k = u.slug_base, 1
                while slug in seen:
                    k += 1
                    slug = f"{u.slug_base}-{k}"
                seen.add(slug)
                u.row["slug"] = slug
        units += here
    for u in units:
        if u.row["kind"] == "section":
            di, _, i = u.key.partition(":s")
            u.row["words"] = words.get((int(di), int(i)), 0)
    units.sort(key=lambda u: pos[u.key])
    for o, u in enumerate(units):
        u.row["ord"] = o
    return units


def section_uid(docs, uid: dict[str, str], di: int, section: int | None) -> str | None:
    """Unit id of the section an item of docs[di] at local section index `section` belongs to."""
    ref = block_section(docs, di, section)
    return None if ref is None else uid[f"{ref[0]}:s{ref[1]}"]


DOCS_KEY = "docs"


def doc_parts(conn: sqlite3.Connection) -> dict[str, str]:
    """File -> paper part (main | si) of the current snapshot's files, in reading order."""
    row = conn.execute("SELECT value FROM meta WHERE key=?", (DOCS_KEY,)).fetchone()
    return {d["file"]: d["part"] for d in json.loads(row[0])} if row else {}


def _norm(row) -> str:
    return normalize(row["text_plain"] or row["title"] or row["label"] or "")


def _write(conn: sqlite3.Connection, table: str, cols: tuple[str, ...], snap: int,
           kept: list[tuple[str, dict]], new: list[tuple[str, dict]], retired: list[str]) -> None:
    sets = ", ".join(f"{c}=?" for c in cols)
    conn.executemany(f"UPDATE {table} SET {sets}, last_snapshot=? WHERE id=?",
                     [(*(r[c] for c in cols), snap, i) for i, r in kept])
    conn.executemany(
        f"INSERT INTO {table}(id, {', '.join(cols)}, first_snapshot, last_snapshot) "
        f"VALUES(?, {', '.join('?' * len(cols))}, ?, ?)",
        [(i, *(r[c] for c in cols), snap, snap) for i, r in new])
    conn.executemany(f"UPDATE {table} SET retired_snapshot=? WHERE id=?", [(snap, i) for i in retired])


def apply_snapshot(conn: sqlite3.Connection, seq: int, cmd: SyncSnapshot) -> SnapshotStats:
    c = cmd.commit
    known = conn.execute("SELECT id FROM snapshots WHERE sha=?", (c.sha,)).fetchone()
    if known is not None and cmd.reparse:   # re-parse a stored commit: keep its snapshot row
        snap = known["id"]
    else:
        snap = conn.execute(
            "INSERT INTO snapshots(sha, parent_sha, committed_at, committer, message, origin, synced_seq) "
            "VALUES(?,?,?,?,?,?,?)",
            (c.sha, c.parent, c.committed_at, c.committer, c.message, classify_origin(c), seq)).lastrowid

    # Units: match per kind, group = file.
    cmd = replace(cmd, docs=tuple(with_parts(cmd.docs)))
    units = _all_units(cmd.docs)
    old_units = conn.execute("SELECT * FROM units WHERE retired_snapshot IS NULL").fetchall()
    old_sents = conn.execute(  # read before units are rewritten, so the order is the old document order
        "SELECT s.* FROM sentences s JOIN units u ON u.id = s.unit_id "
        "WHERE s.retired_snapshot IS NULL ORDER BY u.file, u.ord, s.ord").fetchall()
    uid: dict[str, str] = {}
    for kind in {u.row["kind"] for u in units}:
        old = [Item(r["id"], r["text_hash"], _norm(r), r["file"], r["ord"]) for r in old_units if r["kind"] == kind]
        new = [Item(u.key, u.row["text_hash"], _norm(u.row), u.row["file"], u.row["ord"])
               for u in units if u.row["kind"] == kind]
        uid.update((mt.new_key, mt.old_id) for mt in match_items(old, new) if mt.old_id is not None)
    unew = len(units) - len(uid)
    for u in units:  # new ids in document order
        if u.key not in uid:
            uid[u.key] = next_id(conn, "u", 4)
    for u in units:
        u.row["parent_id"] = uid.get(u.parent_key) if u.parent_key else None
    old_uids = {r["id"] for r in old_units}
    uretired = sorted(old_uids - set(uid.values()))
    _write(conn, "units", _UNIT_COLS, snap,
           [(uid[u.key], u.row) for u in units if uid[u.key] in old_uids],
           [(uid[u.key], u.row) for u in units if uid[u.key] not in old_uids], uretired)
    conn.executemany("INSERT OR REPLACE INTO unit_history(unit_id, snapshot_id, text_hash, parent_id, ord) VALUES(?,?,?,?,?)",
                     [(uid[u.key], snap, u.row["text_hash"], u.row["parent_id"], u.row["ord"]) for u in units])
    unit_ord = {uid[u.key]: (u.row["file"], u.row["ord"]) for u in units}

    # Sentences: one call, group = id of the (new) unit they sit in.
    sents: list[tuple[str, dict]] = []
    macros = _macros(cmd.docs)
    for di, d in enumerate(cmd.docs):
        lx = d.lex
        for bi, b in enumerate(d.blocks):
            label = d.sections[b.section].label if b.section is not None else None
            for si, sp in enumerate(b.sentences):
                line = line_of(lx, sp.start)
                a = make_anchor(lx.source, sp, d.file, label, c.sha, line, context=64)
                tex = lx.masked[sp.start:sp.end]
                sents.append((f"{di}:b{bi}:{si}", {
                    "unit_id": uid[f"{di}:b{bi}"], "ord": si, "start_off": sp.start, "end_off": sp.end,
                    "line": line, "text_hash": text_hash(tex), "text_plain": to_plain(tex, macros),
                    "anchor_exact": a.exact, "anchor_prefix": a.prefix, "anchor_suffix": a.suffix}))
    old = [Item(r["id"], r["text_hash"], normalize(r["text_plain"]), r["unit_id"], i) for i, r in enumerate(old_sents)]
    new_order = sorted(sents, key=lambda kr: (*unit_ord[kr[1]["unit_id"]], kr[1]["ord"]))
    new = [Item(k, r["text_hash"], normalize(r["text_plain"]), r["unit_id"], i) for i, (k, r) in enumerate(new_order)]
    sid: dict[str, str] = {}
    snew = 0
    for mt in match_items(old, new):
        if mt.old_id is None:
            sid[mt.new_key], snew = next_id(conn, "s", 5), snew + 1
        else:
            sid[mt.new_key] = mt.old_id
    old_sids = {r["id"] for r in old_sents}
    sretired = sorted(old_sids - set(sid.values()))
    _write(conn, "sentences", _SENT_COLS, snap,
           [(sid[k], r) for k, r in sents if sid[k] in old_sids],
           [(sid[k], r) for k, r in sents if sid[k] not in old_sids], sretired)

    _replace_items(conn, cmd, uid, sid, {sid[k]: r["text_plain"] for k, r in sents})
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (DOCS_KEY, json.dumps([{"file": d.file, "part": d.part} for d in cmd.docs])))

    stats = SnapshotStats(snap, unew, len(units) - unew, len(uretired), snew, len(sents) - snew, len(sretired))
    conn.execute("INSERT INTO meta(key, value) VALUES('last_stats', ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(asdict(stats)),))
    return stats


def _replace_items(conn: sqlite3.Connection, cmd: SyncSnapshot, uid: dict[str, str], sid: dict[str, str],
                   sent_text: dict[str, str]) -> None:
    """Replace refs, todos, dormant blocks and the FTS index wholesale."""
    for t in ("refs", "todos", "dormant", "fts"):
        conn.execute(f"DELETE FROM {t}")
    labels = {lab for d in cmd.docs for lab in d.labels}
    si_floats = {k: sum(1 for d in cmd.docs if d.part == "si" for f in d.floats if f.kind == k)
                 for k in ("figure", "table")}
    sent_keys: dict[str, list[str]] = {}
    refs, todos, dormant = [], [], []
    for di, d in enumerate(cmd.docs):
        sec = lambda i, di=di: section_uid(cmd.docs, uid, di, i)
        for r in extract_refs(d):
            owner = _ref_owner(cmd.docs, di, r.offset, r.block, uid, sid)
            if r.kind == "ref":
                ok = r.target in labels
            elif r.kind == "cite":
                ok = r.target in cmd.bib_keys
            else:
                name, num = r.target.split(" S")
                ok = si_floats[_SI_KIND[name]] >= int(num)
            refs.append((owner, r.kind, r.target, int(ok)))
            if r.kind != "si" and owner in sent_text:
                sent_keys.setdefault(owner, []).append(r.target)
        todos += [(d.file, t.line, t.state, t.macro, t.text, sec(t.section), t.pg_id) for t in extract_todos(d)]
        dormant += [(d.file, x.line_start, x.line_end, sec(x.section), to_plain(x.text), text_hash(x.text),
                     json.dumps(x.headings), json.dumps(x.labels)) for x in extract_dormant(d)]
        conn.executemany("INSERT INTO fts(owner_id, kind, text) VALUES(?, 'section', ?)",
                         [(uid[f"{di}:s{i}"], to_plain(s.title)) for i, s in enumerate(d.sections)])
    conn.executemany("INSERT INTO refs(sentence_id, kind, target, resolved) VALUES(?,?,?,?)", refs)
    conn.executemany("INSERT INTO todos(file, line, state, macro, text, section_id, pg_id) VALUES(?,?,?,?,?,?,?)",
                     todos)
    for row in dormant:
        did = conn.execute("INSERT INTO dormant(file, line_start, line_end, section_id, text_plain, text_hash, "
                           "headings, labels) VALUES(?,?,?,?,?,?,?,?)", row).lastrowid
        conn.execute("INSERT INTO fts(owner_id, kind, text) VALUES(?, 'dormant', ?)", (str(did), row[4]))
    conn.executemany("INSERT INTO fts(owner_id, kind, text) VALUES(?, 'sentence', ?)",
                     [(s, " ".join([t, *sent_keys.get(s, [])])) for s, t in sent_text.items()])


def _ref_owner(docs, di: int, offset: int, block: int | None,
               uid: dict[str, str], sid: dict[str, str]) -> str:
    """The sentence holding offset, else the innermost unit (block, float, section), else ''."""
    d = docs[di]
    if block is not None:
        for si, sp in enumerate(d.blocks[block].sentences):
            if sp.start <= offset < sp.end:
                return sid[f"{di}:b{block}:{si}"]
        return uid[f"{di}:b{block}"]
    for fi, f in enumerate(d.floats):
        if f.span.start <= offset < f.span.end:
            return uid[f"{di}:f{fi}"]
    found = None
    for i, s in enumerate(d.sections):
        if s.span.start <= offset < s.span.end:
            found = i
    return section_uid(docs, uid, di, found) or ""


def refresh_text(conn: sqlite3.Connection, docs: tuple[ParsedDoc, ...] | list[ParsedDoc]) -> None:
    """Recompute the derived plain text and word counts of the live rows from `docs`, which must be
    the parse of the current snapshot. Ids, hashes and offsets are untouched. Does not commit."""
    docs = with_parts(docs)
    macros = _macros(docs)
    for u in _all_units(docs):
        f = u.row
        conn.execute("UPDATE units SET text_plain=?, words=? WHERE file=? AND kind=? AND start_off=? "
                     "AND retired_snapshot IS NULL", (f["text_plain"], f["words"], f["file"], f["kind"], f["start_off"]))
    for d in docs:
        m = d.lex.masked
        for b in d.blocks:
            for sp in b.sentences:
                conn.execute("UPDATE sentences SET text_plain=? WHERE start_off=? AND end_off=? AND retired_snapshot IS NULL "
                             "AND unit_id IN (SELECT id FROM units WHERE file=? AND retired_snapshot IS NULL)",
                             (to_plain(m[sp.start:sp.end], macros), sp.start, sp.end, d.file))


def last_stats(conn: sqlite3.Connection) -> SnapshotStats | None:
    row = conn.execute("SELECT value FROM meta WHERE key='last_stats'").fetchone()
    return SnapshotStats(**json.loads(row[0])) if row else None


def current_snapshot(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM snapshots ORDER BY id DESC LIMIT 1").fetchone()


def current_units(conn: sqlite3.Connection, kind: str | None = None) -> list[sqlite3.Row]:
    if kind is None:
        return conn.execute("SELECT * FROM units WHERE retired_snapshot IS NULL ORDER BY file, ord").fetchall()
    return conn.execute("SELECT * FROM units WHERE retired_snapshot IS NULL AND kind=? ORDER BY file, ord",
                        (kind,)).fetchall()


def current_sentences(conn: sqlite3.Connection, unit_id: str | None = None) -> list[sqlite3.Row]:
    q = ("SELECT s.* FROM sentences s JOIN units u ON u.id = s.unit_id WHERE s.retired_snapshot IS NULL"
         + (" AND s.unit_id=?" if unit_id is not None else "") + " ORDER BY u.file, u.ord, s.ord")
    return conn.execute(q, () if unit_id is None else (unit_id,)).fetchall()


def search(conn: sqlite3.Connection, query: str, limit: int = 20) -> list[sqlite3.Row]:
    tokens = query.split()
    if not tokens:
        return []
    match = " ".join('"' + t.replace('"', '""') + '"' for t in tokens)
    return conn.execute(
        "SELECT owner_id, kind, snippet(fts, 2, '', '', '…', 16) AS snippet FROM fts "
        "WHERE fts MATCH ? ORDER BY rank LIMIT ?", (match, limit)).fetchall()
