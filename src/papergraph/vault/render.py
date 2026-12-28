"""Vault render: a pure projection of the SQLite state to Obsidian notes.

No clock, and no file but the profile of the style (`style_corpus`): the same database renders the same files. Lists are ordered by
stored order columns (main part first, then units.ord, which is reading order, then id). Dates come from
the snapshots and the event log.

Generated notes sit below `wiki/`, where the claude-obsidian tools look for pages; `notes/` is the author's.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable
from functools import cached_property
from pathlib import PurePosixPath

from papergraph.changes import change_lines, snapshot_changes
from papergraph.commands import bullets_base, raw_hash
from papergraph.config import PaperConfig
from papergraph.dependencies import Evidence, rendering_states
from papergraph.literature import level_text, origin_text, reviews
from papergraph.store import EDITABLE_KINDS, acceptances, current_snapshot, doc_parts, file_prefix, unit_labels
from papergraph.texlex import CITE_NAME
from papergraph.textnorm import lf, to_plain
from papergraph.vault.spoken import math_words, spoken

WIKI = "wiki/"                      # everything PaperGraph generates
INDEX, HOT = f"{WIKI}index.md", f"{WIKI}hot.md"
SHEETS = f"{WIKI}sheets/"            # one sheet per section, of the author: read, never written, moved or deleted
LITERATURE = f"{WIKI}literature/"     # one note per reviewed paper; not in FOLDERS, no older vault has it at the top
FINDINGS_NOTE, FINDINGS_ID = f"{LITERATURE}findings.md", "literature"   # the findings across papers, and the owner of the text below
FOLDERS = ("sections", "paragraphs", "figures", "equations", "reports")   # below WIKI; older vaults have them at the top
HOT_ITEMS = 8                       # units named per line of the hot note, which stays under 500 words
NOTES_HEADING = "## Notes"
NOTES_HINT = "Your notes go below the marker line."   # keeps the section from being empty; the region parser skips it
UNTITLED = "(untitled)"  # how a section with an empty title is shown everywhere
NOTES_MARKER = "<!-- papergraph: everything below this line is kept on regeneration -->"

_FLOAT_KINDS = ("figure", "table")
_LABELLED = _FLOAT_KINDS + ("equation",)               # units shown by their label, with who refers to them
_FLOAT_NAME = {"figure": "Figure", "table": "Table", "equation": "Equation"}
_BLOCK_KINDS = EDITABLE_KINDS                          # the atomic units: one note each
NOTE_KINDS = ("section",) + _BLOCK_KINDS + _LABELLED  # every unit that is a node of the graph
_ENV = re.compile(r"\\(?:begin|end)\s*\{[^{}]*\}")
_REF_CMD = re.compile(r"\\(?:" + CITE_NAME + r"|ref|cref|Cref|eqref|autoref|pageref|label)\*?\s*\{[^{}]*\}")
_OVERLEAF_ID = re.compile(r"[0-9a-f]{24}")
_CITE_KEY = re.compile(r"([a-z]+)(?:.*?[^0-9])??((?:18|19|20)\d\d)(?!\d)")
_YAML_SPECIAL = re.compile(r"[:#\[\]{},&*!|>'\"%@`]")
_YAML_PLAIN_WORDS = {"", "true", "false", "yes", "no", "on", "off", "null", "~"}
_NUMBERISH = re.compile(r"^(?:[-+.\d][\d._eE+-]*|[-+]?0[xXoObB][0-9a-fA-F_]+|[-+]?\.(?:inf|nan))$", re.I)
_REPORTS = (("check", "Check"), ("todos", "Todos"), ("dormant", "Dormant"), ("words", "Words"), ("marks", "Marks"),
            ("roundtrip", "Round trip"), ("renderings", "Renderings"), ("phrases", "Phrases"), ("changes", "Changes"))
REPORT_NOTES = tuple(f"{WIKI}reports/{k}.md" for k, _ in _REPORTS)
REPORTED_SNAPSHOTS = 20
LAST_BUILD_KEY = "last_build"       # meta: gate report and refused edits of the last build
DAMAGED_KEY = "damaged_regions"     # meta: note path -> regions that cannot be read
INDEX_KEY = "index_problem"         # meta: the last failed refresh of the search index, absent after a success
JOBS_KEY = "jobs"                   # meta: unit id -> the `% job:` lines of its paragraph, of the current snapshot

# Editable regions of a unit note, and the read-only source block. Only these may hold raw LaTeX.
_FENCE = "````"
_MARK = "<!-- papergraph:"
_REGION = {
    "text": re.compile(r"<!-- papergraph:text:begin base=([0-9a-f]+) -->\n" + _FENCE + r"latex\n(.*?)\n?" + _FENCE
                       + r"\n<!-- papergraph:text:end -->", re.S),
    "bullets": re.compile(r"<!-- papergraph:bullets:begin base=(\w+) accepted=\w+ -->\n(.*?)"
                          r"<!-- papergraph:bullets:end -->", re.S)}
_ANY_REGION = re.compile(r"<!-- papergraph:(text|bullets|source):begin[^\n]*-->.*?<!-- papergraph:\1:end -->", re.S)
_REGION_TRACE = {"text": re.compile(r"papergraph:\s*text|^" + _FENCE + "latex$|^## Text$", re.M),
                 "bullets": re.compile(r"papergraph:\s*bullets|^## Draft bullets$", re.M)}
_SHOWN_EDIT = re.compile(r"^(?:pending edit|conflict) (e\d+)", re.M)
_LINK_LINE = re.compile(r"^[ \t]*(?:[-*][ \t]+)?link::[ \t]*(.*)$", re.M)
_LINK_TARGET = re.compile(r"\[\[([^\[\]]+)\]\][ \t]*(.*)$")
ALLOW_LINE = re.compile(r"^[ \t]*(?:[-*][ \t]+)?allow::[ \t]*anchors[ \t]*$\n?", re.M)


# ---------------------------------------------------------------- text helpers

def _safe(text: str | None) -> str:
    """Remove raw LaTeX environment and reference commands and task-list syntax."""
    text = _REF_CMD.sub("", _ENV.sub("", text or ""))
    return " ".join(text.replace("[ ]", "[]").split())


def _plain(tex: str | None) -> str:
    return _safe(to_plain(tex or ""))


def section_name(title: str | None) -> str:
    """Display title of a section: its plain title, or UNTITLED."""
    return _plain(title) or UNTITLED


def _first_words(text: str | None, n: int = 8) -> str:
    words = _safe(text).split()
    return " ".join(words[:n]) + ("…" if len(words) > n else "")


def _cell(text: object) -> str:
    return "" if text is None else str(text).replace("|", "\\|").replace("\n", " ")


def _table(header: Iterable[str], rows: list[list[object]]) -> list[str]:
    header = list(header)
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows]
    return out


class _Quoted(str):
    """A frontmatter string that is always quoted."""


class _Date(str):
    """A frontmatter date, YYYY-MM-DD: never quoted."""


def _quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _yaml(value: object) -> str:
    if isinstance(value, _Quoted):
        return _quote(value)
    if isinstance(value, _Date):
        return str(value)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_yaml(v) for v in value) + "]"
    s = str(value)
    if (_YAML_SPECIAL.search(s) or s.lower() in _YAML_PLAIN_WORDS or _NUMBERISH.match(s)
            or s != s.strip() or "\n" in s or s.startswith(("-", "?"))):
        return _quote(s)
    return s


def _frontmatter(items: list[tuple[str, object]]) -> list[str]:
    lines = ["---"]
    for k, v in items:
        y = _yaml(v)
        lines.append(f"{k}: {y}" if y else f"{k}:")
    return lines + ["---"]


def _doc(lines: list[str]) -> str:
    return "\n".join(lines).rstrip("\n") + "\n"


def _with_notes(lines: list[str], body: str | None) -> str:
    out = "\n".join(lines).rstrip("\n") + f"\n\n{NOTES_HEADING}\n{NOTES_HINT}\n{NOTES_MARKER}\n"
    return out + (body + "\n" if body else "")


def order_key(parts: dict[str, str], main: str):
    """Sort key of unit rows: main part first, then reading order."""
    return lambda r: ((parts.get(r["file"]) or ("main" if r["file"] == main else "si")) != "main", r["ord"], r["id"])


def note_path(unit: sqlite3.Row, main: str) -> str | None:
    """Vault path of a section, float or equation note; units outside the main file are prefixed with file_prefix."""
    if unit["kind"] == "section":
        folder = "sections"
    elif unit["kind"] in _FLOAT_KINDS:
        folder = "figures"
    elif unit["kind"] == "equation":
        folder = "equations"
    elif unit["kind"] in _BLOCK_KINDS:
        return f"{WIKI}paragraphs/{unit['id']}.md"   # ids are unique across files and never reused
    else:
        return None
    if not unit["slug"]:
        return None
    prefix = "" if unit["file"] == main else file_prefix(unit["file"]) + "-"
    return f"{WIKI}{folder}/{prefix}{unit['slug']}.md"


def current_path(path: str) -> str:
    """Path of a note in the present layout: older vaults had the note folders and the index `0_<paper>.md` at the
    top of the vault."""
    top, _, rest = path.partition("/")
    if not rest and top.startswith("0_") and top.endswith(".md"):
        return INDEX
    return WIKI + path if rest and top in FOLDERS else path


def _kept_units(conn: sqlite3.Connection) -> set[str]:
    """Units that hold text of the user (a note, bullets, an open edit): their note outlives them."""
    out = {r[0] for r in conn.execute("SELECT owner_id, body FROM notes") if r[1].strip()}
    try:
        out |= {r[0] for r in conn.execute("SELECT unit_id FROM bullets WHERE body != '' UNION "
                                           "SELECT unit_id FROM edits WHERE status IN ('pending', 'conflict')")}
    except sqlite3.OperationalError:   # a database from before these tables
        pass
    return out


def _note_owners(units: list[sqlite3.Row], kept: set[str], main: str) -> dict[str, sqlite3.Row]:
    """Path -> unit for every note to render: live units (in the given order) win a path, then
    retired units in `kept`, most recently retired first. A retired unit whose path is
    taken renders at `<path>-removed-<unit id>.md`, so its note never disappears."""
    live = [r for r in units if r["retired_snapshot"] is None]
    retired = [r for r in units if r["retired_snapshot"] is not None and r["id"] in kept]
    retired.sort(key=lambda r: (-r["retired_snapshot"], r["id"]))
    out: dict[str, sqlite3.Row] = {}
    for r in live:
        path = note_path(r, main)
        if path is not None:
            out.setdefault(path, r)
    for r in retired:
        path = note_path(r, main)
        if path is not None:
            out[path if path not in out else f"{path.removesuffix('.md')}-removed-{r['id']}.md"] = r
    return out


def _literature_paths(conn: sqlite3.Connection) -> dict[str, dict | None]:
    """Path -> reference for the notes of the reviewed papers; None stands for the note of the findings."""
    try:
        refs, findings = reviews(conn)
        kept = conn.execute("SELECT 1 FROM notes WHERE owner_id=? AND trim(body) != ''", (FINDINGS_ID,)).fetchone()
    except sqlite3.OperationalError:   # a database from before these tables
        return {}
    out: dict[str, dict | None] = {FINDINGS_NOTE: None} if refs or findings or kept else {}
    taken = {FINDINGS_NOTE}
    for r in refs:
        name = re.sub(r"[^\w.+-]+", "-", r["key"] or f"doi-{r['doi']}").strip(".-") or r["id"]
        path = f"{LITERATURE}{name}.md"
        path = path if path.lower() not in taken else f"{LITERATURE}{name}-{r['id']}.md"
        taken.add(path.lower())
        out[path] = r
    return out


def _link(path: str, alias: str) -> str:
    return f"[[{path.removesuffix('.md')}|{alias}]]"


# ---------------------------------------------------------------- database view

class _View:
    """Everything the render needs, read once."""

    def __init__(self, conn: sqlite3.Connection, paper: PaperConfig):
        self.paper = paper
        self.notes = {r["owner_id"]: r["body"] for r in conn.execute("SELECT owner_id, body FROM notes")}
        self.settings = {r["section_id"]: r for r in conn.execute("SELECT * FROM section_settings")}
        self.parts = doc_parts(conn)
        self.order = order_key(self.parts, paper.main)
        rows = conn.execute("SELECT * FROM units").fetchall()
        rows.sort(key=self.order)
        self.by_id = {r["id"]: r for r in rows}
        self.live = [r for r in rows if r["retired_snapshot"] is None]
        self.children: dict[str, list[sqlite3.Row]] = {}
        for r in self.live:
            if r["parent_id"] is not None:
                self.children.setdefault(r["parent_id"], []).append(r)
        self.by_label: dict[str, list[sqlite3.Row]] = {}
        for r in self.live:
            for label in unit_labels(r):
                self.by_label.setdefault(label, []).append(r)
        self.sentence_unit = {r["id"]: r["unit_id"] for r in conn.execute(
            "SELECT id, unit_id FROM sentences WHERE retired_snapshot IS NULL")}
        sent_ord = {r["id"]: r["ord"] for r in conn.execute(
            "SELECT id, ord FROM sentences WHERE retired_snapshot IS NULL")}
        self.unit_refs: dict[str, list[sqlite3.Row]] = {}
        refs = conn.execute("SELECT * FROM refs ORDER BY id").fetchall()
        refs.sort(key=lambda r: (sent_ord.get(r["sentence_id"], -1), r["id"]))
        for ref in refs:
            uid = self.sentence_unit.get(ref["sentence_id"], ref["sentence_id"])
            self.unit_refs.setdefault(uid, []).append(ref)
        self.todos = conn.execute("SELECT * FROM todos ORDER BY file, line, id").fetchall()
        self.dormant = conn.execute("SELECT * FROM dormant ORDER BY file, line_start, id").fetchall()
        owners = _note_owners([r for r in rows if r["kind"] in NOTE_KINDS],
                              _kept_units(conn), paper.main)
        self.paths = {r["id"]: p for p, r in owners.items()}
        self.findings = conn.execute(
            "SELECT * FROM findings WHERE status IN ('open', 'dismissed') ORDER BY file, line, rule, fp").fetchall()
        snap = current_snapshot(conn)
        self.sha = snap["sha"][:7] if snap is not None else ""
        try:
            self.flags = conn.execute("SELECT owner_id, flag FROM flags ORDER BY owner_id").fetchall()
            self.links = conn.execute("SELECT id, src, dst, label FROM user_links ORDER BY id").fetchall()
        except sqlite3.OperationalError:   # a database from before these tables
            self.flags, self.links = [], []
        try:
            self.raw = {r["unit_id"]: r["raw"] for r in conn.execute("SELECT * FROM unit_raw")}
            self.bullets = {r["unit_id"]: r["body"] for r in conn.execute("SELECT * FROM bullets")}
            self.accepted, self.split = acceptances(conn), {
                r["unit_id"]: r for r in conn.execute("SELECT * FROM splits")}
            self.edits = {r["id"]: r for r in conn.execute("SELECT * FROM edits ORDER BY created_seq")}
            self.renderings, self.evidence = rendering_states(conn), Evidence(conn)
        except sqlite3.OperationalError:
            self.raw, self.bullets, self.accepted, self.split, self.edits, self.renderings, self.evidence = {}, {}, {}, {}, {}, {}, None
        self.last_edit = {e["unit_id"]: e for e in self.edits.values()}
        meta = {r[0]: json.loads(r[1]) for r in conn.execute("SELECT key, value FROM meta WHERE key IN (?,?,?,?)",
                                                             (LAST_BUILD_KEY, DAMAGED_KEY, INDEX_KEY, JOBS_KEY))}
        self.last_build, self.damaged = meta.get(LAST_BUILD_KEY), meta.get(DAMAGED_KEY, {})
        self.index_problem, self.jobs = meta.get(INDEX_KEY), meta.get(JOBS_KEY, {})
        self.literature = _literature_paths(conn)
        self.reviewed = {k: p for p, r in self.literature.items() if r is not None for k in r["keys"]}
        self.flag_of = {f["owner_id"]: f["flag"] for f in self.flags}
        self.number, self.beside = {}, {}   # paragraph -> its number in the section; -> (previous, next) in reading order
        seen: dict[str | None, int] = {}
        blocks = [r for r in self.live if r["kind"] in _BLOCK_KINDS]
        for i, r in enumerate(blocks):
            self.number[r["id"]] = seen[r["parent_id"]] = seen.get(r["parent_id"], 0) + 1
            near = [blocks[j] if 0 <= j < len(blocks) else None for j in (i - 1, i + 1)]
            self.beside[r["id"]] = [n if n is not None and self.is_main(n["file"]) == self.is_main(r["file"]) else None
                                    for n in near]
        self.dates: dict[str, tuple[str, str]] = {}   # render_vault fills these two, see _dates
        self.span = ("", "")

    @cached_property
    def spoken(self) -> dict[str, str]:
        """Text of every paragraph and caption with its mathematics in words."""
        return {r["id"]: spoken(r["text_plain"]) for r in self.by_id.values() if r["kind"] in _BLOCK_KINDS + ("caption",)}

    def is_main(self, file: str) -> bool:
        """Whether file belongs to the main part of the paper (the main file or a file it includes)."""
        return (self.parts.get(file) or ("main" if file == self.paper.main else "si")) == "main"

    def rendered(self, kinds: tuple[str, ...]) -> list[sqlite3.Row]:
        return [self.by_id[uid] for uid in self.paths if self.by_id[uid]["kind"] in kinds]

    def path(self, r: sqlite3.Row) -> str | None:
        return self.paths.get(r["id"]) or note_path(r, self.paper.main)

    def resolve(self, label: str, from_file: str) -> sqlite3.Row | None:
        """The live unit with this label: same file first, then the main part, then any."""
        cands = self.by_label.get(label, [])
        for pick in ([c for c in cands if c["file"] == from_file],
                     [c for c in cands if self.is_main(c["file"])], cands):
            if pick:
                return pick[0]
        return None

    def section_title(self, uid: str | None) -> str:
        r = self.by_id.get(uid) if uid else None
        return section_name(r["title"]) if r is not None and r["kind"] == "section" else ""

    def place(self, uid: str | None) -> str:
        """A section with the one it sits in: "The long-time tail: Physical meaning."."""
        r = self.by_id.get(uid) if uid else None
        titles = [spoken(t) for t in ((self.section_title(r["parent_id"]), self.section_title(uid)) if r else ()) if t]
        return ": ".join(titles)

    def caption(self, f: sqlite3.Row) -> sqlite3.Row | None:
        return next((c for c in self.live if c["kind"] == "caption" and c["file"] == f["file"]
                     and f["start_off"] <= c["start_off"] < f["end_off"]), None)

    def title(self, r: sqlite3.Row) -> str:
        """What the note is about, for the `title` property; the search tools put it in front of every passage."""
        if r["kind"] == "section":
            return self.place(r["id"]) or UNTITLED
        if r["kind"] in _LABELLED:
            cap = self.caption(r) if r["retired_snapshot"] is None else None
            about = _first_words(self.spoken[cap["id"]], 12) if cap is not None else self.place(r["parent_id"])
            return self.float_name(r) + (f": {about}" if about else "")
        if r["kind"] == "abstract":
            return "Abstract"
        n, place = self.number.get(r["id"]), self.place(r["parent_id"])
        where = (f"{place}, paragraph {n}" if place else f"Paragraph {n}") if n else place or "Removed paragraph"
        return f"{where}: {_first_words(self.spoken[r['id']]) or r['id']}"

    def head(self, kind: str, title: str, items: list[tuple[str, object]], uid: str | None = None,
             status: str = "active") -> list[str]:
        """The properties of a generated note. title, type, status, created, updated and tags are what the lint
        of the vault tools requires."""
        created, updated = self.dates.get(uid, self.span)
        tags = [] if any(k == "tags" for k, _ in items) else [("tags", [f"papergraph/{kind}"])]
        return _frontmatter([("type", f"paper-{kind}"), ("title", title), ("paper", self.paper.key), ("status", status),
                             ("created", _Date(created)), ("updated", _Date(updated)), *items, *tags, ("generated", True)])

    def unit_head(self, kind: str, r: sqlite3.Row, items: list[tuple[str, object]]) -> list[str]:
        """The properties of the note of a unit."""
        live = r["retired_snapshot"] is None
        return self.head(kind, self.title(r), [
            ("id", r["id"]), ("kind", r["kind"]), *([] if r["kind"] in _BLOCK_KINDS else [("label", r["label"])]),
            ("section", spoken(self.section_title(r["parent_id"]))), ("part", "main" if self.is_main(r["file"]) else "si"),
            ("order", r["ord"] if live else None), *items, *_state(self, r["id"]),
            *self.flag_tags(r["id"], f"papergraph/{kind}")], r["id"], "active" if live else "removed")

    def section_link(self, r: sqlite3.Row) -> str:
        return _link(self.path(r), section_name(r["title"]))

    def float_name(self, r: sqlite3.Row) -> str:
        return f"{_FLOAT_NAME.get(r['kind'], 'Figure')} {r['label'] or r['slug']}"

    def float_link(self, r: sqlite3.Row) -> str:
        return _link(self.path(r), self.float_name(r))

    def total_words(self, uid: str) -> int:
        """Words of a live section and all its live subsections; units.words holds only its own."""
        r = self.by_id[uid]
        return (r["words"] or 0) + sum(self.total_words(k["id"]) for k in self.children.get(uid, [])
                                       if k["kind"] == "section")

    def word_target(self, uid: str) -> int | None:
        s = self.settings.get(uid)
        return s["word_target"] if s is not None else None

    def mode(self, uid: str) -> str:
        s = self.settings.get(uid)
        return s["mode"] if s is not None and s["mode"] else self.paper.default_mode

    def ref_text(self, ref: sqlite3.Row, from_file: str) -> str:
        if ref["kind"] == "cite":
            return f"cite:{ref['target']}"
        if ref["kind"] == "ref":
            target = self.resolve(ref["target"], from_file)
            if target is not None and target["kind"] in _LABELLED:
                return self.float_link(target)
            if target is not None and target["kind"] == "section":
                return self.section_link(target)
            return f"ref:{ref['target']}"
        return _safe(ref["target"])

    def unit_link(self, u: sqlite3.Row) -> str:
        """Wikilink to the note of any unit that has one; its id otherwise."""
        if u["kind"] == "section" and u["slug"]:
            return self.section_link(u)
        if u["kind"] in _LABELLED and u["slug"]:
            return self.float_link(u)
        path = self.path(u)
        return _link(path, u["id"]) if path else u["id"]

    def marks(self, uid: str) -> list[str]:
        """The user's links of one unit, as a section of its note."""
        mine = [k for k in self.links if uid in (k["src"], k["dst"])]
        if not mine:
            return []
        out = ["", "## Links", ""]
        for k in mine:
            other = self.by_id.get(k["dst"] if k["src"] == uid else k["src"])
            if other is None:
                continue
            arrow = "→" if k["src"] == uid else "←"
            out.append(f"- {arrow} {self.unit_link(other)}" + (f" · {_safe(k['label'])}" if k["label"] else ""))
        return out

    def flag_tags(self, uid: str, base: str) -> list[tuple[str, object]]:
        """Frontmatter entries for the flag; the tag lets Obsidian's graph colour notes by flag."""
        flag = self.flag_of.get(uid)
        return [("flag", flag), ("tags", [base] + ([f"flag/{flag}"] if flag else []))]

    def cite(self, key: str) -> str:
        """A citation key for the reader, linked when the paper has a review note."""
        return _link(self.reviewed[key], _cite(key)) if key in self.reviewed else _cite(key)

    def paragraph_line(self, p: sqlite3.Row) -> str:
        parts = [self.unit_link(p), f"{p['words']} words", _first_words(p["text_plain"])]
        refs = list(dict.fromkeys(self.ref_text(r, p["file"]) for r in self.unit_refs.get(p["id"], [])))
        return "- " + " · ".join(x for x in parts + refs if x)


