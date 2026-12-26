"""`papergraph prepare`: give every intended paragraph of a bullet draft its own block, once and reversibly.

A draft marks the start of each paragraph with the comment line `% --- paragraph ---`, which a line
`% job: ...` can follow; the two stay together. The parser cuts paragraphs at blank lines, so several markers inside one itemize are one unit. This module closes and
reopens the list at each marker, with a blank line between, and moves the first marker in front of its
list. Nothing else changes: no bullet moves, and a paragraph of lists around an equation is one block
already. The replacements are kept in a mapping file, so `--undo` restores the exact bytes, in the clone
and on the branch they were made in. A marker whose paragraph is not one block afterwards, or does not hold
the bullets that follow the marker, is ambiguous: the tool then writes nothing. The ids of the parts are
announced to the store by their places in the new file (table prepared_files), which wait for exactly this file.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from papergraph.build import Refused, _check_clone, _check_in_step, _Run
from papergraph.config import Config, PaperConfig
from papergraph.db import connect
from papergraph.gitmirror import Mirror, WorkClone
from papergraph.guards import PARAGRAPH_MARKER, balance_errors
from papergraph.store import unit_raw
from papergraph.sync import paper_lock
from papergraph.texlex import Span, brace_errors, line_of
from papergraph.texparse import Block, ParsedDoc, parse_project, parse_tex, section_at

_JOB = re.compile(r"\s*job:.*")   # what the paragraph is for, on the line after the marker
_ENV = re.compile(r"\\(begin|end)\s*\{([^{}]*)\}")
_GROUP = re.compile(r"\\(?:(begin|b)|end|e)group(?![A-Za-z])")
_LIST = "itemize"   # the only list that can be closed and reopened without a change in the PDF (no counter)
_LIST_BEGIN = re.compile(r"\\begin\s*\{" + _LIST + r"\}(?:\s*\[[^\]]*\])?")
_ITEM = re.compile(r"\\item(?![A-Za-z])")
_CLAIM = re.compile(r"\\item\s*\\textbf\s*\{Claim:?\}")
_ORDINAL = re.compile(r"\b(first|second|third|fourth|fifth) paragraph\b", re.I)
_ORDINALS = ("first", "second", "third", "fourth", "fifth")


@dataclass(frozen=True)
class Edit:
    start: int   # character offsets in the original
    end: int
    new: str


@dataclass(frozen=True)
class Region:
    """The source from a marker, or from a heading without one, to the next marker or heading."""
    span: Span
    marker: bool
    section: int | None
    bullets: int
    key: tuple[str, int]   # what opens it: ("marker", n), ("heading", n) or ("start", 0)


@dataclass
class FilePlan:
    before: ParsedDoc
    after: ParsedDoc
    edits: list[Edit]
    problems: list[tuple[int, str]] = field(default_factory=list)   # (line in the original, reason)


# ---------------------------------------------------------------- structure of one file

def _line(m: str, offset: int) -> Span:
    """The line that holds offset, line end included."""
    end = m.find("\n", offset)
    return Span(m.rfind("\n", 0, offset) + 1, len(m) if end < 0 else end + 1)


def _markers(doc: ParsedDoc) -> list[int]:
    return [c.span.start for c in doc.lex.comments
            if c.full_line and PARAGRAPH_MARKER.fullmatch(c.text) and doc.body.start <= c.span.start < doc.body.end]


def regions(doc: ParsedDoc) -> list[Region]:
    keys = {doc.body.start: ("start", 0), **{s.span.start: ("heading", i) for i, s in enumerate(doc.sections)},
            **{at: ("marker", i) for i, at in enumerate(_markers(doc))}}
    cuts = sorted(keys)
    return [Region(Span(a, b), keys[a][0] == "marker", section_at(doc, a), len(_items(doc, Span(a, b))), keys[a])
            for a, b in zip(cuts, [*cuts[1:], doc.body.end])]


def _items(doc: ParsedDoc, span: Span) -> list[int]:
    return [i.start() for i in _ITEM.finditer(doc.lex.masked, span.start, span.end)]


def _pairs(plan: FilePlan) -> list[tuple[Region, Region | None]]:
    """Each region of the original with the one that the same marker or heading opens in the new source. Only
    the text before the first of them can vanish, when the first marker moves to the start of the file."""
    old, new = regions(plan.before), {r.key: r for r in regions(plan.after)}
    if {r.key for r in old} - {("start", 0)} != set(new) - {("start", 0)}:
        raise Refused(f"{plan.before.file}: the split would add or lose a marker or a heading; nothing was written")
    return [(r, new.get(r.key)) for r in old]


def _blocks(doc: ParsedDoc, span: Span) -> list[Block]:
    """The paragraph blocks that start in span."""
    return [b for b in doc.blocks if b.kind == "paragraph" and span.start <= b.span.start < span.end]


def _loose(doc: ParsedDoc, region: Region) -> list[int]:
    """The bullets of a region outside the paragraph of its marker; without a marker, all of them."""
    own = _blocks(doc, region.span)[:1] if region.marker else []
    return [i for i in _items(doc, region.span) if not any(b.span.start <= i < b.span.end for b in own)]


def _head_end(doc: ParsedDoc, at: int) -> int:
    """End of the marker line at `at`, or of the job line after it."""
    end = _line(doc.lex.masked, at).end
    job = any(c.full_line and end <= c.span.start < _line(doc.lex.masked, end).end and _JOB.fullmatch(c.text)
              for c in doc.lex.comments)
    return _line(doc.lex.masked, end).end if job else end


def text_span(doc: ParsedDoc, region: Region) -> Span | None:
    """The text of a paragraph: from its first character after the marker to the end of its block or to the
    next marker. After the preparation this is the span of the unit."""
    m, r = doc.lex.masked, region.span
    b = next((b for b in doc.blocks if b.kind == "paragraph" and b.span.end > r.start and b.span.start < r.end), None)
    if b is None:
        return None
    lo, hi = max(b.span.start, r.start), min(b.span.end, r.end)
    text = m[lo:hi]
    return Span(lo + len(text) - len(text.lstrip()), lo + len(text.rstrip())) if text.strip() else None


def _open_envs(m: str, lo: int, hi: int) -> list[re.Match[str]]:
    """The \\begin of each environment that is open at hi, outermost first."""
    stack: list[re.Match[str]] = []
    for e in _ENV.finditer(m, lo, hi):
        if e.group(1) == "begin":
            stack.append(e)
        elif stack and stack[-1].group(2) == e.group(2):
            stack.pop()
    return stack


def _in_group(m: str, lo: int, at: int) -> bool:
    """Whether a brace group or a \\begingroup that opens after lo is still open at `at`."""
    depth = 0
    for g in _GROUP.finditer(m, lo, at):
        depth = max(0, depth + (1 if g.group(1) else -1))
    return depth > 0 or any(what == "unclosed-open" for _, what in brace_errors(m, Span(lo, at)))


# ---------------------------------------------------------------- the plan

def plan_file(doc: ParsedDoc, abstract_macro: str | None = None) -> FilePlan:
    src, m = doc.lex.source, doc.lex.masked
    nl = "\r\n" if src.count("\r\n") * 2 > src.count("\n") else "\n"
    edits: list[Edit] = []
    problems: list[tuple[int, str]] = []
    for r in (r for r in regions(doc) if r.marker):
        at, row = r.span.start, _line(m, r.span.start)
        line, end = line_of(doc.lex, at), _head_end(doc, at)
        head = nl.join(x.strip() for x in src[at:end].splitlines())
        envs = _open_envs(m, doc.body.start, at)
        inside = next((b for b in doc.blocks if b.span.start < at < b.span.end), None)
        if (inside or envs) and _in_group(m, doc.body.start, at):
            problems.append((line, "the marker stands inside a brace group that is still open"))
            continue
        if not envs:
            if inside:   # follows the paragraph before it without a blank line
                edits.append(Edit(row.start, row.start, nl))
            continue
        if len(envs) > 1 or envs[0].group(2) != _LIST:
            problems.append((line, "the marker stands inside " + " > ".join(e.group(2) for e in envs)
                             + f"; only an outermost {_LIST} can be split"))
            continue
        if not _ITEM.match(m[end:r.span.end].lstrip()):
            problems.append((line, "no \\item follows the marker"))
            continue
        begin = _LIST_BEGIN.match(m, envs[0].start())
        opening = src[begin.start():begin.end()]
        indent = src[_line(m, begin.start()).start:begin.start()]
        indent = indent if not indent.strip() else ""
        if _ITEM.search(m, begin.end(), at):
            edits.append(Edit(row.start, end, f"{indent}\\end{{{_LIST}}}{nl}{nl}{indent}{head}{nl}{indent}{opening}{nl}"))
        elif m[begin.end():at].strip():
            problems.append((line, f"other text stands between \\begin{{{_LIST}}} and the marker"))
        else:   # the first marker of the list goes in front of it, with the comments above it
            gap = nl if inside and inside.span.start < begin.start() else ""
            comments = src[begin.end():row.start].lstrip()
            edits.append(Edit(begin.start(), end, f"{gap}{comments}{head}{nl}{indent}{opening}{nl}"))
    after = parse_tex(apply_edits(src, edits), doc.file, abstract_macro, included=bool(doc.order))
    plan = FilePlan(doc, after, edits, problems)
    _check(plan)
    return plan


def apply_edits(src: str, edits: list[Edit]) -> str:
    for e in reversed(edits):
        src = src[:e.start] + e.new + src[e.end:]
    return src


def _origins(plan: FilePlan) -> list[tuple[Block, list[Block]]]:
    """Each paragraph block of the original with the blocks it becomes, in order."""
    out, after = [], _blocks(plan.after, plan.after.body)
    grown = lambda edits: sum(len(e.new) - (e.end - e.start) for e in edits)
    for b in _blocks(plan.before, plan.before.body):
        lo = b.span.start + grown(e for e in plan.edits if e.end <= b.span.start)
        hi = b.span.end + grown(e for e in plan.edits if e.start < b.span.end)
        out.append((b, [n for n in after if n.span.start < hi and lo < n.span.end]))
    return out


def _check(plan: FilePlan) -> None:
    """Every marker owns exactly one block of the new source with all its bullets, every bullet has a marker,
    and each part of a split paragraph is balanced on its own."""
    known = {line for line, _ in plan.problems}
    cut = {n.span for _, parts in _origins(plan) if len(parts) > 1 for n in parts}
    for old, new in _pairs(plan):
        line = line_of(plan.before.lex, old.span.start)
        if line in known or new is None:
            continue
        blocks = _blocks(plan.after, new.span)
        if not new.marker:
            if loose := _items(plan.before, old.span):
                plan.problems.append((line_of(plan.before.lex, loose[0]), "bullets stand before the first marker of their section, "
                                      "so they belong to no paragraph"))
        elif len(blocks) != 1:
            rest = ", ".join(str(line_of(plan.before.lex, b.span.start)) for b in _blocks(plan.before, old.span)[1:])
            plan.problems.append((line, f"the marker owns {len(blocks)} blocks, not one"
                                  + (f" (others at line {rest})" if rest else "")))
        elif old.bullets != new.bullets:
            plan.problems.append((line, f"the marker has {old.bullets} bullets, but {new.bullets} after the split"))
        else:
            if blocks[0].span in cut and balance_errors(plan.after.lex.source[blocks[0].span.start:blocks[0].span.end]):
                plan.problems.append((line, "the paragraph of the marker opens or closes a group of its neighbour"))
            loose = set(_loose(plan.after, new))
            plan.problems += [(line_of(plan.before.lex, i),
                               f"the bullet follows the marker at line {line}, but is not in its paragraph")
                              for i, n in zip(_items(plan.before, old.span), _items(plan.after, new.span)) if n in loose]
    plan.problems.sort()


def _plans(paper: PaperConfig, root: Path) -> list[FilePlan]:
    """A plan for every file of the paper that has a marker, in reading order."""
    tree = {p.relative_to(root).as_posix() for p in root.rglob("*.tex")}
    read = lambda f: (root / f).read_bytes().decode("utf-8")
    docs = parse_project(read, tree, paper.main, paper.si, abstract_macro=paper.abstract_macro)
    return [plan_file(d, paper.abstract_macro) for d in docs if _markers(d)]


# ---------------------------------------------------------------- report

def _comments_near(doc: ParsedDoc, line: int, step: int) -> str:
    """The full-line comments directly above (step -1) or below (1) a line, past a \\begin of the list."""
    comments = {c.line: c.text.strip() for c in doc.lex.comments if c.full_line}
    out = []
    while True:
        line += step
        if line in comments and _JOB.fullmatch(comments[line]):
            continue
        if line in comments and not PARAGRAPH_MARKER.fullmatch(comments[line]):
            out.append(comments[line])
        elif not (0 < line <= len(doc.lex.line_starts)
                  and _LIST_BEGIN.fullmatch(doc.lex.masked[_span(doc, line)].strip())):
            return " ".join(out[::step])


def _span(doc: ParsedDoc, line: int) -> slice:
    r = _line(doc.lex.masked, doc.lex.line_starts[line - 1])
    return slice(r.start, r.end)


def claims(doc: ParsedDoc, numbers: dict[int, int]) -> list[tuple[int, int | None, int | None, str]]:
    """(line, marker whose block holds it, marker it belongs to, comment that says so) of each `Claim:` bullet.
    `numbers` maps marker offsets to marker numbers. A further block under the same marker has none.
    The owner is None when no comment can be resolved. For the report only: no decision rests on the label."""
    regs, out = regions(doc), []
    for c in _CLAIM.finditer(doc.lex.masked, doc.body.start, doc.body.end):
        here = next(r for r in regs if r.span.start <= c.start() < r.span.end)
        alone = any(b.span.start <= c.start() < b.span.end for b in _blocks(doc, here.span)[1:])
        own = None if alone else numbers.get(here.span.start)
        line = line_of(doc.lex, c.start())
        said = _comments_near(doc, line, -1)
        said = said if "claim" in said.lower() else ""
        group = [r.span.start for r in regs if r.marker and r.section == here.section]
        heads = [s for s in group if "claim" in _comments_near(doc, line_of(doc.lex, s), 1).lower()]
        word = _ORDINAL.search(said)
        nth = _ORDINALS.index(word.group(1).lower()) if word else len(group)
        owner = numbers[heads[0]] if heads else numbers[group[nth]] if nth < len(group) else None if said else own
        out.append((line, own, owner, said))
    return out


def _table(head: str, rows: list[str]) -> list[str]:
    return [head, "|" + "---|" * (head.count("|") - 1), *rows, ""]


def report_lines(plans: list[FilePlan], units: dict[int, str | None]) -> list[str]:
    """The report as Markdown tables; every line number is one of the source before the preparation."""
    sections, groups, claimed, other, n = [], [], [], [], 0
    totals = [0, 0, 0, 0]
    unmarked = 0
    for p in plans:
        a, b, file = p.before, p.after, p.before.file
        numbers: dict[int, int] = {}
        rows: dict[int | None, list[int]] = {}
        for old, new in _pairs(p):
            row = rows.setdefault(old.section, [0, 0, 0, 0])
            add = [int(old.marker), old.bullets, len(_blocks(a, old.span)), len(_blocks(b, new.span)) if new else 0]
            rows[old.section] = [x + y for x, y in zip(row, add)]
            loose = len(_loose(b, new)) if new else 0
            unmarked += loose
            line = line_of(a.lex, old.span.start)
            if old.marker:
                n += 1
                numbers[old.span.start] = n
                was, now = text_span(a, old), text_span(b, new)
                show = lambda d, s: "none" if s is None else "{}-{}".format(*_bytes(d.lex.source, s))
                groups.append(f"| {n} | {file}:{line} | {old.bullets - loose} | {show(a, was)} | {show(b, now)} "
                              f"| {units.get(n) or 'after sync'} |")
        for si, row in rows.items():
            if any(row):
                title = a.sections[si].title if si is not None else "(before the first heading)"
                sections.append(f"| {file} | {title} | " + " | ".join(map(str, row)) + " |")
                totals = [x + y for x, y in zip(totals, row)]
        for line, own, owner, said in claims(a, numbers):
            if owner != own or owner is None:
                claimed.append(f"| {file}:{line} | {own or 'none (a unit of its own)'} | {owner or 'not resolved'} | {said or 'comment at the owner'} |")
        other += [f"| {file}:{line} | {what} |" for line, what in _not_convertible(a)]
    sections.append("| total | | " + " | ".join(map(str, totals)) + " |")
    problems = [f"| {p.before.file}:{line} | {what} |" for p in plans for line, what in p.problems]
    out = _table("| file | section | markers | bullets | units before | units after |", sections)
    out += [f"{totals[0]} markers, {totals[1]} bullets, {totals[1] - unmarked} of them in the paragraph of a marker, "
            f"{unmarked} outside of one", ""]
    out += _table("| marker | place | bullets | bytes before | bytes after | unit |", groups)
    out += ["Claims that belong to another paragraph (not moved):", "",
            *_table("| place | in the block of marker | belongs to marker | comment |", claimed)]
    out += ["No paragraph to convert:", "", *_table("| place | what |", other)]
    return out + [f"Ambiguous markers: {len(problems) or 'none'}", "", *(_table("| place | reason |", problems) if problems else [])]


def _not_convertible(doc: ParsedDoc) -> list[tuple[int, str]]:
    """Units without a bullet or a marker, and runs of lines that are no unit (an include, comments)."""
    m, src, out = doc.lex.masked, doc.lex.source, []
    marked = [r.span for r in regions(doc) if r.marker]
    for b in doc.blocks:
        if b.kind == "paragraph" and not _ITEM.search(m, b.span.start, b.span.end) \
                and not any(s.start <= b.span.start < s.end for s in marked):
            out.append((b.line_start, "unit without marker and bullets: `" + " ".join(src[b.span.start:b.span.end].split())[:60] + "`"))
    taken = [b.span for b in doc.blocks] + [f.span for f in doc.floats]
    for run in re.finditer(r"(?:[^\n]*\S[^\n]*(?:\n|\Z))+", src[:doc.body.end]):
        lo, hi = run.span()
        if lo < doc.body.start or any(s.start < hi and lo < s.end for s in taken):
            continue
        if any(lo <= i.span.start < hi for i in doc.includes):
            out.append((line_of(doc.lex, lo), "include only, no unit"))
        elif not m[lo:hi].strip():
            out.append((line_of(doc.lex, lo), "comment only, no unit"))
    return sorted(out)


# ---------------------------------------------------------------- mapping file, run and undo

def map_path(cfg: Config, key: str) -> Path:
    return cfg.state_dir / f"{key}.prepare.json"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _bytes(src: str, s: Span) -> list[int]:
    return [len(src[:s.start].encode("utf-8")), len(src[:s.end].encode("utf-8"))]


def _place(paper: PaperConfig, root: Path) -> dict[str, str]:
    """Where a preparation belongs; the mapping file records it."""
    return {"paper": paper.key, "clone": str(root.resolve()), "branch": paper.branch}


def _check_place(mapping: dict, paper: PaperConfig, root: Path, path: Path) -> None:
    if "id" not in mapping:
        raise Refused(f"the preparation recorded in {path} was made by an older version; restore its files with git and remove it")
    wrong = [f"{k} {mapping.get(k)}, not {v}" for k, v in _place(paper, root).items() if mapping.get(k) != v]
    if wrong:
        raise Refused(f"the preparation recorded in {path} belongs to {'; '.join(wrong)}")
    for f in {*mapping["files"], *(k["file"] for k in (*mapping["markers"], *mapping["keeps"])),
              *(r[k] for r in mapping["files"].values() for k in ("tmp", "old"))}:
        _inside(root, f)


def _inside(root: Path, file: str) -> Path:
    """The path of a file of the clone, which no link and no `..` may lead out of it."""
    parts = PurePosixPath(file).parts
    path = root.joinpath(*parts)
    if not parts or PurePosixPath(file).is_absolute() or ".." in parts \
            or any(p.is_symlink() for p in (path, *path.parents)[:len(parts)]):
        raise Refused(f"{file} is no plain path in {root} (absolute, `..` or a symbolic link)")
    return path


def _replace(root: Path, file: str, record: dict, data: bytes, expected: str) -> None:
    """Write `data` in place of the content with the digest `expected`. What stands there at that moment is moved
    aside first and compared, so a text that somebody saved meanwhile is put back and never lost. `record` is the
    entry of the file in the mapping, which names the temporary file and the one moved aside."""
    path, tmp, old = root / file, root / record["tmp"], root / record["old"]
    saved = Refused(f"{file} was saved by another program during the write; that text stands, run the command again")
    try:
        with open(tmp, "xb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        shutil.copymode(path, tmp)
        os.rename(path, old)
        try:
            if _sha(old.read_bytes()) != expected:
                raise saved
            try:
                os.link(tmp, path)   # unlike a rename, never over a file that came meanwhile
            except FileExistsError:
                raise saved from None
            if _sha(old.read_bytes()) != expected:   # written through a handle that was open before the move
                if _sha(path.read_bytes()) == _sha(data):
                    path.unlink()
                raise saved
        except BaseException:
            _put_back(path, old, {expected})
            raise
        old.unlink()
    finally:
        tmp.unlink(missing_ok=True)


def _put_back(path: Path, old: Path, known: set[str]) -> None:
    """Undo the move aside. Two texts at once are kept, unless the one aside is one that the mapping can restore."""
    try:
        os.link(old, path)
    except FileExistsError:
        if _sha(old.read_bytes()) not in known:
            raise Refused(f"{old} holds a text of {path.name} that was saved during a write, and {path.name} has another one; "
                          f"compare them, then remove {old.name}") from None
    old.unlink()


def _recover(root: Path, mapping: dict) -> None:
    """Clear up after a run that was killed during a write: only the files that the mapping names."""
    for f, r in mapping["files"].items():
        (root / r["tmp"]).unlink(missing_ok=True)
        if (root / r["old"]).exists():
            _put_back(root / f, root / r["old"], {r["before"], r["after"]})


def _mapping(plans: list[FilePlan], place: dict[str, str], base: str, keeps: list[dict]) -> dict:
    files, markers, own = {}, [], uuid.uuid4().hex[:12]
    beside = lambda file, what: PurePosixPath(file).with_name(f".pg-{what}-{own}-{PurePosixPath(file).name}").as_posix()
    for p in plans:
        src, new = p.before.lex.source, p.after.lex.source
        shift, undo = 0, []
        for e in p.edits:   # `at` is a byte offset in the new file
            old = src[e.start:e.end]
            undo.append({"at": len(src[:e.start].encode("utf-8")) + shift, "new": e.new, "old": old})
            shift += len(e.new.encode("utf-8")) - len(old.encode("utf-8"))
        files[p.before.file] = {"before": _sha(src.encode("utf-8")), "after": _sha(new.encode("utf-8")), "edits": undo,
                                "tmp": beside(p.before.file, "tmp"), "old": beside(p.before.file, "old")}
        for old, new_r in _pairs(p):
            if old.marker:
                markers.append({"marker": len(markers) + 1, "file": p.before.file,
                                "before": _bytes(src, text_span(p.before, old)),
                                "after": _bytes(new, text_span(p.after, new_r)), "unit": None})
    return {**place, "id": own, "base": base, "files": files, "markers": markers, "keeps": keeps}


def _unit_at(conn: sqlite3.Connection, file: str, data: bytes, span: list[int]) -> str | None:
    """The live paragraph that the store has at these bytes of the file, with the same text."""
    lo, hi = (len(data[:x].decode("utf-8")) for x in span)
    row = conn.execute("SELECT id FROM units WHERE file=? AND start_off=? AND end_off=? AND kind='paragraph' "
                       "AND retired_snapshot IS NULL", (file, lo, hi)).fetchone()
    return row[0] if row and unit_raw(conn, row[0]) == data[slice(*span)].decode("utf-8") else None


def _bind(cfg: Config, key: str, root: Path, mapping: dict) -> tuple[set[str], list[str]]:
    """Fill in the unit of each marker, where the store holds the prepared text. Returns the files that changed
    since, whose units are the ones found earlier, and a line for each unit that did not stay with its text."""
    data = {f: (root / f).read_bytes() for f in mapping["files"]}
    changed = {f for f, raw in data.items() if _sha(raw) != mapping["files"][f]["after"]}
    lost: list[str] = []
    if not cfg.db_path(key).is_file():
        return changed, lost
    conn = connect(cfg.db_path(key))
    try:
        for k in mapping["markers"]:
            if k["file"] not in changed:
                k["unit"] = _unit_at(conn, k["file"], data[k["file"]], k["after"])
        for k in mapping["keeps"]:
            now = None if k["file"] in changed else _unit_at(conn, k["file"], data[k["file"]], k["after"])
            if now not in (None, k["unit"]):
                line = data[k["file"]][:k["after"][0]].count(b"\n") + 1
                lost.append(f"warning: {k['file']}:{line} was to stay {k['unit']} but is {now}; look at the notes, "
                            "flags and links of both")
    finally:
        conn.close()
    return changed, lost


def _keeps(conn: sqlite3.Connection, plans: list[FilePlan]) -> list[dict]:
    """For each paragraph of the files to write: its unit, which its first part keeps, the bytes of that part, and
    the places (character offsets) of the whole in the old text and of its parts in the new one. Every paragraph has
    one, not only the split ones, so that a text that occurs twice cannot pass an id to its equal."""
    out = []
    for p in plans:
        file, src, new = p.before.file, p.before.lex.source, p.after.lex.source
        for b, parts in _origins(p):
            unit = _unit_at(conn, file, src.encode("utf-8"), _bytes(src, b.span))
            if unit is None or not parts:
                raise Refused(f"the paragraph at {file}:{b.line_start} cannot be bound to its unit in the store; "
                              "run `papergraph sync --force`")
            out.append({"unit": unit, "file": file, "after": _bytes(new, parts[0].span),
                        "whole": [b.span.start, b.span.end], "parts": [[n.span.start, n.span.end] for n in parts]})
    return out


def _announce(conn: sqlite3.Connection, mapping: dict, rows: list[tuple[str, str, str, str]]) -> list[tuple]:
    """Tell the store which unit each place of a written file holds, as (file, digest before, digest after, units):
    store._preparations uses it when exactly this file arrives. Replaces what this preparation announced earlier,
    which is returned."""
    with conn:
        mine = "FROM prepared_files WHERE prep_id=?"
        earlier = [tuple(r) for r in conn.execute(f"SELECT file, before, after, units {mine}", (mapping["id"],))]
        conn.execute(f"DELETE {mine}", (mapping["id"],))
        conn.executemany("INSERT OR REPLACE INTO prepared_files(prep_id, file, before, after, units) VALUES(?,?,?,?,?)",
                         [(mapping["id"], *r) for r in rows])
    return earlier


def _write_all(root: Path, mapping: dict, todo: list[tuple[str, bytes, bytes]]) -> None:
    """Replace the files (name, bytes now, new bytes); when one was saved by somebody else, take the others back."""
    done = []
    try:
        for f, now, new in todo:
            _replace(root, f, mapping["files"][f], new, _sha(now))
            done.append((f, now, new))
    except Refused:
        try:
            for f, now, new in reversed(done):
                _replace(root, f, mapping["files"][f], now, _sha(new))
        except Refused as e:   # not Refused: the mapping and what was announced stay
            raise RuntimeError(f"{e}; other files are written already, so run `papergraph prepare --undo` first") from None
        raise


def _inherited(cfg: Config, key: str, plans: list[FilePlan]) -> list[str]:
    """What the author attached to a whole list and its first paragraph takes over."""
    head = "Taken over by the first paragraph of a split list, needs a look by the author:"
    if not cfg.db_path(key).is_file():
        return [f"{head} unknown, the paper is not synced", ""]
    rows = []
    conn = sqlite3.connect(cfg.db_path(key).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        for p in plans:
            src = p.before.lex.source
            for b, parts in _origins(p):
                unit = _unit_at(conn, p.before.file, src.encode("utf-8"), _bytes(src, b.span)) if len(parts) > 1 else None
                for what, query in (("note", "SELECT body FROM notes WHERE owner_id=?"),
                                    ("flag", "SELECT flag FROM flags WHERE owner_id=?"),
                                    ("link from", "SELECT src || ' ' || label FROM user_links WHERE dst=?"),
                                    ("bullets", "SELECT body FROM bullets WHERE unit_id=?")) if unit else ():
                    rows += [f"| {p.before.file}:{b.line_start} | {unit} | {what} | "
                             + " ".join(text.split()).replace("|", "\\|")[:80] + " |"
                             for text, in conn.execute(query, (unit,)) if text.strip()]
    except sqlite3.OperationalError as e:   # a store of an older version
        return [f"{head} unknown, {e}", ""]
    finally:
        conn.close()
    return [head, "", *_table("| list | unit | what | text |", rows)] if rows else [f"{head} nothing", ""]


def _save(path: Path, mapping: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(mapping, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


class _AnyTree(WorkClone):
    """The work clone for the reverse step: the prepared files may be uncommitted, and each mapped file is
    compared with its recorded bytes instead."""

    def status(self) -> str:
        return ""


def _in_step(cfg: Config, paper: PaperConfig, clone: WorkClone) -> tuple[sqlite3.Connection, str]:
    """The store and the commit that clone, hub and store share, or Refused, as `build` does."""
    run = _Run(cfg, paper, None, clone, Mirror(cfg.mirror_path(paper.key)))
    _check_clone(run)
    if not cfg.db_path(paper.key).is_file():
        raise Refused(f"the paper has no store yet; run `papergraph sync --paper {paper.key}`")
    run.conn = connect(cfg.db_path(paper.key))
    try:
        return run.conn, _check_in_step(run)
    except BaseException:
        run.conn.close()
        raise


def _give_up(cfg: Config, key: str) -> list[str]:
    """The author's word that the ids of the prepared files may follow the text, see store._preparations."""
    if not cfg.db_path(key).is_file():
        raise Refused(f"the paper has no store yet; run `papergraph sync --paper {key}`")
    conn = connect(cfg.db_path(key))
    try:
        with conn:
            files = [r[0] for r in conn.execute("SELECT file FROM prepared_files ORDER BY file")]
            conn.execute("UPDATE prepared_files SET given_up=1")
    finally:
        conn.close()
    if not files:
        raise Refused("no prepared file waits for a sync")
    return [f"the ids of {', '.join(files)} will follow the text when the changed files arrive. Next: `papergraph sync --paper {key}`, "
            "then look at the ids, and assign and accept the bullets of the split paragraphs again"]


