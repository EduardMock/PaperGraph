"""Snapshot store: turn parsed LaTeX into persistent, id-stable rows, and search them.

`apply_snapshot` runs inside the transaction that `commands.execute` owns and never commits.
docs[0] of a snapshot is the main file; the others are the files it includes and the
supplementary (SI) file with its includes, each marked by ParsedDoc.part.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import asdict, dataclass, replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from papergraph.anchors import make_anchor
from papergraph.db import exact_digest, next_id
from papergraph.gitmirror import classify_origin
from papergraph.identity import Item, match_items
from papergraph.texitems import extract_dormant, extract_refs, extract_todos
from papergraph.texlex import lex, line_of
from papergraph.texparse import ParsedDoc, block_section, section_parent, with_parts
from papergraph.textnorm import count_words, normalize, text_hash, text_macros, to_plain

if TYPE_CHECKING:
    from papergraph.commands import SyncSnapshot

# blocks rank 2: a float precedes its caption, an equation follows the paragraph it opens
_KIND_RANK = {"section": 0, "figure": 1, "table": 1, "equation": 3}
_UNIT_COLS = ("kind", "slug", "file", "parent_id", "ord", "start_off", "end_off", "line_start", "line_end",
              "title", "label", "level", "text_hash", "text_plain", "words", "extra")
_SENT_COLS = ("unit_id", "ord", "start_off", "end_off", "line", "text_hash", "text_plain",
              "anchor_exact", "anchor_prefix", "anchor_suffix")
EDITABLE_KINDS = ("paragraph", "abstract")   # the atomic units; only these can be rewritten
_LIST_CMD = re.compile(r"\\(?:begin|end)\s*\{(?:itemize|enumerate|description)\}(?:\s*\[[^\]]*\])?")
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


def file_prefix(file: str) -> str:
    """Note-name prefix of a file other than main: its path without suffix, folders joined by '-'
    (SI.tex -> SI, sections/intro.tex -> sections-intro), so nested files never collide."""
    return "-".join(PurePosixPath(file).with_suffix("").parts)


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
    """Units of every doc, keyed `<doc>:<s|b|f|e><index>`. A section or block of an included file that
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
        for ei, e in enumerate(doc.equations):   # known by its label, as a float; the raw text stays out of unit_raw
            here.append(_Unit(f"{di}:e{ei}", key(block_section(docs, di, e.section)), slugify(e.labels[0], ""), {
                "kind": "equation", "start_off": e.span.start, "end_off": e.span.end, "line_start": e.line,
                "line_end": end_line(e.span), "title": None, "label": e.labels[0], "level": None,
                "text_hash": text_hash(e.labels[0]), "text_plain": None, "words": 0,
                "extra": json.dumps({"labels": e.labels, "raw": lx.source[e.span.start:e.span.end]})}))
        here.sort(key=lambda u: (u.row["start_off"], _KIND_RANK.get(u.row["kind"], 2)))
        seen: set[tuple[bool, str]] = set()   # equation notes have their own folder: their slugs move no other
        for u in here:
            u.row.update(file=doc.file, slug=None)
            pos[u.key] = (doc.part != "main", (*doc.order, u.row["start_off"]), _KIND_RANK.get(u.row["kind"], 2))
            if u.slug_base is not None:
                slug, k, eq = u.slug_base, 1, u.row["kind"] == "equation"
                while (eq, slug) in seen:
                    k += 1
                    slug = f"{u.slug_base}-{k}"
                seen.add((eq, slug))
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


def unit_labels(row) -> list[str]:
    """Every label that points to a unit; only an equation can have more than one."""
    if row["kind"] == "equation":
        return json.loads(row["extra"])["labels"]
    return [row["label"]] if row["label"] else []