# ---------------------------------------------------------------- properties

def _dates(conn: sqlite3.Connection, v: _View) -> tuple[dict[str, tuple[str, str]], tuple[str, str]]:
    """(unit id -> (created, updated), the same for the whole paper), as days. A unit is created with its first
    snapshot and updated by a version that changed its text and by the author's commands on it."""
    day = {r["id"]: (r["committed_at"] or "")[:10] for r in conn.execute("SELECT id, committed_at FROM snapshots")}
    created = {u: day.get(r["first_snapshot"], "") for u, r in v.by_id.items()}
    updated = dict(created)

    def touch(uid: str, when: str) -> None:
        if uid in updated:
            updated[uid] = max(updated[uid], when)
    last: dict[str, str] = {}
    for uid, snap, text in conn.execute("SELECT unit_id, snapshot_id, text_hash FROM unit_history ORDER BY snapshot_id"):
        if last.setdefault(uid, text) != text:
            touch(uid, day.get(snap, ""))
        last[uid] = text
    for uid, r in v.by_id.items():
        if r["retired_snapshot"] is not None:
            touch(uid, day.get(r["retired_snapshot"], ""))
    for uid, ts in conn.execute(
            "SELECT m.uid, e.ts FROM (SELECT owner_id AS uid, updated_seq AS seq FROM notes UNION ALL "
            "SELECT owner_id, updated_seq FROM flags UNION ALL SELECT unit_id, updated_seq FROM bullets UNION ALL "
            "SELECT unit_id, seq FROM bullet_versions UNION ALL SELECT unit_id, seq FROM renderings UNION ALL "
            "SELECT unit_id, created_seq FROM edits UNION ALL "
            "SELECT unit_id, decided_seq FROM edits UNION ALL SELECT src, created_seq FROM user_links UNION ALL "
            "SELECT dst, created_seq FROM user_links) m JOIN events e ON e.seq = m.seq"):
        touch(uid, ts[:10])
    for uid, snap in conn.execute("SELECT unit_id, snapshot_id FROM unit_content WHERE snapshot_id IS NOT NULL"):
        touch(uid, day.get(snap, ""))
    for section, name in (v.evidence.sheet_of if v.evidence is not None else {}).items():
        touch(section, v.evidence.sheets[name]["changed"])
    for uid, s in v.renderings.items():    # a sheet has no commit; the note changes when its paragraph gets stale
        if "sheet-changed" in s["reasons"]:
            touch(uid, max((v.evidence.sheets[n]["changed"] for n in v.evidence.sheets_around(uid)), default=""))
    for r in v.live:                       # a section shows its paragraphs, a float its caption
        if r["kind"] in _BLOCK_KINDS and r["parent_id"]:
            touch(r["parent_id"], updated[r["id"]])
        elif r["kind"] in _FLOAT_KINDS and (cap := v.caption(r)) is not None:
            touch(r["id"], updated[cap["id"]])
    days = [d for d in day.values() if d] or [""]
    return {u: (created[u], updated[u]) for u in created}, (min(days), max([*days, *updated.values()]))


