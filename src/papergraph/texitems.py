"""Inline items of a parsed LaTeX file: refs, todos, dormant comment blocks and bib keys.

Refs and live todos are read from the comment-masked text; dormant and plain todos from comment
text. Only the document body is considered, so preamble banners never become dormant blocks.
"""
from __future__ import annotations

import posixpath
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from papergraph.texlex import CITE_NAME, Comment, Span, line_of
from papergraph.texparse import ParsedDoc


@dataclass(frozen=True)
class Ref:
    kind: str  # ref | cite | si
    target: str
    offset: int
    line: int
    block: int | None  # index into ParsedDoc.blocks


@dataclass(frozen=True)
class Todo:
    state: str  # live | dormant | plain
    macro: str  # 'todo' | 'TODO' | '%'
    text: str
    line: int
    section: int | None
    pg_id: str | None


@dataclass(frozen=True)
class Dormant:
    span: Span
    line_start: int
    line_end: int
    section: int | None
    text: str
    headings: list[str]
    labels: list[str]


_REF = re.compile(r"\\(ref|cref|Cref|eqref|autoref|pageref|" + CITE_NAME + r")\*?\s*(?:\[[^\]]*\]\s*){0,2}\{([^{}]*)\}")
_KEY_NOISE = re.compile(r"\[[^\]]*\]|\*")
_SI = re.compile(r"\b(Figure|Fig\.|Table)[~\s]?S(\d+)")
_TODO = re.compile(r"\\(todo|TODO)\s*(?:\[[^\]]*\])?\s*\{")
_PLAIN_TODO = re.compile(r"^\s*TODO:?\s*(.+)")
_PG_ID = re.compile(r"PG-[0-9A-Za-z]{4}\b")
_NEWCOMMAND = re.compile(r"\\(?:re)?newcommand")
_HEADING = re.compile(r"\\(?:sub){0,2}section\*?\s*\{([^{}]*)\}")
_LABEL = re.compile(r"\\label\s*\{([^{}]*)\}")
_BANNER = re.compile(r"^[\s%\W_]*$")
_THREE_WORDS = re.compile(r"[A-Za-z]+(?:\s+[A-Za-z]+){2}")
_BIB_KEY = re.compile(r"@\s*([A-Za-z]+)\s*\{\s*([^,\s{}]+)\s*,")
_BIB_SKIP = {"comment", "string", "preamble"}
_BIB_CMD = re.compile(r"\\(?:bibliography|addbibresource|addglobalbib)\s*(?:\[[^\]]*\])?\s*\{([^{}]*)\}")
_BIBITEM = re.compile(r"\\bibitem\s*(?:\[[^\]]*\])?\s*\{([^{}]*)\}")
_BIBITEM_END = re.compile(r"\\bibitem\b|\\end\s*\{thebibliography\}")


def _body_comments(doc: ParsedDoc) -> list[Comment]:
    b = doc.body
    return [c for c in doc.lex.comments if b.start <= c.span.start < b.end]


def _section_at(doc: ParsedDoc, offset: int) -> int | None:
    found = None
    for i, s in enumerate(doc.sections):
        if s.span.start <= offset < s.span.end:
            found = i
    return found


def _block_at(doc: ParsedDoc, offset: int) -> int | None:
    for i, b in enumerate(doc.blocks):
        if b.span.start <= offset < b.span.end:
            return i
    return None


def extract_refs(doc: ParsedDoc) -> list[Ref]:
    lx, body = doc.lex, doc.body
    out: list[Ref] = []
    for m in _REF.finditer(lx.masked, body.start, body.end):
        kind = "cite" if "cite" in m.group(1).lower() else "ref"
        for key in m.group(2).split(","):
            key = "".join(_KEY_NOISE.sub("", key).split())   # natbib/mcite: *key, [note]key
            if key:
                out.append(Ref(kind, key, m.start(), line_of(lx, m.start()), _block_at(doc, m.start())))
    for m in _SI.finditer(lx.masked, body.start, body.end):
        name = "Table" if m.group(1) == "Table" else "Figure"
        out.append(Ref("si", f"{name} S{m.group(2)}", m.start(), line_of(lx, m.start()), _block_at(doc, m.start())))
    out.sort(key=lambda r: r.offset)
    return out


def _arg(text: str, open_at: int) -> str | None:
    """Text inside the brace group opening at ``open_at``, or None when it never closes."""
    depth = 0
    i = open_at
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[open_at + 1:i]
        i += 1
    return None