def prepare_paper(cfg: Config, key: str, *, report_only: bool = False, undo: bool = False,
                  reassign: bool = False) -> tuple[int, list[str]]:
    """(exit code, report). A second run, after the sync, fills the units into the mapping file."""
    paper, path = cfg.papers[key], map_path(cfg, key)
    root = paper.work_clone or paper.source_clone
    with paper_lock(cfg, key, wait=20.0):
        mapping = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
        if reassign:
            return 0, _give_up(cfg, key)
        if mapping and not report_only and (paper.work_clone or not undo):
            _check_place(mapping, paper, root, path)
            _recover(root, mapping)
        if undo:
            return 0, _undo(cfg, paper, path, mapping)
        plans = _plans(paper, root)
        look = _inherited(cfg, key, plans)
        if report_only:
            mine = mapping and all(mapping.get(k) == v for k, v in _place(paper, root).items())
            return 0, [*report_lines(plans, {k["marker"]: k["unit"] for k in mapping["markers"]} if mine else {}), *look]
        if any(p.problems for p in plans):
            return 1, [*report_lines(plans, {}), *look, "nothing was written: resolve the ambiguous markers in the source"]
        changed = [p for p in plans if p.edits]
        if changed:
            mapping = _write(cfg, paper, root, path, mapping, plans, changed)
        elif mapping is None:
            mapping = _mapping(plans, _place(paper, root), WorkClone(root).head(), [])
        stale, lost = _bind(cfg, key, root, mapping)
        _save(path, mapping)
        if changed:
            lines = [*report_lines(plans, {}), *look, f"prepared {len(changed)} files, mapping in {path}. Next: commit and push them to the hub, "
                      f"`papergraph sync --paper {key}`, then `papergraph prepare {key}` again for the units"]
        else:
            lines = _table("| marker | file | bytes before | bytes after | unit |", [
                "| {} | {} | {}-{} | {}-{} | {} |".format(k["marker"], k["file"], *k["before"], *k["after"], (k["unit"] or "unknown")
                                                          + (" (the file changed since)" if k["file"] in stale else ""))
                for k in mapping["markers"]])
            lines += [*lost, f"nothing to change, {sum(k['unit'] is not None for k in mapping['markers'])} of "
                      f"{len(mapping['markers'])} markers have their unit in {path}"]
        return 0, lines