def _state(v: _View, uid: str) -> list[tuple[str, object]]:
    """The properties that say how far a paragraph is. This is the one place where they come from the store.
    A removed paragraph has no rendering."""
    if v.by_id[uid]["kind"] not in _BLOCK_KINDS:
        return []
    state = v.renderings.get(uid)
    made = state["rendering"] if state else None
    return [("bullets", _bullets_state(v, uid)), ("rendering", state["state"] if state else None),
            ("style", made["style"] if made else None)]


def _bullets_state(v: _View, uid: str) -> str:
    body = v.bullets.get(uid)
    return "none" if not body else "accepted" if v.accepted[uid] == "yes" else "draft"


def _open_state(v: _View, uid: str) -> tuple[str | None, sqlite3.Row | None]:
    """(pending | conflict | refused | None, the edit) of a unit: its text that is not in the paper."""
    edit, raw = v.last_edit.get(uid), v.raw.get(uid)
    if edit is None:
        return None, None
    if edit["status"] in ("pending", "conflict"):
        return edit["status"], edit
    if edit["status"] == "rejected" and raw is not None and edit["base_hash"] == raw_hash(raw):
        return "refused", edit
    return None, None


# ---------------------------------------------------------------- notes

def _gone(r: sqlite3.Row) -> list[str]:
    return [] if r["retired_snapshot"] is None else ["Not current: this is no longer in the paper. Do not use it as evidence.", ""]