def _todo_macros(text: str, lo: int = 0, hi: int | None = None):
    """(macro, argument text, offset) for each \\todo/\\TODO in text[lo:hi]."""
    for m in _TODO.finditer(text, lo, len(text) if hi is None else hi):
        arg = _arg(text, m.end() - 1)
        if arg is not None:
            yield m.group(1), " ".join(arg.split()), m.start()


def _pg_id(text: str) -> str | None:
    m = _PG_ID.match(text)
    return m.group(0) if m else None


def extract_todos(doc: ParsedDoc) -> list[Todo]:
    lx, body = doc.lex, doc.body
    out: list[tuple[int, Todo]] = []
    for macro, text, off in _todo_macros(lx.masked, body.start, body.end):
        ls = lx.line_starts[line_of(lx, off) - 1]
        if _NEWCOMMAND.search(lx.masked, ls, off):
            continue
        out.append((off, Todo("live", macro, text, line_of(lx, off), _section_at(doc, off), _pg_id(text))))
    for c in _body_comments(doc):
        found = False
        for macro, text, _ in _todo_macros(c.text):
            found = True
            out.append((c.span.start, Todo("dormant", macro, text, c.line, _section_at(doc, c.span.start), _pg_id(text))))
        pm = None if found else _PLAIN_TODO.match(c.text)
        if pm:
            text = pm.group(1).strip()
            out.append((c.span.start, Todo("plain", "%", text, c.line, _section_at(doc, c.span.start), _pg_id(text))))
    out.sort(key=lambda t: t[0])
    return [t for _, t in out]


def extract_dormant(doc: ParsedDoc) -> list[Dormant]:
    runs: list[list[Comment]] = []
    cur: list[Comment] = []
    last_seen = 0  # last line of the open run, banner lines included
    for c in _body_comments(doc):
        if not c.full_line:
            cur = []  # a trailing comment ends the run
        elif cur and c.line != last_seen + 1:
            cur = []  # a non-comment line ended it
        if not c.full_line:
            continue
        if _BANNER.match(c.text):
            if cur:
                last_seen = c.line  # skipped: the run goes on across it
            continue
        if not cur:
            cur = [c]
            runs.append(cur)
        else:
            cur.append(c)
        last_seen = c.line
    out: list[Dormant] = []
    for run in runs:
        lines = [c.text[1:] if c.text.startswith(" ") else c.text for c in run]
        text = "\n".join(lines)
        if len(run) < 2 or not (_THREE_WORDS.search(text) or "\\" in text):
            continue
        span = Span(run[0].span.start, run[-1].span.end)
        out.append(Dormant(span, run[0].line, run[-1].line, _section_at(doc, span.start), text,
                           [h.strip() for h in _HEADING.findall(text)],
                           [x.strip() for x in _LABEL.findall(text)]))
    return out


def parse_bib_keys(bib: str) -> set[str]:
    return {m.group(2) for m in _BIB_KEY.finditer(bib) if m.group(1).lower() not in _BIB_SKIP}


def bib_files(docs: Sequence[ParsedDoc], tree: Collection[str]) -> list[str]:
    """The .bib files of the paper: those named by \\bibliography{a,b} or \\addbibresource{x.bib} in any
    file (preamble included), relative to the project root or the naming file; else every .bib in the tree."""
    out: list[str] = []
    for d in docs:
        for m in _BIB_CMD.finditer(d.lex.masked):
            for name in m.group(1).split(","):
                name = name.strip()
                if not name:
                    continue
                if not name.endswith(".bib"):
                    name += ".bib"
                for base in ("", posixpath.dirname(d.file)):
                    path = posixpath.normpath(posixpath.join(base, name))
                    if path in tree:
                        out.append(path)
                        break
    return list(dict.fromkeys(out)) or sorted(p for p in tree if p.endswith(".bib"))


def bib_items(doc: ParsedDoc) -> dict[str, str]:
    """Key -> LaTeX text of each \\bibitem of an inline thebibliography."""
    m = doc.lex.masked
    out: dict[str, str] = {}
    for bm in _BIBITEM.finditer(m, doc.body.start, doc.body.end):
        key = "".join(bm.group(1).split())
        end = _BIBITEM_END.search(m, bm.end(), doc.body.end)
        if key:
            out.setdefault(key, m[bm.end():end.start() if end else doc.body.end].strip())
    return out
