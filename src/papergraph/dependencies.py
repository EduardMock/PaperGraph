"""What a paragraph was rendered from, and whether that still holds.

The evidence of a unit is the content of what its text and its accepted bullets point to: captions of
figures and tables, labelled equations, number macros, and the author's sheets of the sections around it. The
table `evidence_values` holds what the parsed documents do not: `refresh_evidence` fills it from the source at the
commit of the current snapshot, the vault writer adds the digests of the sheets. States are computed from it
on every question and never stored.

LaTeX evidence is compared without comments and with white space collapsed, because neither changes what is
printed. Bullets, prose and sheets are compared character by character (db.exact_digest).
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import TYPE_CHECKING

from papergraph.commands import raw_hash
from papergraph.db import exact_digest
from papergraph.guards import anchors
from papergraph.store import (EDITABLE_KINDS, acceptances, accepted_versions, applied_renderings, current_snapshot,
                              current_units, doc_parts, file_prefix, released, unit_labels)
from papergraph.texitems import _SI
from papergraph.texlex import Span, lex, line_of
from papergraph.texparse import _INCLUDE, Include, _match_brace, _resolve_include
from papergraph.textnorm import TEXT_VERSION, lf, normalize

if TYPE_CHECKING:
    from papergraph.config import PaperConfig
    from papergraph.gitmirror import Mirror

EVIDENCE_KEY = "evidence_of"   # meta: the commit and parser version that the evidence was read at
EVIDENCE_FORMAT = 2   # bump when refresh_evidence stores something else for the same commit
_DEFINITION = re.compile(
    r"\\((?:new|renew|provide)command|DeclareRobustCommand|DeclareMathOperator|[gex]?def|let|(?:New|Renew|Provide|Declare)DocumentCommand)"
    r"(?![A-Za-z])\s*\*?\s*\{?\s*\\([A-Za-z]+)(?![A-Za-z@])\s*\}?")
_NO_ARGUMENTS = re.compile(r"\s*(?:\[\s*0\s*\]\s*)?\{")
# What makes a definition depend on more than its place: a group, a conditional or the body of another macro.
_GROUP = re.compile(r"\\newif\s*\\[A-Za-z@]+|(\\(?:begingroup|bgroup|if(?!thenelse|f(?![A-Za-z@]))[A-Za-z@]*)(?![A-Za-z@])|\{)"
                    r"|(\\(?:endgroup|egroup|fi)(?![A-Za-z@])|\})|\\.", re.S)
_ANY_LABEL = re.compile(r"\\label\s*(?:\[[^\]]*\]\s*)?\{([^{}]*)\}")
_DOCUMENT = re.compile(r"\\begin\s*\{document\}")
_PLAIN_INPUT = re.compile(r"\\input\s+([^\s{}\\]+)")
_USE = re.compile(r"\\([A-Za-z]+)")
_FLOATS = ("figure", "table")
_SHEET_SECTION = re.compile(r"^section:[ \t]*[\"']?([^\"'\n]*?)[\"']?[ \t]*$", re.M)
_SHEET_ENTRY = re.compile(r"^[ \t]*(?:\|[ \t]*|[-*][ \t]+\*\*)([A-Z]\d+[a-z]?)(?:[ \t]*\||\*\*).*$", re.M)
_SRC = re.compile(r"%[ \t]*src:(.*)")   # the line of a bullet that names its entries in the sheet
_ENTRY = re.compile(r"[A-Z]\d+[a-z]?")
STALE = ("bullets-changed", "evidence-changed", "sheet-changed", "style-changed", "evidence-not-read")
BLOCKING = ("author-edit", "no-baseline", "pending-edit", "conflict")   # a text of the author is at stake


# ---------------------------------------------------------------- reading the source

def macro_definitions(read, tree, start: str) -> tuple[dict[str, str], dict[str, tuple[str, str]], set[str]]:
    """({macro: its value}, {macro: (`ambiguous` or `untracked`, where it is defined)}, files read) of `start` and
    every file it reads, the preamble included. Definitions count in reading order, as TeX reads them. A macro is
    ambiguous when it has more than one and the order does not settle it: one of them stands in a group, a
    conditional, another macro or after \\begin{document}, or is an error for LaTeX. The value then holds all of them.
    A macro with arguments, or made by \\let, is untracked: a format, not a value."""
    defs: dict[str, list[tuple[str, str | None, bool, str]]] = {}   # name -> (command, body, plain, place)
    seen: set[str] = set()

    def visit(file: str, plain: bool) -> None:
        seen.add(file)
        try:
            lx = lex(read(file))
        except FileNotFoundError:
            return
        m, depth, late = lx.masked, 0, len(lx.masked)
        if file == start and (body := _DOCUMENT.search(lx.masked)):
            late = body.start()
        found = [*_DEFINITION.finditer(m), *_INCLUDE.finditer(m), *_PLAIN_INPUT.finditer(m), *_GROUP.finditer(m)]
        for x in sorted(found, key=lambda x: (x.start(), x.re is _GROUP)):
            if x.re is _GROUP:
                depth = max(0, depth + (x.group(1) is not None) - (x.group(2) is not None))
                continue
            here = plain and not depth and x.start() < late
            if x.re is _DEFINITION:
                head = _NO_ARGUMENTS.match(m, x.end())
                end = _match_brace(m, head.end() - 1, len(m)) if head and x.group(1) != "let" else None
                defs.setdefault(x.group(2), []).append((x.group(1), normalize(m[head.end():end]) if end is not None else None,
                                                        here, f"{file}:{line_of(lx, x.start())}"))
                continue
            path = _resolve_include(_include(x), file, tree)
            if path is not None and path not in seen:
                visit(path, here)
    visit(start, True)
    values, notes = {}, {}
    for name, found in defs.items():
        kept: list[tuple[str, str | None, bool, str]] = []
        for d in found:
            if not (d[0] in ("providecommand", "ProvideDocumentCommand") and any(k[2] for k in kept)):   # else without effect
                kept.append(d)
        places = " and ".join(k[3] for k in kept)
        again = any(k[0] in ("newcommand", "DeclareMathOperator", "NewDocumentCommand") and b[0] != "let" for b, k in zip(kept, kept[1:]))
        if len(kept) > 1 and any(k[1] is not None for k in kept) and (again or kept[-1][1] is None or not all(k[2] for k in kept)):
            values[name], notes[name] = "\n".join(k[1] or k[3] for k in kept), ("ambiguous", places)
        elif kept[-1][1] is None:
            notes[name] = ("untracked", places)
        else:
            values[name] = kept[-1][1]
    return values, notes, seen


def _include(x: re.Match[str]) -> Include:
    """The include command of a match of _INCLUDE or _PLAIN_INPUT."""
    if x.re is _PLAIN_INPUT:
        command, target = "input", x.group(1)
    elif x.group(1):
        command, target = x.group(1), x.group(2).strip()
    else:
        command, target = x.group(3), f"{x.group(4).strip()}/{x.group(5).strip()}"
    return Include(command, target, Span(x.start(), x.end()), 0)


def _included(read, tree, file: str, tex: str, seen: tuple[str, ...] = ()) -> tuple[list[str], list[str]]:
    """(texts of the files that masked `tex` reads, with those they read, include commands that lead to no file)."""
    texts, lost = [], []
    for x in sorted([*_INCLUDE.finditer(tex), *_PLAIN_INPUT.finditer(tex)], key=lambda x: x.start()):
        path = _resolve_include(_include(x), file, tree)
        if path is None:
            lost.append(x.group(0))
        elif path not in seen:
            text = lex(read(path)).masked
            more, gone = _included(read, tree, path, text, (*seen, path))
            texts, lost = [*texts, normalize(text), *more], [*lost, *gone]
    return texts, lost


def read_sheet(text: str) -> dict:
    """Of a section sheet: the digest of the file, the section its properties name, a digest per entry (a table
    row or list item that starts with an id such as N3; white space may change), and the lines of each id that
    starts more than one. Nothing else is read."""
    head = text[4:].partition("\n---\n")[0] if text.startswith("---\n") else ""
    section = _SHEET_SECTION.search(head)
    rows: dict[str, list[tuple[int, str]]] = {}
    for m in _SHEET_ENTRY.finditer(text):
        rows.setdefault(m.group(1), []).append((text.count("\n", 0, m.start(1)) + 1, normalize(m.group(0))))
    return {"digest": exact_digest(text), "section": section.group(1) if section else "",
            "entries": {i: exact_digest("\n".join(t for _, t in r)) for i, r in rows.items()},
            "repeated": {i: [line for line, _ in r] for i, r in rows.items() if len(r) > 1}}


def refresh_evidence(conn: sqlite3.Connection, mirror: Mirror, paper: PaperConfig) -> None:
    """Read the macro definitions, the captions and the labels at the commit of the current snapshot, once per commit, and
    note in unit_content which units have another content than before: their text or what it points to."""
    snap = current_snapshot(conn)
    sha = snap["sha"]
    want = json.dumps([sha, TEXT_VERSION, EVIDENCE_FORMAT])
    row = conn.execute("SELECT value FROM meta WHERE key=?", (EVIDENCE_KEY,)).fetchone()
    if row is not None and row[0] == want:
        return
    same_commit = row is not None and json.loads(row[0])[0] == sha
    tree, texts = set(mirror.ls(sha)), {}

    def read(file: str) -> str:
        if file not in texts:
            texts[file] = mirror.read(sha, file)
        return texts[file]
    rows: list[tuple[str, str, str]] = []

    def macros(file: str, part: str) -> set[str]:
        values, notes, seen = macro_definitions(read, tree, file)
        rows.extend((f"macro {part}", k, v) for k, v in values.items())
        rows.extend((f"{what} {part}", k, places) for k, (what, places) in notes.items())
        return seen
    if paper.si and paper.si not in macros(paper.main, "main"):   # a document of its own, with its own preamble
        macros(paper.si, "si")
    masked = {f: lex(read(f)).masked for f in doc_parts(conn)}
    labels: dict[str, list] = {}
    for f, text in masked.items():
        for m in _ANY_LABEL.finditer(text):
            labels.setdefault("".join(m.group(1).split()), []).append([f, m.start()])
    rows += [("label", label, json.dumps(places)) for label, places in labels.items()]
    captions = current_units(conn, "caption")
    for u in (u for kind in _FLOATS for u in current_units(conn, kind)):
        text, held = masked[u["file"]], next((c for c in captions if c["file"] == u["file"]
                                              and u["start_off"] <= c["start_off"] < u["end_off"]), u)
        # a caption, or its text, can come from a file of its own
        inner, lost = _included(read, tree, u["file"], text[held["start_off"]:held["end_off"]])
        rows.append(("caption", u["id"], "\n".join([normalize(text[held["start_off"]:held["end_off"]]) if held is not u else "", *inner]).strip()))
        rows += [("lost caption", u["id"], " ".join(lost))] if lost else []
    with conn:
        conn.execute("DELETE FROM evidence_values WHERE kind != 'sheet'")
        conn.executemany("INSERT INTO evidence_values(kind, name, value) VALUES(?,?,?)", rows)
        e, known = Evidence(conn), dict(conn.execute("SELECT unit_id, digest FROM unit_content"))
        for uid, u in e.units.items():
            tex = u["title"] or "" if u["kind"] == "section" else lf(read(u["file"])[u["start_off"]:u["end_off"]])
            digest = exact_digest(json.dumps([tex, e.evidence(uid, tex)], sort_keys=True))
            if known.get(uid) != digest and uid in known and same_commit:   # read in another way, not changed
                conn.execute("UPDATE unit_content SET digest=? WHERE unit_id=?", (digest, uid))
            elif known.get(uid) != digest:   # the first digest of a unit says nothing about a change
                conn.execute("INSERT OR REPLACE INTO unit_content(unit_id, digest, snapshot_id) VALUES(?,?,?)",
                             (uid, digest, snap["id"] if uid in known else None))
        conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (EVIDENCE_KEY, want))


# ---------------------------------------------------------------- the evidence of a unit

class Evidence:
    """What the units of the current snapshot can point to, read once.

    A dependency has a name and a digest of its content: `macro \\name`, `caption <label>`, `equation <label>`,
    and `sheet <entry>` or `sheet <file name>`. A caption, an equation or a macro that uses number macros
    changes with them. What has no single content now is in `problems`."""

    def __init__(self, conn: sqlite3.Connection):
        rows: dict[str, dict[str, str]] = {}
        for r in conn.execute("SELECT * FROM evidence_values"):
            rows.setdefault(r["kind"], {})[r["name"]] = r["value"]
        kind = lambda k: rows.get(k, {})
        self.sheets = {n: json.loads(v) for n, v in kind("sheet").items()}
        si = {*kind("macro si"), *kind("untracked si")}   # what the SI defines itself hides the definition of the main file
        both = lambda k: {"main": kind(f"{k} main"), "si": {**{n: v for n, v in kind(f"{k} main").items() if n not in si}, **kind(f"{k} si")}}
        self.macros, self.ambiguous, self.untracked = both("macro"), both("ambiguous"), both("untracked")
        self.files = doc_parts(conn)
        units = sorted(current_units(conn), key=lambda u: (self._part(u) != "main", u["ord"]))
        self.units = {u["id"]: u for u in units}
        self.by_label: dict[str, list[sqlite3.Row]] = {}
        for u in units:
            for label in unit_labels(u):
                self.by_label.setdefault(label, []).append(u)
        self.labels = kind("label")
        floats = [u for u in units if u["kind"] in _FLOATS]
        for label, places in self.labels.items():   # a label inside a float, for example of a panel
            if label not in self.by_label:
                self.by_label[label] = [u for u in floats if any(
                    u["file"] == file and u["start_off"] <= at < u["end_off"] for file, at in json.loads(places))]
        self.captions, self.lost_captions = kind("caption"), kind("lost caption")
        self.si_floats = {f"{kind.capitalize()} S{n}": u for kind in _FLOATS for n, u in enumerate(
            (u for u in units if u["kind"] == kind and self._part(u) == "si"), 1)}
        # A sheet names its section by label in its property `section`; without it, its file name does.
        first, sections, names = next(iter(self.files), None), [u for u in units if u["kind"] == "section"], {}
        for name in (lambda u: u["label"], lambda u: (u["label"] or "").removeprefix("sec:"),
                     lambda u: ("" if u["file"] == first else file_prefix(u["file"]) + "-") + u["slug"], lambda u: u["slug"]):
            for u in sections:
                names.setdefault(name(u), u["id"])
        self.sheets_of: dict[str, list[str]] = {}   # section id -> file names of its sheets, one unless it is ambiguous
        for n, v in sorted(self.sheets.items()):
            if (section := names.get(v["section"] or n)) is not None:
                self.sheets_of.setdefault(section, []).append(n)
        self.sheet_of = {section: ns[0] for section, ns in self.sheets_of.items()}

    def _part(self, u: sqlite3.Row) -> str:
        return self.files.get(u["file"], "main")

    def _targets(self, key: str, file: str) -> list[sqlite3.Row]:
        """The units a reference in `file` can point to: same file first, then the main part, then any. More than
        one when the label occurs twice in the same part of the paper."""
        if key in self.si_floats:
            return [self.si_floats[key]]
        found = sorted(self.by_label.get(key, []), key=lambda u: (u["file"] != file, self._part(u) != "main"))
        return [u for u in found if self._part(u) == self._part(found[0])]

    def _target(self, key: str, file: str) -> sqlite3.Row | None:
        return next(iter(self._targets(key, file)), None)

    def _around(self, uid: str) -> list[list[str]]:
        """File names of the sheets of each section around a unit, innermost first."""
        out, u = [], self.units.get(self.units[uid]["parent_id"])
        while u is not None:
            out += [self.sheets_of[u["id"]]] if u["id"] in self.sheets_of else []
            u = self.units.get(u["parent_id"])
        return out

    def sheets_around(self, uid: str) -> list[str]:
        """File names of the sheets of all sections around a unit, innermost first."""
        return [n for names in self._around(uid) for n in names]

    def _entries(self, uid: str, bullets: str) -> dict[str, list[str]]:
        """Entry that the `% src:` lines of the bullets name (with a panel also its figure) -> the sheets of the
        innermost section that have it."""
        ids = {i for line in _SRC.findall(bullets) for i in _ENTRY.findall(line)}
        ids |= {i[:-1] for i in ids if i[-1].isalpha()}
        around = self._around(uid)
        return {i: next((hits for names in around if (hits := [n for n in names if i in self.sheets[n]["entries"]])), [])
                for i in sorted(ids)}

    def unit_sheets(self, uid: str, bullets: str) -> dict[str, str]:
        """What a unit takes from the sheets around it: the named entries, or the whole files when the bullets
        name none."""
        entries = self._entries(uid, bullets)
        if not entries:
            return {f"sheet {n}": self.sheets[n]["digest"] for n in self.sheets_around(uid)}
        digests = {i: [self.sheets[n]["entries"][i] for n in names] for i, names in entries.items()}
        return {f"sheet {i}": d[0] if len(d) == 1 else exact_digest("\n".join(d)) if d else "" for i, d in digests.items()}

    def _names(self, tex: str, unit: sqlite3.Row) -> list[str]:
        used = anchors(tex, frozenset(self.macros[self._part(unit)]))
        out = [f"macro {k}" for k in used["project macro"]]
        mentions = [f"{'Table' if m.group(1) == 'Table' else 'Figure'} S{m.group(2)}" for m in _SI.finditer(lex(tex).masked)]
        for key in [*used["reference"], *(x for x in mentions if x in self.si_floats)]:
            target = self._target(key, unit["file"])
            if target is not None and target["kind"] in (*_FLOATS, "equation"):
                out.append(("equation " if target["kind"] == "equation" else "caption ") + key)
        return out

    def _content(self, name: str, unit: sqlite3.Row) -> tuple[str | None, dict[str, str], str]:
        """(content of a dependency of `unit` as it is now, None when it is gone; the macros this uses; its part)."""
        kind, _, key = name.partition(" ")
        if kind == "macro":
            part, body = self._part(unit), self.macros[self._part(unit)].get(key.removeprefix("\\"))
        else:
            target = self._target(key, unit["file"])
            if target is None or (kind == "equation") != (target["kind"] == "equation") or target["kind"] == "section":
                return None, {}, "main"
            part = self._part(target)
            body = normalize(lex(json.loads(target["extra"])["raw"]).masked) if kind == "equation" else self.captions.get(target["id"], "")
        macros, uses, todo = self.macros[part], {}, _USE.findall(body or "")
        while todo:
            m = todo.pop()
            if m in macros and m not in uses:
                uses[m] = macros[m]
                todo += _USE.findall(macros[m])
        return body, uses, part

    def evidence(self, uid: str, tex: str) -> dict[str, str]:
        """What `tex`, as text of a unit, points to in the paper."""
        unit, out = self.units[uid], {}
        for n in sorted(set(self._names(tex, unit))):
            body, uses, _ = self._content(n, unit)
            out[n] = exact_digest(json.dumps([body, uses], sort_keys=True)) if body is not None else ""
        return out

    def dependencies(self, uid: str, tex: str, bullets: str) -> dict[str, str]:
        # a per cent sign in the bullets is text, not the start of a LaTeX comment
        return self.evidence(uid, tex) | self.evidence(uid, bullets.replace("%", " ")) | self.unit_sheets(uid, bullets)

    def problems(self, uid: str, tex: str, bullets: str) -> tuple[list[str], list[str]]:
        """(dependencies without one certain content: `ambiguous ...` and `unresolved ...` with the places,
        macros used that are not followed) of `tex` and `bullets` as text of a unit."""
        unit, out, plain = self.units[uid], set(), bullets.replace("%", " ")
        part = self._part(unit)
        for n in {*self._names(tex, unit), *self._names(plain, unit)}:
            _, uses, where = self._content(n, unit)
            names = {*uses, n.partition(" ")[2].removeprefix("\\")} if n.startswith("macro ") else set(uses)
            out |= {f"ambiguous macro \\{m}: {self.ambiguous[where][m]}" for m in names if m in self.ambiguous[where]}
        refs = {k for t in (tex, plain) for k in anchors(t, frozenset())["reference"]}
        for key in refs:
            targets = self._targets(key, unit["file"])
            if len(targets) > 1:
                out.add(f"ambiguous label {key}: " + " and ".join(f"{t['file']}:{t['line_start']}" for t in targets))
            elif not targets and key not in self.labels and "://" not in key:   # \href reads like a reference
                out.add(f"unresolved reference {key}")
            out |= {f"unresolved caption {key}: {self.lost_captions[t['id']]}" for t in targets if t["id"] in self.lost_captions}
        for names in self._around(uid):
            if len(names) > 1:
                out.add("ambiguous sheet: " + " and ".join(f"{n}.md" for n in names) + " name the same section")
        for i, names in self._entries(uid, bullets).items():
            if not names:
                out.add(f"unresolved sheet {i}")
            out |= {f"ambiguous sheet {i}: {n}.md lines {' and '.join(map(str, self.sheets[n]['repeated'][i]))}"
                    for n in names if i in self.sheets[n].get("repeated", {})}
        untracked = frozenset(self.untracked[part])
        return sorted(out), sorted({f"macro {k}" for t in (tex, plain) for k in anchors(t, untracked)["project macro"]})


def evidence_is_current(conn: sqlite3.Connection) -> bool:
    """Whether the stored evidence was read at the commit of the current snapshot, by this version."""
    row, snap = conn.execute("SELECT value FROM meta WHERE key=?", (EVIDENCE_KEY,)).fetchone(), current_snapshot(conn)
    return row is not None and snap is not None and json.loads(row[0]) == [snap["sha"], TEXT_VERSION, EVIDENCE_FORMAT]


def unit_dependencies(conn: sqlite3.Connection, uid: str, candidate: str) -> dict[str, str]:
    """The dependencies of `candidate` as the text of a live paragraph, with those of its accepted bullets:
    {name: digest}. commands.dependency_digest makes one digest of them."""
    e = Evidence(conn)
    if uid not in e.units or e.units[uid]["kind"] not in EDITABLE_KINDS:
        raise LookupError(f"{uid} is not a live paragraph or abstract")
    if not evidence_is_current(conn):
        raise ValueError("the evidence of this version is not read yet; run a sync first")
    accepted = accepted_versions(conn).get(uid)
    return e.dependencies(uid, candidate, accepted["body"] if accepted is not None else "")


# ---------------------------------------------------------------- the state of a rendering

def rendering_states(conn: sqlite3.Connection, uids: list[str] | None = None, *, style: str | None = None,
                     style_digest: str | None = None, edit_id: str | None = None) -> dict[str, dict]:
    """Unit id -> the state of its prose, for every live paragraph and abstract in reading order, or for `uids`:

    state        missing (no rendering), current, stale (an input changed), manual (the author changed the prose)
    reasons      see STALE and BLOCKING; a manual rendering lists its stale inputs too
    replaceable  the one permission to replace the prose: `refused` is empty
    refused      why not: bullets-not-accepted, split, what is in BLOCKING, evidence-not-read, and `problems`
    accepted     yes, no, stale or split, see store.acceptances; `bullet_version` is the newest accepted version
    changed      names of the dependencies that changed, came or went
    problems     dependencies that are ambiguous or unresolved, with the places
    untracked    macros of the text and the bullets whose content is not followed; for the reviewer, no refusal
    rendering    the record the prose comes from: the newest one whose edit is applied, or None

    The text that is protected is the candidate of the record, or without a record the text the bullets were
    accepted for. `style` and `style_digest` are the requested style. `edit_id` is the pending edit a build is
    about to apply: it does not count as an open edit when it started from the present text of the unit, and
    `problems` are those of its text. A conflict always counts.

    `author-edit` refuses until the author accepts the same bullets again for the present text. New bullets do not
    lift it: who accepts them says nothing about the correction in the prose."""
    e, accepted, said, fresh = Evidence(conn), accepted_versions(conn), acceptances(conn), evidence_is_current(conn)
    bullets = dict(conn.execute("SELECT unit_id, body FROM bullets"))
    raws = dict(conn.execute("SELECT unit_id, raw FROM unit_raw"))
    open_edits = {r["unit_id"]: r for r in conn.execute("SELECT * FROM edits WHERE status IN ('pending', 'conflict')")}
    records = applied_renderings(conn)
    out = {}
    for uid, u in e.units.items():
        if u["kind"] not in EDITABLE_KINDS or uids is not None and uid not in uids:
            continue
        body, last, record, edit = bullets.get(uid) or "", accepted.get(uid), records.get(uid), open_edits.get(uid)
        raw, reasons, changed = raws.get(uid, ""), [], []
        protected = last["source"] if last is not None else None
        if record is not None:
            protected = record["candidate_digest"]
            if {exact_digest(body), last["digest"]} != {record["bullet_digest"]}:
                reasons.append("bullets-changed")
            old, now = json.loads(record["dependencies"]), e.dependencies(uid, record["new_tex"], record["bullet_body"])
            changed = sorted((k for k in {*old, *now} if old.get(k) != now.get(k)), key=lambda k: (k.startswith("sheet "), k))
            sheets = [k.startswith("sheet ") for k in changed]
            reasons += ["evidence-changed"] * (False in sheets) + ["sheet-changed"] * (True in sheets)
            if style not in (None, record["style"]) or style_digest not in (None, record["style_digest"]):
                reasons.append("style-changed")
            reasons += ["evidence-not-read"] * (not fresh)
        if last is not None and protected is None:
            reasons.append("no-baseline")   # accepted before the text was recorded with it
        elif last is not None and raw_hash(raw.strip()) != protected:
            reasons.append("author-edit")
        free = last is not None and released(last, record, raw_hash(raw.strip()))
        own = edit is not None and edit["id"] == edit_id and edit["status"] == "pending" and edit["base_hash"] == raw_hash(raw)
        if edit is not None and not own:
            reasons.append("conflict" if edit["status"] == "conflict" else "pending-edit")
        problems, untracked = e.problems(uid, edit["new_tex"] if own else raw, last["body"] if last is not None else body)
        state = ("missing" if record is None else "manual" if "author-edit" in reasons
                 else "stale" if set(reasons) & set(STALE) else "current")
        yes = said.get(uid, "no")
        refused = [*([] if yes == "yes" else ["split" if yes == "split" else "bullets-not-accepted"]),
                   *(r for r in reasons if r in BLOCKING and not (r == "author-edit" and free)), *([] if fresh and uid in raws else ["evidence-not-read"]), *problems]
        if edit_id is not None and not own:
            refused.append(f"{edit_id} is not a pending edit of the present text")
        out[uid] = {"unit": uid, "state": state, "reasons": reasons, "replaceable": not refused, "refused": refused,
                    "accepted": yes, "bullet_version": last["version"] if last is not None else None, "changed": changed,
                    "problems": problems, "untracked": untracked,
                    "rendering": {k: record[k] for k in record.keys()
                                  if k not in ("unit_id", "dependencies", "new_tex", "bullet_digest", "bullet_body")}
                    if record is not None else None}
    return out


def rendering_state(conn: sqlite3.Connection, uid: str, **asked) -> dict:
    """The state of one unit; the arguments are those of rendering_states."""
    states = rendering_states(conn, [uid], **asked)
    if uid not in states:
        raise LookupError(f"{uid} is not a live paragraph or abstract")
    return states[uid]