def _cite(key: str) -> str:
    """smithGardenPonds2031 -> Smith 2031 (smithGardenPonds2031)."""
    m = _CITE_KEY.match(key)
    return f"{m.group(1).capitalize()} {m.group(2)} ({key})" if m else key


def _index(v: _View, sections: list[sqlite3.Row]) -> str:
    p = v.paper
    # The commit is always quoted: a hex prefix can look like a number to YAML.
    lines = v.head("index", f"{p.key}: index of the paper", [("branch", p.branch), ("commit", _Quoted(v.sha))])
    lines += ["", f"# {p.key}", "", f"Branch `{p.branch}`, commit `{v.sha}`. Start with [[{HOT.removesuffix('.md')}|Hot]]: what is open now."]
    if _OVERLEAF_ID.fullmatch(p.overleaf_id):   # any other id names a mirror, not a project on Overleaf
        lines += ["", f"[Open in Overleaf](https://www.overleaf.com/project/{p.overleaf_id})"]
    n = lambda *kinds: sum(r["kind"] in kinds for r in v.live)
    lines += ["", f"{n('section')} sections, {n(*_BLOCK_KINDS)} paragraphs, {n(*_FLOAT_KINDS)} figures and tables, "
              f"{n('equation')} labelled equations.", "", "## Sections", ""]
    lines += _table(["Section", "Words", "Target"],
                    [[v.section_link(s), v.total_words(s["id"]), v.word_target(s["id"])]
                     for s in sections if s["retired_snapshot"] is None])
    counts: dict[str, int] = {}
    for f in v.findings:
        if f["status"] == "open":
            counts[f["rule"]] = counts.get(f["rule"], 0) + 1
    lines += ["", "## Open findings", ""]
    lines += _table(["Rule", "Open"], [[r, n] for r, n in sorted(counts.items())]) if counts else ["None."]
    if v.literature:
        lines += ["", "## Literature", "", f"{len(v.literature) - 1} papers with review notes: {_link(FINDINGS_NOTE, 'findings and list')}."]
    lines += ["", "## Reports", ""] + [f"- [[{WIKI}reports/{k}|{t}]]" for k, t in _REPORTS]
    return _doc(lines)