def _write(cfg: Config, paper: PaperConfig, root: Path, path: Path, earlier: dict | None,
           plans: list[FilePlan], changed: list[FilePlan]) -> dict:
    """Check everything, then save the mapping and write the files; returns the mapping."""
    conn, base = _in_step(cfg, paper, WorkClone(paper.work_clone or Path()))
    try:
        if earlier and any(_sha((root / f).read_bytes()) != r["before"] for f, r in earlier["files"].items() if r["edits"]):
            raise Refused(f"an earlier preparation is recorded in {path}; take it back with --undo first")
        for p in changed:
            if _inside(root, p.before.file).read_bytes() != p.before.lex.source.encode("utf-8"):
                raise Refused(f"{p.before.file} changed while it was read; run the command again")
        mapping = _mapping(plans, _place(paper, root), base, _keeps(conn, changed))
        if earlier:
            _announce(conn, earlier, [])
        _save(path, mapping)   # first, so an interrupted run can be undone
        # the first part of a split unit keeps its id, with its marks, and the reverse step finds it again
        _announce(conn, mapping, [(f, r["before"], r["after"], json.dumps([k for k in mapping["keeps"] if k["file"] == f]))
                                  for f, r in mapping["files"].items() if r["edits"]])
        try:
            _write_all(root, mapping, [(p.before.file, *(d.lex.source.encode("utf-8") for d in (p.before, p.after))) for p in changed])
        except Refused:   # all files are as they were
            _announce(conn, mapping, [])
            path.unlink()
            raise
    finally:
        conn.close()
    return mapping