def _ranks(rows: list[tuple[str, str]]) -> dict[str, int]:
    """Place of each (id, kind), given in reading order, among the units that are no equations. Identity
    compares these, so equations that become units do not shift the others."""
    out, n = {}, 0
    for i, kind in rows:
        out[i] = n
        n += kind != "equation"
    return out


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
    history: dict[str, set[str]] = {}
    for r in conn.execute("SELECT DISTINCT h.unit_id, h.text_hash FROM unit_history h JOIN units u ON u.id = h.unit_id "
                          "WHERE u.retired_snapshot IS NULL"):
        history.setdefault(r[1], set()).add(r[0])
    fixed, parts, given_up = _preparations(conn, cmd.docs, units, old_units)   # stops before any text is matched
    taken = set(fixed.values())
    hints: dict[str, dict[str, list[str]]] = {}
    for r in conn.execute("SELECT kind, text_hash, unit_id FROM identity_hints ORDER BY rowid"):
        hints.setdefault(r[0], {}).setdefault(r[1], []).append(r[2])
    old_rank = _ranks([(r["id"], r["kind"]) for r in sorted(old_units, key=lambda r: r["ord"])])
    new_rank = _ranks([(u.key, u.row["kind"]) for u in units])
    uid: dict[str, str] = {}
    for kind in {u.row["kind"] for u in units}:
        old = [Item(r["id"], r["text_hash"], _norm(r), r["file"], old_rank[r["id"]]) for r in old_units
               if r["kind"] == kind and r["id"] not in taken]
        new = [Item(u.key, u.row["text_hash"], _norm(u.row), u.row["file"], new_rank[u.key])
               for u in units if u.row["kind"] == kind and u.key not in fixed]
        uid.update((mt.new_key, mt.old_id) for mt in match_items(old, new, hints=hints.get(kind), history=history)
                   if mt.old_id is not None)
    uid.update({k: i for k, i in fixed.items() if i is not None})
    conn.executemany("DELETE FROM identity_hints WHERE kind=? AND text_hash=?",   # used, the others stay for their snapshot
                     sorted({(u.row["kind"], u.row["text_hash"]) for u in units}))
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
    old_raw = dict(conn.execute("SELECT unit_id, raw FROM unit_raw"))
    conn.execute("DELETE FROM unit_raw")
    conn.executemany("INSERT INTO unit_raw(unit_id, raw) VALUES(?,?)",
                     [(uid[f"{di}:b{bi}"], d.lex.source[b.span.start:b.span.end]) for di, d in enumerate(cmd.docs)
                      for bi, b in enumerate(d.blocks) if b.kind in EDITABLE_KINDS])
    _record_splits(conn, seq, old_units, old_raw, uid, units, parts, given_up, _unclear(old_units, units, uid, fixed))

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
    """The sentence holding offset, else the innermost unit (block, float, equation, section), else ''."""
    d = docs[di]
    if block is not None:
        for si, sp in enumerate(d.blocks[block].sentences):
            if sp.start <= offset < sp.end:
                return sid[f"{di}:b{block}:{si}"]
        return uid[f"{di}:b{block}"]
    for fi, f in enumerate(d.floats):
        if f.span.start <= offset < f.span.end:
            return uid[f"{di}:f{fi}"]
    for ei, e in enumerate(d.equations):
        if e.span.start <= offset < e.span.end:
            return uid[f"{di}:e{ei}"]
    found = None
    for i, s in enumerate(d.sections):
        if s.span.start <= offset < s.span.end:
            found = i
    return section_uid(docs, uid, di, found) or ""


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


def unit_raw(conn: sqlite3.Connection, unit_id: str) -> str | None:
    """Raw source text of a live paragraph or abstract at the current snapshot."""
    row = conn.execute("SELECT raw FROM unit_raw WHERE unit_id=?", (unit_id,)).fetchone()
    return row[0] if row else None


def open_edit(conn: sqlite3.Connection, unit_id: str) -> sqlite3.Row | None:
    """The pending or conflict edit of a unit; there is at most one."""
    return conn.execute("SELECT * FROM edits WHERE unit_id=? AND status IN ('pending', 'conflict')",
                        (unit_id,)).fetchone()


def bullet_versions(conn: sqlite3.Connection, unit_id: str) -> list[dict]:
    """Every accepted version of the bullets of a unit, oldest first: {version, body, digest, sha, seq,
    accepted_at, accepted_by}. A version never changes; the newest is the accepted science."""
    return [dict(r) for r in conn.execute(
        "SELECT v.version, v.body, v.digest, v.sha, v.seq, e.ts AS accepted_at, e.actor AS accepted_by "
        "FROM bullet_versions v LEFT JOIN events e ON e.seq = v.seq WHERE v.unit_id=? ORDER BY v.version", (unit_id,))]