def _hot(v: _View) -> str:
    """What is open now, from the state only and in under 500 words: a reader of the vault starts here."""
    p = v.paper
    report = lambda k: f"[[{WIKI}reports/{k}|{dict(_REPORTS)[k]}]]"

    def units(what: str, uids: list[str], where: str) -> str:
        links = [v.unit_link(v.by_id[u]) for u in uids[:HOT_ITEMS] if u in v.by_id]
        more = f" and {len(uids) - HOT_ITEMS} more" if len(uids) > HOT_ITEMS else ""
        return f"- {what}: {len(uids)}" + (f" · {', '.join(links)}{more} · {report(where)}" if uids else "")
    edits: dict[str | None, list[str]] = {}
    for uid in v.last_edit:
        edits.setdefault(_open_state(v, uid)[0], []).append(uid)
    accepted = {u: a for u, a in sorted(v.accepted.items()) if v.bullets.get(u) or a == "split"}
    flags: dict[str, list[str]] = {}
    for f in v.flags:
        flags.setdefault(f["flag"], []).append(f["owner_id"])
    severity = [f["severity"] for f in v.findings if f["status"] == "open"]
    found = ", ".join(f"{severity.count(s)} {s}" for s in ("error", "warn", "info") if s in severity)
    lines = v.head("hot", f"{p.key}: what is open now", [("branch", p.branch), ("commit", _Quoted(v.sha))])
    lines += ["", f"# Hot: {p.key}", "", f"Paper {p.key}, branch `{p.branch}`, commit `{v.sha}`. All sections: "
              f"[[{INDEX.removesuffix('.md')}|Index]].",
              *(["", "The search index is out of date: use file search until its refresh succeeds "
                 f"({report('roundtrip')})."] if v.index_problem else []), "", "## Settings", "",
              f"- Main file `{p.main}`" + (f", supporting information `{p.si}`" if p.si else "") + f", mode {p.default_mode}",
              f"- Builds into the paper: {'on' if p.work_clone else 'off'}, LaTeX check: {'on' if p.build_cmd else 'off'}",
              "", "## Open decisions", "",
              units("Bullets not accepted", [u for u, a in accepted.items() if a == "no"], "roundtrip"),
              *[units(f"Flag {k}", uids, "marks") for k, uids in sorted(flags.items()) if k not in ("key", "done")],
              f"- Todos in the source: {sum(t['state'] == 'live' for t in v.todos)} · {report('todos')}",
              f"- Findings: {found or 'none'} · {report('check')}",
              "", "## Text that is not in the paper", "", "Do not use it as evidence.", "",
              units("Pending edits", edits.get("pending", []), "roundtrip"),
              units("Conflicts, the source changed since the edit", edits.get("conflict", []), "roundtrip"),
              units("Refused edits", edits.get("refused", []), "roundtrip"),
              "", "## Stale", "",
              units("Bullets changed after they were accepted", [u for u, a in accepted.items() if a == "stale"], "roundtrip"),
              units("Split after the bullets were accepted, assign them again", [u for u, a in accepted.items() if a == "split"], "roundtrip"),
              *[units(what, [u for u, s in v.renderings.items() if s["state"] == state], "renderings")
                for state, what in (("stale", "Prose older than what it was made from"), ("manual", "Prose changed by the author"))],
              f"- Notes with damaged markers: {len(v.damaged)}" + (f" · {report('roundtrip')}" if v.damaged else "")]
    return _doc(lines)


def _section(v: _View, s: sqlite3.Row) -> str:
    live = s["retired_snapshot"] is None
    lines = v.unit_head("section", s, [("words", s["words"]), ("word_target", v.word_target(s["id"])),
                                       ("mode", v.mode(s["id"]))])
    lines += ["", f"# {section_name(s['title'])}"]
    if not live:
        lines += ["", *_gone(s)[:1]]
    nav = []
    parent = v.by_id.get(s["parent_id"]) if s["parent_id"] else None
    if parent is not None and parent["slug"]:
        nav.append(f"Parent: {v.section_link(parent)}")
    kids = v.children.get(s["id"], []) if live else []
    subs = [k for k in kids if k["kind"] == "section"]
    if subs:
        nav.append("Subsections: " + ", ".join(v.section_link(k) for k in subs))
    floats = [k for k in kids if k["kind"] in _FLOAT_KINDS and k["slug"]]
    if floats:
        nav.append("Floats: " + ", ".join(v.float_link(k) for k in floats))
    equations = [k for k in kids if k["kind"] == "equation"]
    if equations:
        nav.append("Equations: " + ", ".join(v.float_link(k) for k in equations))
    if live and v.evidence is not None and (sheet := v.evidence.sheet_of.get(s["id"])) is not None:
        nav.append(f"Sheet: {_link(SHEETS + sheet + '.md', 'what the section needs')}")
    if nav:
        lines += [""] + nav
    paras = [k for k in kids if k["kind"] == "paragraph"]
    if paras:
        lines += ["", "## Paragraphs", ""] + [v.paragraph_line(p) for p in paras]
    return _with_notes(lines + v.marks(s["id"]), v.notes.get(s["id"]))


def _paragraph(v: _View, p: sqlite3.Row) -> str:
    """One atomic unit: its text in plain words, where it sits, what it points at, its text and draft
    bullets as editable regions, the user's marks and notes."""
    live, text = p["retired_snapshot"] is None, v.spoken[p["id"]]
    from papergraph.phrases import phrase_properties   # phrases builds on this module
    lines = v.unit_head("paragraph", p, [("words", p["words"]), *phrase_properties(v, p["id"])])
    lines += ["", f"# {'Abstract' if p['kind'] == 'abstract' else '¶ ' + (_first_words(text) or p['id'])}", "", *_gone(p)]
    if live and (jobs := v.jobs.get(p["id"])):   # comments of the source: no part of the text, its hash or its words
        lines += [*(f"Job: {_safe(spoken(j).replace('<!--', ''))}" for j in jobs), ""]
    if live and text:   # early, so that a search result shows it
        lines += [f"Search text: {_safe(text)}", "", "The search text is a search aid, not a wording to quote. The exact "
                  f"source: `papergraph unit {v.paper.key} {p['id']}`, or the text below when it is in sync. What the "
                  "paragraph has to say: the draft bullets, when they are accepted.", ""]
    section = v.by_id.get(p["parent_id"]) if p["parent_id"] else None
    if section is not None and section["slug"]:
        lines.append(f"Section: {v.section_link(section)}")
    refs = list(dict.fromkeys(v.ref_text(r, p["file"]) for r in v.unit_refs.get(p["id"], []))) if live else []
    points = [r for r in refs if not r.startswith("cite:")]
    cites = [v.cite(r.removeprefix("cite:")) for r in refs if r.startswith("cite:")]
    beside = [f"{what}: {v.unit_link(n)}" for what, n in zip(("Previous", "Next"), v.beside.get(p["id"], ())) if n is not None]
    if beside:
        lines.append(" · ".join(beside))
    if points:
        lines.append("Refers to: " + " · ".join(points))
    if cites:
        lines.append("Cites: " + " · ".join(cites))
    return _with_notes(lines + v.marks(p["id"]) + _text_region(v, p, live) + _bullets_region(v, p["id"]),
                       v.notes.get(p["id"]))


def _source_block(title: str, tex: str) -> list[str]:
    """Read-only LaTeX as a quoted code block."""
    return ["", title, "", "<!-- papergraph:source:begin -->"] + \
        [f"> {line}".rstrip() for line in [_FENCE + "latex", *lf(tex).split("\n"), _FENCE]] + ["<!-- papergraph:source:end -->"]