def _undo(cfg: Config, paper: PaperConfig, path: Path, mapping: dict | None) -> list[str]:
    if mapping is None:
        raise Refused(f"no preparation is recorded in {path}")
    root = paper.work_clone or Path()
    clone = _AnyTree(root)
    conn, head = _in_step(cfg, paper, clone)
    try:
        try:
            clone._git("merge-base", "--is-ancestor", mapping["base"], head)
        except RuntimeError:
            raise Refused(f"the preparation started from {mapping['base'][:7]}, which is not in the history of "
                          f"{head[:7]}") from None
        restored, back = [], []
        for f, r in mapping["files"].items():
            if not r["edits"]:
                continue
            data = now = (root / f).read_bytes() if (root / f).is_file() else b""
            if _sha(data) != r["before"]:   # else restored already
                if _sha(data) == r["after"]:
                    for e in reversed(r["edits"]):
                        data = data[:e["at"]] + e["old"].encode("utf-8") + data[e["at"] + len(e["new"].encode("utf-8")):]
                if _sha(data) != r["before"]:
                    raise Refused(f"{f} changed since the preparation; take the later changes back first "
                                  "(`papergraph build --undo` for a build)")
                restored.append((f, now, data))
            stored = clone.blob(f)
            if _sha(stored) == r["after"]:   # the store has the split units: the restored text takes their ids back
                units = [{"unit": _unit_at(conn, f, stored, k["after"]), "parts": [k["whole"]]} for k in mapping["keeps"] if k["file"] == f]
                if any(k["unit"] is None for k in units):
                    raise Refused(f"the paragraphs of {f} cannot be bound to their units in the store; run `papergraph sync --force`")
                back.append((f, r["after"], r["before"], json.dumps(units)))
        waiting = _announce(conn, mapping, back)
        try:
            _write_all(root, mapping, restored)
        except Refused:
            _announce(conn, mapping, waiting)
            raise
    finally:
        conn.close()
    path.unlink()
    return [f"restored {len(restored)} files byte for byte: {', '.join(f for f, _, _ in restored) or 'none'}"]