def applied_renderings(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    """Unit id -> the record its prose comes from: the newest one whose edit is applied and whose review passed."""
    return {r["unit_id"]: r for r in conn.execute(
        "SELECT r.*, e.new_tex, v.digest AS bullet_digest, v.body AS bullet_body FROM renderings r "
        "JOIN edits e ON e.id = r.edit_id AND e.status = 'applied' "
        "JOIN bullet_versions v ON v.unit_id = r.unit_id AND v.version = r.bullet_version "
        "WHERE r.review = 'passed' AND trim(r.reviewer) != '' ORDER BY r.seq")}


def accepted_versions(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    """Unit id -> its newest accepted version, with the digest of the one before it."""
    return {r["unit_id"]: r for r in conn.execute(
        "SELECT *, (SELECT digest FROM bullet_versions WHERE unit_id = v.unit_id AND version = v.version - 1) AS digest_before "
        "FROM bullet_versions v WHERE version = (SELECT max(version) FROM bullet_versions WHERE unit_id = v.unit_id)")}


def released(last: sqlite3.Row, record: sqlite3.Row | None, digest: str) -> bool:
    """Whether the author gave the text with this digest free after the rendering of `record`: by accepting the same
    bullets once more, for exactly this text."""
    return last["source"] == digest and (record is None or last["seq"] > record["seq"] and last["digest"] == last["digest_before"])


def acceptances(conn: sqlite3.Connection) -> dict[str, str]:
    """Unit id -> whether the author accepted exactly its present bullets: yes, no, stale (the bullets changed)
    or split (they were accepted for a longer text, of which the unit now holds a part, or it cannot be said to
    which of several equal paragraphs they belong). Others: no."""
    last, bullets = accepted_versions(conn), dict(conn.execute("SELECT unit_id, body FROM bullets"))
    splits = dict(conn.execute("SELECT unit_id, seq FROM splits"))
    out = {}
    for uid in {**bullets, **last, **splits}:
        v, body = last.get(uid), bullets.get(uid)
        if uid in splits and (v is None or v["seq"] < splits[uid]):
            out[uid] = "split"
        elif not body or v is None:
            out[uid] = "no"
        else:
            out[uid] = "yes" if exact_digest(body) == v["digest"] else "stale"
    return out


class ReassignmentNeeded(Exception):
    """A file that `papergraph prepare` split arrived with another text than the one it announced."""


def _preparations(conn: sqlite3.Connection, docs, units: list[_Unit], old_units: list[sqlite3.Row]
                  ) -> tuple[dict[str, str | None], list[tuple[str, list[str]]], set[str]]:
    """What `papergraph prepare` announced for the files of this snapshot: ({paragraph key: its old id, None for a
    new unit}, [(old id, keys of its parts)] of the split ones, files whose assignment the author gave up). A row
    waits while its file is as before. Its ids come from the places in the prepared file, never from equal text."""
    sources = {d.file: d.lex.source for d in docs}
    fixed, split, given_up = {}, [], set()
    for r in conn.execute("SELECT * FROM prepared_files ORDER BY file").fetchall():
        file, now = r["file"], hashlib.sha256(sources.get(r["file"], "").encode("utf-8")).hexdigest()
        if file in sources and now == r["before"]:
            continue
        announced = json.loads(r["units"])
        if r["given_up"]:
            given_up.add(file)
            split += [(k["unit"], []) for k in announced if len(k["parts"]) > 1]
        else:
            at = {(u.row["start_off"], u.row["end_off"]): u.key for u in units if u.row["file"] == file and u.row["kind"] == "paragraph"}
            if file not in sources or now != r["after"] or {tuple(p) for k in announced for p in k["parts"]} != set(at) or \
                    not {k["unit"] for k in announced} <= {o["id"] for o in old_units if o["file"] == file and o["kind"] == "paragraph"}:
                raise ReassignmentNeeded(
                    f"reassignment needed: {file} is neither the text before nor after `papergraph prepare`, so its paragraphs "
                    "cannot get their ids. Commit the prepared text alone, sync, and then change it. Or run `papergraph prepare "
                    "<paper> --reassign`: ids then follow the text, and the bullets of the split paragraphs are accepted again")
            for k in announced:
                keys = [at[tuple(p)] for p in k["parts"]]
                fixed.update(dict.fromkeys(keys), **{keys[0]: k["unit"]})
                split += [(k["unit"], keys)] if len(keys) > 1 else []
        conn.execute("DELETE FROM prepared_files WHERE file=?", (file,))
    return fixed, split, given_up


def _unclear(old_units: list[sqlite3.Row], units: list[_Unit], uid: dict[str, str], fixed: dict[str, str | None]) -> set[str]:
    """Old ids that went to one of several equal texts, when it cannot be said to which: one of these texts came,
    went or moved. Then an acceptance does not follow."""
    old_order = [r["id"] for r in sorted(old_units, key=lambda r: r["ord"])]
    new_order = [uid[u.key] for u in units]
    sides = lambda order: {i: (a, b) for a, i, b in zip([None, *order], order, [*order[1:], None])}
    was, now, sure = sides(old_order), sides(new_order), {i for i in fixed.values() if i is not None}
    olds: dict[str, list] = {}
    news: dict[str, list] = {}
    for r in old_units:
        if r["kind"] in EDITABLE_KINDS and r["id"] not in sure:
            olds.setdefault(r["text_hash"], []).append((r["file"], r["id"]))
    for u in units:
        if u.row["kind"] in EDITABLE_KINDS and u.key not in fixed:
            news.setdefault(u.row["text_hash"], []).append((u.row["file"], uid[u.key]))
    out = set()
    for h, here in news.items():
        there = olds.get(h, [])
        if max(len(here), len(there)) < 2 or not there:
            continue
        stays = lambda i: i in was and any(x == y is not None for x, y in zip(was[i], now[i]))
        if sorted(f for f, _ in here) != sorted(f for f, _ in there) or not all(stays(i) for _, i in here):
            out |= {i for _, i in here}
    return out


def _record_splits(conn: sqlite3.Connection, seq: int, old_units: list[sqlite3.Row], old_raw: dict[str, str], uid: dict[str, str],
                   units: list[_Unit], parts: list[tuple[str, list[str]]], given_up: set[str], unclear: set[str]) -> None:
    """Note which units an acceptance does not cover any more: every part of a text whose bullets were accepted as
    a whole, and a unit in `unclear`. Their bullets have to be assigned and accepted again. A unit that has its
    whole text back is no longer split, and has its acceptance back unless it was accepted as a part since."""
    accepted = accepted_versions(conn)
    note = lambda ids, origin, was: conn.executemany(
        "INSERT OR REPLACE INTO splits(unit_id, origin_id, origin_hash, seq) VALUES(?,?,?,?)", [(i, origin, was, seq) for i in ids])
    for r in conn.execute("SELECT DISTINCT s.origin_id, s.origin_hash, s.seq FROM splits s JOIN units u ON u.id = s.origin_id "
                          "AND u.text_hash = s.origin_hash AND u.retired_snapshot IS NULL").fetchall():
        conn.execute("DELETE FROM splits WHERE origin_id=? AND origin_hash=?", (r["origin_id"], r["origin_hash"]))
        if r["origin_id"] in accepted and accepted[r["origin_id"]]["seq"] > r["seq"]:
            note([r["origin_id"]], r["origin_id"], "")
    hashes = {r["id"]: r["text_hash"] for r in old_units}
    for origin, keys in parts:
        if origin in accepted and keys:
            note([uid[k] for k in keys], origin, hashes[origin])
    for file in given_up:   # each new paragraph goes with the split one before it
        origins = {origin for origin, _ in parts if origin in accepted and origin in hashes}
        last = next((r["id"] for r in old_units if r["id"] in origins and r["file"] == file), None)
        for u in units:
            if last is not None and u.row["file"] == file and u.row["kind"] == "paragraph":
                last = uid[u.key] if uid[u.key] in origins else last
                if uid[u.key] in origins or uid[u.key] not in hashes:
                    note([uid[u.key]], last, "")
    for i in unclear & set(accepted):
        note([i], i, "")
    words = lambda raw: f" {' '.join(_LIST_CMD.sub(' ', lex(raw).masked).split())} "
    live = {r["id"]: words(r["raw"]) for r in conn.execute(
        "SELECT u.id, w.raw FROM units u JOIN unit_raw w ON w.unit_id = u.id WHERE u.retired_snapshot IS NULL")}
    known = {r["id"]: r["text_hash"] for r in old_units}
    new = {uid: text for uid, text in live.items() if uid not in known and text.strip()}
    for origin in accepted_versions(conn) if new else ():
        if origin not in known or origin not in old_raw:
            continue
        before, now = words(old_raw[origin]), live.get(origin, "")
        parts = [uid for uid, text in new.items() if text in before and text not in now]
        conn.executemany("INSERT OR REPLACE INTO splits(unit_id, origin_id, origin_hash, seq) VALUES(?,?,?,?)",
                         [(uid, origin, known[origin], seq) for uid in ([origin, *parts] if parts else [])])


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