def _text_region(v: _View, p: sqlite3.Row, live: bool) -> list[str]:
    state, edit = _open_state(v, p["id"])
    raw = v.raw.get(p["id"])
    if not live or raw is None:
        if state not in ("pending", "conflict"):
            return []
        return ["", "## Text (read only)", "", f"conflict {edit['id']}: the unit is no longer in the paper"] + \
            _source_block(f"The text of {edit['id']} (read only, not current):", edit["new_tex"])
    base, shown, after = raw_hash(raw), lf(raw), []
    if state is None or state == "refused":
        status = "in sync"
        if state == "refused":
            status += f". The last build refused {edit['id']}: {_safe(edit['reason'])}"
            after = _source_block(f"The refused text of {edit['id']} (read only, not current):", edit["new_tex"])
    else:
        shown = edit["new_tex"]
        if state == "pending":
            status = f"pending edit {edit['id']}"
        else:
            status = f"conflict {edit['id']}: the source changed since this edit"
            after = _source_block("The current source (read only). Work it into the text above and save:", raw)
        status += ". Not current: the LaTeX here is a proposal, the paper still has another text"
    if _FENCE in shown or _MARK in shown:   # the region could not be read back
        return ["", "## Text (read only)", "", status, "", "This text cannot be edited here. Use `papergraph edit`."] + after
    return ["", "## Text", "", status, "", f"<!-- papergraph:text:begin base={base} -->", _FENCE + "latex", shown, _FENCE,
            "<!-- papergraph:text:end -->"] + after


def _bullets_region(v: _View, uid: str) -> list[str]:
    if uid not in v.raw and not v.bullets.get(uid):
        return []
    body = v.bullets.get(uid)
    base, accepted = bullets_base(body), v.accepted.get(uid, "no")
    said = {"yes": "Accepted.", "stale": "Changed after they were accepted.", "no": "Not accepted yet.", "split": ""}[accepted]
    if not body:
        said = "None yet. Write them between the two marker lines."
    if accepted == "split":
        origin, was = v.by_id[v.split[uid]["origin_id"]], v.split[uid]["origin_hash"]
        why = ("it is open which text the accepted bullets belong to. Either several paragraphs have the same text, or the "
               "bullets were accepted only for the first part of this text" if origin["id"] == uid and not was else
               f"the bullets were accepted for a longer text, which is split now (it was {v.unit_link(origin)})")
        said = f"{said} Not accepted: {why}. Keep here only the bullets of this paragraph and accept them again.".strip()
    return ["", "## Draft bullets", "", said, "",
            f"<!-- papergraph:bullets:begin base={base} accepted={accepted} -->",
            *([body] if body else []), "<!-- papergraph:bullets:end -->"]


def strip_regions(generated: str) -> str:
    """The generated part of a note without its editable regions and source blocks."""
    return _ANY_REGION.sub("", generated)


def read_regions(content: str) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """({region: (base, body)}, damaged region names) of a unit note as it is on disk. A region is read
    only when its two markers (and the fence of the text) are intact and occur once; one that has left
    some trace but cannot be read is damaged. A note from before the regions existed has no trace."""
    generated = split_notes(content)[0]
    found, damaged = {}, []
    for name, pattern in _REGION.items():
        m = pattern.search(generated)
        whole = m is not None and all(generated.count(f"{_MARK}{name}:{end}") == 1 for end in ("begin", "end")) \
            and _MARK not in m.group(2) and _FENCE not in m.group(2)
        if whole:
            found[name] = (m.group(1), m.group(2))
        elif _REGION_TRACE[name].search(generated):
            damaged.append(name)
    return found, damaged


def shown_edit(content: str) -> str | None:
    """Id of the edit whose text the note showed when it was written, from its status line."""
    m = _SHOWN_EDIT.search(split_notes(content)[0].partition("\n## Text\n")[2])
    return m.group(1) if m else None


def note_links(body: str, paths: dict[str, str]) -> tuple[list[tuple[str, str]], list[str]]:
    """The `link:: [[note]] reason` lines of a user's note as (unit id, reason), and the targets that
    are no note of a unit. `paths` maps note paths to unit ids; a bare note name works when it is unique, and
    so does a path of the older layout."""
    links, unknown = [], []
    paths = {current_path(p): uid for p, uid in paths.items()}
    for line in _LINK_LINE.findall(body):
        m = _LINK_TARGET.match(line)
        name = re.split(r"[|#]", m.group(1), maxsplit=1)[0].strip().removesuffix(".md") if m else line.strip()
        path = current_path(name + ".md")
        hits = [paths[path]] if path in paths else [uid for p, uid in paths.items() if PurePosixPath(p).stem == name]
        if m and len(hits) == 1:
            links.append((hits[0], m.group(2).strip()))
        else:
            unknown.append(name)
    return links, unknown


def _labelled(v: _View, f: sqlite3.Row) -> str:
    """A figure, table or equation: where it sits, what it shows and which units refer to it."""
    live = f["retired_snapshot"] is None
    what = "equation" if f["kind"] == "equation" else "figure"
    lines = v.unit_head(what, f, []) + ["", f"# {v.float_name(f)}", "", *_gone(f)]
    caption = v.caption(f) if live else None
    if caption is not None:
        lines += [f"Caption: {_safe(v.spoken[caption['id']])}", ""]
    if live and what == "equation":
        lines += [f"In words: {_safe(math_words(json.loads(f['extra'])['raw']))}", ""]
    section = v.by_id.get(f["parent_id"]) if f["parent_id"] else None
    if section is not None and section["slug"]:
        lines.append(f"Section: {v.section_link(section)}")
    extra = json.loads(f["extra"]) if f["extra"] else {}
    for g in extra.get("graphics") or []:
        lines.append(f"Graphics: `{_cell(g)}`")
    if extra.get("src"):
        lines.append(f"Script: `{_cell(extra['src'])}`")
    if live and what == "equation":
        lines += [f"Paragraph: {v.unit_link(u)}" for u in v.live if u["kind"] in _BLOCK_KINDS and u["file"] == f["file"]
                  and u["start_off"] <= f["start_off"] < u["end_off"]]
    users = []
    if live and f["label"]:
        labels = unit_labels(f)
        for uid, refs in v.unit_refs.items():
            u = v.by_id.get(uid)
            if u is not None and any(r["kind"] == "ref" and r["target"] in labels
                                     and (v.resolve(r["target"], u["file"]) or {"id": None})["id"] == f["id"] for r in refs):
                users.append(u)
    users.sort(key=v.order)
    if users:
        lines += ["", "## Referenced by", ""]
        for u in users:
            sec = v.by_id.get(u["parent_id"]) if u["parent_id"] else None
            where = v.section_link(sec) if sec is not None and sec["slug"] else ""
            lines.append("- " + " · ".join(x for x in (where, v.unit_link(u)) if x))
    if what == "equation":
        if len(labels := unit_labels(f)) > 1:
            lines += ["", "Labels: " + ", ".join(f"`{_cell(x)}`" for x in labels)]
        lines += _source_block("The equation (read only):", extra["raw"])
    return _with_notes(lines + v.marks(f["id"]), v.notes.get(f["id"]))


# ---------------------------------------------------------------- literature

def _own(text: str) -> str:
    """Text of a review note, without anything that a marker or a link could be read from."""
    return _safe(text).replace("<!--", "").replace("[[", "[").replace("]]", "]")


def _literature_dates(conn: sqlite3.Connection, v: _View) -> dict[str, tuple[str, str]]:
    """Like _dates: a reference is created with its first review note, updated with its files and the author's text."""
    day = lambda table, column: {r[0]: r[1][:10] for r in conn.execute(
        f"SELECT x.{column}, e.ts FROM {table} x JOIN events e ON e.seq = x.{'updated_seq' if table == 'notes' else 'seq'}")}
    files, first, notes = day("literature_notes", "file"), day("literature_refs", "id"), day("notes", "owner_id")
    refs = [r for r in v.literature.values() if r is not None]
    out = {r["id"]: (first.get(r["id"], ""), max(first.get(r["id"], ""), notes.get(r["id"], ""),
                                                 *(files[e["file"]] for e in r["entries"]))) for r in refs}
    seen = [*first.values(), *files.values()] or [notes.get(FINDINGS_ID, "")]
    return {**out, FINDINGS_ID: (min(seen), max(*seen, notes.get(FINDINGS_ID, "")))}


