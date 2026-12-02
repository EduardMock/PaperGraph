"""Vault render: a pure projection of the SQLite state to Obsidian notes.

No clock, no filesystem: the same database always renders the same files. Lists are ordered by
stored order columns (main part first, then units.ord, which is reading order, then id).
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable
from pathlib import PurePosixPath

from papergraph.config import PaperConfig
from papergraph.store import current_snapshot, doc_parts
from papergraph.texlex import CITE_NAME
from papergraph.textnorm import to_plain

NOTES_HEADING = "## Notes"
UNTITLED = "(untitled)"  # how a section with an empty title is shown everywhere
NOTES_MARKER = "<!-- papergraph: everything below this line is kept on regeneration -->"

_FLOAT_KINDS = ("figure", "table")
_FLOAT_NAME = {"figure": "Figure", "table": "Table"}
_BLOCK_KINDS = ("paragraph", "abstract")              # the atomic units: one note each
NOTE_KINDS = ("section",) + _BLOCK_KINDS + _FLOAT_KINDS  # every unit that is a node of the graph
_ENV = re.compile(r"\\(?:begin|end)\s*\{[^{}]*\}")
_REF_CMD = re.compile(r"\\(?:" + CITE_NAME + r"|ref|cref|Cref|eqref|autoref|pageref|label)\*?\s*\{[^{}]*\}")
_YAML_SPECIAL = re.compile(r"[:#\[\]{},&*!|>'\"%@`]")
_YAML_PLAIN_WORDS = {"", "true", "false", "yes", "no", "on", "off", "null", "~"}
_NUMBERISH = re.compile(r"^(?:[-+.\d][\d._eE+-]*|[-+]?0[xXoObB][0-9a-fA-F_]+|[-+]?\.(?:inf|nan))$", re.I)
_REPORTS = (("check", "Check"), ("todos", "Todos"), ("dormant", "Dormant"), ("words", "Words"), ("marks", "Marks"))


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


def _quote(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _yaml(value: object) -> str:
    if isinstance(value, _Quoted):
        return _quote(value)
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
    out = "\n".join(lines).rstrip("\n") + "\n\n" + NOTES_HEADING + "\n" + NOTES_MARKER + "\n"
    return out + (body + "\n" if body else "")


def file_prefix(file: str) -> str:
    """Note-name prefix of a file other than main: its path without suffix, folders joined by '-'
    (SI.tex -> SI, sections/intro.tex -> sections-intro), so nested files never collide."""
    return "-".join(PurePosixPath(file).with_suffix("").parts)


def order_key(parts: dict[str, str], main: str):
    """Sort key of unit rows: main part first, then reading order."""
    return lambda r: ((parts.get(r["file"]) or ("main" if r["file"] == main else "si")) != "main", r["ord"], r["id"])


def note_path(unit: sqlite3.Row, main: str) -> str | None:
    """Vault path of a section or float note; units outside the main file are prefixed with file_prefix."""
    if unit["kind"] == "section":
        folder = "sections"
    elif unit["kind"] in _FLOAT_KINDS:
        folder = "figures"
    elif unit["kind"] in _BLOCK_KINDS:
        return f"paragraphs/{unit['id']}.md"   # ids are unique across files and never reused
    else:
        return None
    if not unit["slug"]:
        return None
    prefix = "" if unit["file"] == main else file_prefix(unit["file"]) + "-"
    return f"{folder}/{prefix}{unit['slug']}.md"


def _note_owners(units: list[sqlite3.Row], notes: dict[str, str], main: str) -> dict[str, sqlite3.Row]:
    """Path -> unit for every note to render: live units (in the given order) win a path, then
    retired units with a non-empty note, most recently retired first. A retired unit whose path is
    taken renders at `<path>-removed-<unit id>.md`, so its note never disappears."""
    live = [r for r in units if r["retired_snapshot"] is None]
    retired = [r for r in units if r["retired_snapshot"] is not None and (notes.get(r["id"]) or "").strip()]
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
            if r["label"]:
                self.by_label.setdefault(r["label"], []).append(r)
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
                              self.notes, paper.main)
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
        self.flag_of = {f["owner_id"]: f["flag"] for f in self.flags}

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
            if target is not None and target["kind"] in _FLOAT_KINDS:
                return self.float_link(target)
            if target is not None and target["kind"] == "section":
                return self.section_link(target)
            return f"ref:{ref['target']}"
        return _safe(ref["target"])

    def unit_link(self, u: sqlite3.Row) -> str:
        """Wikilink to the note of any unit that has one; its id otherwise."""
        if u["kind"] == "section" and u["slug"]:
            return self.section_link(u)
        if u["kind"] in _FLOAT_KINDS and u["slug"]:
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

    def paragraph_line(self, p: sqlite3.Row) -> str:
        parts = [self.unit_link(p), f"{p['words']} words", _first_words(p["text_plain"])]
        refs = list(dict.fromkeys(self.ref_text(r, p["file"]) for r in self.unit_refs.get(p["id"], [])))
        return "- " + " · ".join(x for x in parts + refs if x)


# ---------------------------------------------------------------- notes

def _index(v: _View, sections: list[sqlite3.Row]) -> str:
    p = v.paper
    # The sha is always quoted: a hex prefix can look like a number to YAML.
    lines = _frontmatter([("type", "paper-index"), ("paper", p.key), ("overleaf_sha", _Quoted(v.sha)),
                          ("generated", True)])
    lines += ["", f"# {p.key}", "", f"[Open in Overleaf](https://www.overleaf.com/project/{p.overleaf_id})",
              "", "## Sections", ""]
    lines += _table(["Section", "Words", "Target"],
                    [[v.section_link(s), v.total_words(s["id"]), v.word_target(s["id"])]
                     for s in sections if s["retired_snapshot"] is None])
    counts: dict[str, int] = {}
    for f in v.findings:
        if f["status"] == "open":
            counts[f["rule"]] = counts.get(f["rule"], 0) + 1
    lines += ["", "## Open findings", ""]
    lines += _table(["Rule", "Open"], [[r, n] for r, n in sorted(counts.items())]) if counts else ["None."]
    lines += ["", "## Reports", ""] + [f"- [[reports/{k}|{t}]]" for k, t in _REPORTS]
    return _doc(lines)


def _section(v: _View, s: sqlite3.Row) -> str:
    live = s["retired_snapshot"] is None
    lines = _frontmatter([
        ("type", "paper-section"), ("paper", v.paper.key), ("id", s["id"]), ("label", s["label"]),
        ("status", "active" if live else "removed"), ("words", s["words"]),
        ("word_target", v.word_target(s["id"])), ("mode", v.mode(s["id"])),
        *v.flag_tags(s["id"], "papergraph/section"), ("generated", True)])
    lines += ["", f"# {section_name(s['title'])}"]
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
    if nav:
        lines += [""] + nav
    paras = [k for k in kids if k["kind"] == "paragraph"]
    if paras:
        lines += ["", "## Paragraphs", ""] + [v.paragraph_line(p) for p in paras]
    return _with_notes(lines + v.marks(s["id"]), v.notes.get(s["id"]))


def _paragraph(v: _View, p: sqlite3.Row) -> str:
    """One atomic unit: where it sits, what it points at, the user's marks and notes. Never its text
    beyond the first words."""
    live = p["retired_snapshot"] is None
    lines = _frontmatter([
        ("type", "paper-paragraph"), ("paper", v.paper.key), ("id", p["id"]), ("kind", p["kind"]),
        ("status", "active" if live else "removed"), ("words", p["words"]),
        *v.flag_tags(p["id"], "papergraph/paragraph"), ("generated", True)])
    lines += ["", f"# {'Abstract' if p['kind'] == 'abstract' else '¶ ' + (_first_words(p['text_plain']) or p['id'])}", ""]
    section = v.by_id.get(p["parent_id"]) if p["parent_id"] else None
    if section is not None and section["slug"]:
        lines.append(f"Section: {v.section_link(section)}")
    refs = list(dict.fromkeys(v.ref_text(r, p["file"]) for r in v.unit_refs.get(p["id"], []))) if live else []
    points = [r for r in refs if not r.startswith("cite:")]
    cites = [r for r in refs if r.startswith("cite:")]
    if points:
        lines.append("Refers to: " + " · ".join(points))
    if cites:
        lines.append("Cites: " + " · ".join(cites))
    return _with_notes(lines + v.marks(p["id"]), v.notes.get(p["id"]))


def _figure(v: _View, f: sqlite3.Row) -> str:
    live = f["retired_snapshot"] is None
    lines = _frontmatter([("type", "paper-figure"), ("paper", v.paper.key), ("id", f["id"]), ("label", f["label"]),
                          ("status", "active" if live else "removed"),
                          *v.flag_tags(f["id"], "papergraph/figure"), ("generated", True)])
    lines += ["", f"# {v.float_name(f)}", ""]
    section = v.by_id.get(f["parent_id"]) if f["parent_id"] else None
    if section is not None and section["slug"]:
        lines.append(f"Section: {v.section_link(section)}")
    extra = json.loads(f["extra"]) if f["extra"] else {}
    for g in extra.get("graphics") or []:
        lines.append(f"Graphics: `{_cell(g)}`")
    if extra.get("src"):
        lines.append(f"Script: `{_cell(extra['src'])}`")
    if live:
        caption = next((c for c in v.live if c["kind"] == "caption" and c["file"] == f["file"]
                        and f["start_off"] <= c["start_off"] < f["end_off"]), None)
        if caption is not None:
            lines.append(f"Caption: {_first_words(caption['text_plain'])}")
    users = []
    if live and f["label"]:
        for uid, refs in v.unit_refs.items():
            u = v.by_id.get(uid)
            if u is not None and any(r["kind"] == "ref" and r["target"] == f["label"]
                                     and (v.resolve(r["target"], u["file"]) or {"id": None})["id"] == f["id"] for r in refs):
                users.append(u)
    users.sort(key=v.order)
    if users:
        lines += ["", "## Referenced by", ""]
        for u in users:
            sec = v.by_id.get(u["parent_id"]) if u["parent_id"] else None
            where = v.section_link(sec) if sec is not None and sec["slug"] else ""
            lines.append("- " + " · ".join(x for x in (where, v.unit_link(u)) if x))
    return _with_notes(lines + v.marks(f["id"]), v.notes.get(f["id"]))


# ---------------------------------------------------------------- reports

def _report_head(v: _View, title: str) -> list[str]:
    return _frontmatter([("type", "paper-report"), ("paper", v.paper.key), ("generated", True)]) + \
        ["", f"# {title}", ""]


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
        elif u["kind"] in _FLOAT_KINDS:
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


def render_vault(conn: sqlite3.Connection, paper: PaperConfig) -> dict[str, str]:
    v = _View(conn, paper)
    sections = v.rendered(("section",))
    files = {f"0_{paper.key}.md": _index(v, sections)}
    for s in sections:
        files[v.path(s)] = _section(v, s)
    for f in v.rendered(_FLOAT_KINDS):
        files[v.path(f)] = _figure(v, f)
    for b in v.rendered(_BLOCK_KINDS):
        files[v.path(b)] = _paragraph(v, b)
    files["reports/check.md"] = _check(v)
    files["reports/todos.md"] = _todos(v)
    files["reports/dormant.md"] = _dormant(v)
    files["reports/words.md"] = _words(v, sections)
    files["reports/marks.md"] = _marks(v)
    return files


def split_notes(content: str) -> tuple[str, str]:
    i = content.find(NOTES_MARKER)
    if i < 0:
        return content, ""
    end = i + len(NOTES_MARKER)
    if content.startswith("\n", end):
        end += 1
    return content[:end], content[end:].strip()


def owner_of(path: str, conn: sqlite3.Connection, main: str) -> str | None:
    """Unit id whose note renders at path, by the same rule as render_vault; main is the paper's main file."""
    notes = {r[0]: r[1] for r in conn.execute("SELECT owner_id, body FROM notes")}
    rows = conn.execute(f"SELECT * FROM units WHERE kind IN ({','.join('?' * len(NOTE_KINDS))})", NOTE_KINDS).fetchall()
    rows.sort(key=order_key(doc_parts(conn), main))
    owner = _note_owners(rows, notes, main).get(path)
    return owner["id"] if owner is not None else None