def _reference(v: _View, r: dict, cited: dict) -> str:
    """One reviewed paper: its record, what the review notes say of it and how they know, where the draft cites it."""
    contexts = [c for k in r["keys"] for c in cited["keys"].get(k, {"contexts": []})["contexts"]]
    name = _cite(r["key"]) if r["key"] else r["doi"]
    lines = v.head("reference", f"{name}: {_own(r['title'])}", [
        ("id", r["id"]), ("key", r["key"]), ("doi", r["doi"]), ("year", _Quoted(r["year"]) if r["year"] else None), ("cited", bool(contexts)),
        ("source_levels", list(dict.fromkeys(c["source"] for c in r["claims"])))], r["id"], "active" if r["entries"] else "removed")
    lines += ["", f"# {name}", "", _own(r["title"]), ""]
    if not r["entries"]:
        lines += ["Not current: the review notes do not have this paper any more. Do not use it as evidence."]
    lines += [f"{what}: {_own(r[f])}" for what, f in (("Authors", "authors"), ("Journal", "journal"), ("Year", "year"), ("Checked", "checked")) if r[f]]
    lines += [f"DOI: [{r['doi']}](<https://doi.org/{r['doi']}>)"] if r["doi"] else []
    if r["claims"]:
        lines += ["", "## Claims", "", "Statements of literature review notes, not passages that PaperGraph has read. The mark in front says "
                  "what the reviewer had in hand.", ""]
        for c in r["claims"]:
            lines += [f"- **{_own(level_text(c))}** {_own(c['statement'])}",
                      f"    - Scope: {_own(c['scope'])}" + (f". About: {c['about']}" if c["about"] else ""),
                      *([f"    - Quote: \"{_own(c['quote'])}\""] if c["quote"] else []), f"    - From `{_own(origin_text(c['origin']))}`"]
    elif r["entries"]:
        lines += ["", "**NOT READ.** The review note has only the record of this paper, so it supports no claim."]
    if r["remarks"]:
        lines += ["", "## Remarks of the reviewer", "", "No statements of the paper.", "", *(f"- {_own(x)}" for x in r["remarks"])]
    units = list(dict.fromkeys(c["unit"] for c in contexts))
    lines += ["", "## Cited in", ""] + ([f"- {' · '.join(x for x in (v.section_title(v.by_id[u]['parent_id']), v.unit_link(v.by_id[u])) if x)}"
                                         for u in units] or ["Not cited in the draft."])
    beside = list(dict.fromkeys(k for t in cited["together"] if set(t["keys"]) & set(r["keys"]) for k in t["keys"] if k not in r["keys"]))
    if beside:
        lines += ["", "## Cited together with", ""] + [f"- {v.cite(k)}" for k in beside]
    lines += ["", f"Across papers: {_link(FINDINGS_NOTE, 'findings')}"]
    return _with_notes(lines, v.notes.get(r["id"]))


def _findings_note(v: _View, conn: sqlite3.Connection) -> str:
    """The findings across papers with what they rest on, and the list of the reviewed papers."""
    from papergraph.query import positioning_data, rests_text, support_text   # query builds on this module
    paths = {r["doi"] or r["key"]: p for p, r in v.literature.items() if r is not None}
    lines = v.head("findings", f"{v.paper.key}: findings across papers", [("id", FINDINGS_ID)], FINDINGS_ID) + ["", "# Findings across papers"]
    found = positioning_data(conn, v.paper)["findings"]
    for kind in dict.fromkeys(f["kind"] for f in found):
        lines += ["", f"## {kind.capitalize()}", ""]
        for f in (f for f in found if f["kind"] == kind):
            lines.append(f"- {_own(f['statement'])}")
            lines += [f"    - Rests on {rests_text(f)}"] if f["whole_file"] else \
                [f"    - Rests on {_link(paths[s['doi'] or s['key']], _own(support_text(s)))}" for s in f["supports"]]
            lines += [f"    - Remark: {_own(f['remark'])}"] if f["remark"] else []
            lines += ["    - **CAUTION: rests on a SECONDARY SOURCE**"] if f["secondary"] else []
            lines.append(f"    - From `{_own(origin_text(f['origin']))}`")
    rows = [[_link(p, _cite(r["key"]) if r["key"] else r["doi"]).replace("|", "\\|"), _own(r["title"]),
             ", ".join(dict.fromkeys(c["source"] for c in r["claims"])) or "not read"] for p, r in v.literature.items() if r is not None]
    lines += ["", "## Reviewed papers", ""]
    head = ["Paper", "Title", "Source levels"]
    lines += [f"| {' | '.join(head)} |", "|---|---|---|", *(f"| {a} | {_cell(b)} | {c} |" for a, b, c in rows)] if rows else ["None."]
    return _with_notes(lines, v.notes.get(FINDINGS_ID))


# ---------------------------------------------------------------- reports

def _report_head(v: _View, title: str) -> list[str]:
    return v.head("report", f"{v.paper.key}: {title.lower()} report", []) + ["", f"# {title}", ""]


def _check(v: _View) -> str:
    def rows(status: str) -> list[list[object]]:
        return [[f["fp"], f["rule"], f["severity"], f"{f['file']}:{f['line']}" if f["file"] else "",
                 _safe(f["message"])] for f in v.findings if f["status"] == status]
    header = ["Fingerprint", "Rule", "Severity", "Location", "Message"]
    lines = _report_head(v, "Check") + ["## Open", ""]
    open_rows, dismissed = rows("open"), rows("dismissed")
    lines += _table(header, open_rows) if open_rows else ["None."]
    lines += ["", "## Dismissed", ""] + (_table(header, dismissed) if dismissed else ["None."])
    return _doc(lines)


def _todos(v: _View) -> str:
    lines = _report_head(v, "Todos")
    for state, title in (("live", "Live"), ("dormant", "Dormant"), ("plain", "Plain")):
        rows = [[f"{t['file']}:{t['line']}", v.section_title(t["section_id"]), _plain(t["text"])]
                for t in v.todos if t["state"] == state]
        lines += [f"## {title}", ""] + (_table(["Location", "Section", "Text"], rows) if rows else ["None."]) + [""]
    return _doc(lines)


def _dormant(v: _View) -> str:
    rows = [[f"{d['file']}:{d['line_start']}-{d['line_end']}", v.section_title(d["section_id"]),
             "; ".join(_plain(h) for h in json.loads(d["headings"] or "[]")),
             "; ".join(_safe(x) for x in json.loads(d["labels"] or "[]")), _first_words(d["text_plain"])]
            for d in v.dormant]
    lines = _report_head(v, "Dormant")
    lines += _table(["Location", "Section", "Headings", "Labels", "Start"], rows) if rows else ["None."]
    return _doc(lines)


def _words(v: _View, sections: list[sqlite3.Row]) -> str:
    rows = []
    for s in sections:
        if s["retired_snapshot"] is not None:
            continue
        target, total = v.word_target(s["id"]), v.total_words(s["id"])
        diff = "" if target is None else f"{total - target:+d}"
        rows.append([v.section_link(s), s["words"], total, target, diff])
    lines = _report_head(v, "Words") + _table(["Section", "Own", "Total", "Target", "Difference"], rows)
    return _doc(lines)


# ---------------------------------------------------------------- public API

def _marks(v: _View) -> str:
    """The user's flags and links, made in the viewer."""
    def where(uid: str) -> list[object]:
        u = v.by_id.get(uid)
        if u is None:
            return [uid, "", "", ""]
        if u["kind"] == "section":
            what = section_name(u["title"])
        elif u["kind"] in _LABELLED:
            what = v.float_name(u)
        else:
            what = _first_words(u["text_plain"])
        sec = u if u["kind"] == "section" else v.by_id.get(u["parent_id"])
        status = "" if u["retired_snapshot"] is None else "removed"
        return [uid, u["kind"], v.section_link(sec) if sec is not None and sec["kind"] == "section" else "", what + (f" ({status})" if status else "")]
    lines = _report_head(v, "Marks") + ["## Flags", ""]
    flags = [where(f["owner_id"]) + [f["flag"]] for f in v.flags]
    lines += _table(["Id", "Kind", "Section", "Item", "Flag"], flags) if flags else ["None."]
    links = [[k["id"]] + where(k["src"])[3:] + where(k["dst"])[3:] + [_safe(k["label"])] for k in v.links]
    lines += ["", "## Links", ""] + (_table(["Id", "From", "To", "Label"], links) if links else ["None."])
    return _doc(lines)


def _roundtrip(v: _View) -> str:
    """What stands between the vault and the paper: open edits, the last build, unaccepted bullets,
    damaged regions and unknown link targets."""
    def unit(uid: str) -> str:
        u = v.by_id.get(uid)
        return v.unit_link(u) if u is not None else uid
    lines = _report_head(v, "Round trip") + ["## Open edits", ""]
    rows = [[e["id"], unit(e["unit_id"]), v.section_title(v.by_id[e["unit_id"]]["parent_id"]) if e["unit_id"] in v.by_id else "",
             e["status"], e["origin"], _safe(e["reason"])] for e in v.edits.values() if e["status"] in ("pending", "conflict")]
    lines += _table(["Edit", "Unit", "Section", "Status", "Origin", "Reason"], rows) if rows else ["None."]
    lines += ["", "## Last build", ""]
    last = v.last_build
    lines += [f"- {_safe(x)}" for x in last["lines"]] if last else ["None."]
    refused = [[i, unit(v.edits[i]["unit_id"]), _safe(v.edits[i]["reason"])] for i in (last or {}).get("refused", [])
               if i in v.edits]
    lines += ["", "## Refused edits of the last build", ""]
    lines += _table(["Edit", "Unit", "Gate"], refused) if refused else ["None."]
    lines += ["", "## Bullets not accepted", ""]
    open_bullets = [f"- {unit(uid)}: {state}" for uid, state in sorted(v.accepted.items())
                    if state == "split" or v.bullets.get(uid) and state != "yes"]
    lines += open_bullets or ["None."]
    lines += ["", "## Search index", ""]
    if v.index_problem:
        first = v.index_problem["first"]
        lines += [f"- Out of date since {first['at']}: the refresh for the vault revision `{first['revision'][:7]}` failed: "
                  f"{_safe(first['reason'])}", "- Use file search until a sync refreshes it."]
    else:
        lines += ["No failed refresh."]
    lines += ["", "## Damaged regions", ""]
    lines += [f"- {path}: the markers of {', '.join(names)} are damaged. The note is left as it is and nothing is read "
              "from these regions. Repair the markers, or delete the file and sync to get it back."
              for path, names in sorted(v.damaged.items())] or ["None."]
    owners = {p: uid for uid, p in v.paths.items()}
    unknown = [f"- {unit(uid)}: `{_safe(t)}`" for uid, body in sorted(v.notes.items()) for t in note_links(body, owners)[1]]
    lines += ["", "## Unknown link targets", ""] + (unknown or ["None."])
    return _doc(lines)


def _renderings(v: _View) -> str:
    """Every paragraph with the state of its prose, also those without bullets."""
    count = lambda values: ", ".join(f"{values.count(x)} {x}" for x in dict.fromkeys(values)) or "none"
    lines = _report_head(v, "Renderings")
    lines += [f"- Prose: {count([s['state'] for s in v.renderings.values()])}",
              f"- Bullets: {count([_bullets_state(v, uid) for uid in v.renderings])}", ""]
    rows = [[v.unit_link(v.by_id[uid]), v.section_title(v.by_id[uid]["parent_id"]), s["state"],
             ", ".join(s["reasons"]) + (f" ({', '.join(f'`{_safe(c)}`' for c in s['changed'])})" if s["changed"] else ""),
             _bullets_state(v, uid) + (", split" if s["accepted"] == "split" else ""), s["rendering"]["style"] if s["rendering"] else "",
             "yes" if s["replaceable"] else f"no ({_safe('; '.join(s['refused']))})"]
            for uid, s in v.renderings.items()]
    lines += _table(["Unit", "Section", "Prose", "Reasons", "Bullets", "Style", "May be replaced"], rows) if rows else ["None."]
    return _doc(lines)


def _changes(v: _View, conn: sqlite3.Connection) -> str:
    lines = _report_head(v, "Changes")[:-1]
    for line in change_lines(snapshot_changes(conn, last=REPORTED_SNAPSHOTS)):   # headings of snapshots, bullets of their changes
        lines += ["", f"## {_safe(line)}", ""] if not line.startswith(" ") else [f"- {_safe(line)}"]
    return _doc(lines)


def render_vault(conn: sqlite3.Connection, paper: PaperConfig) -> dict[str, str]:
    from papergraph.phrases import phrases_note        # phrases builds on this module
    v = _View(conn, paper)
    v.dates, v.span = _dates(conn, v)
    sections = v.rendered(("section",))
    files = {INDEX: _index(v, sections), HOT: _hot(v)}
    for s in sections:
        files[v.path(s)] = _section(v, s)
    for f in v.rendered(_LABELLED):
        files[v.path(f)] = _labelled(v, f)
    for b in v.rendered(_BLOCK_KINDS):
        files[v.path(b)] = _paragraph(v, b)
    if v.literature:
        from papergraph.query import refs_data         # query builds on this module
        v.dates |= _literature_dates(conn, v)
        cited = refs_data(conn, paper)
        files |= {p: _reference(v, r, cited) if r is not None else _findings_note(v, conn) for p, r in v.literature.items()}
    files[f"{WIKI}reports/check.md"] = _check(v)
    files[f"{WIKI}reports/todos.md"] = _todos(v)
    files[f"{WIKI}reports/dormant.md"] = _dormant(v)
    files[f"{WIKI}reports/words.md"] = _words(v, sections)
    files[f"{WIKI}reports/marks.md"] = _marks(v)
    files[f"{WIKI}reports/roundtrip.md"] = _roundtrip(v)
    files[f"{WIKI}reports/renderings.md"] = _renderings(v)
    files[f"{WIKI}reports/phrases.md"] = phrases_note(v, conn)
    files[f"{WIKI}reports/changes.md"] = _changes(v, conn)
    return files


def split_notes(content: str) -> tuple[str, str]:
    i = content.find(NOTES_MARKER)
    if i < 0:
        return content, ""
    end = i + len(NOTES_MARKER)
    if content.startswith("\n", end):
        end += 1
    return content[:end], content[end:].strip()


def note_owners(conn: sqlite3.Connection, main: str) -> dict[str, str]:
    """Path -> id of every note with a part of the author, by the same rule as render_vault: units and reviewed papers.
    main is the paper's main file."""
    rows = conn.execute(f"SELECT * FROM units WHERE kind IN ({','.join('?' * len(NOTE_KINDS))})", NOTE_KINDS).fetchall()
    rows.sort(key=order_key(doc_parts(conn), main))
    return {**{p: r["id"] for p, r in _note_owners(rows, _kept_units(conn), main).items()},
            **{p: r["id"] if r is not None else FINDINGS_ID for p, r in _literature_paths(conn).items()}}


def owner_of(path: str, conn: sqlite3.Connection, main: str) -> str | None:
    """Unit id whose note renders at path, also when path is of the older layout."""
    return note_owners(conn, main).get(current_path(path))
