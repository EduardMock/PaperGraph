"""Block structure of a LaTeX file: sections, paragraph/caption/abstract blocks, floats and labels.

Everything is found by regex scans over the comment-masked text, with brace matching only
inside short, bounded arguments, so an unbalanced brace cannot hide later structure.
Offsets are character offsets into the source, end exclusive.
"""
from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace

from papergraph.sentences import DISPLAY_ENVS, split_sentences
from papergraph.texlex import LexResult, Span, lex, line_of


@dataclass(frozen=True)
class Section:
    title: str
    label: str | None
    level: int  # 1 = \section, 2 = \subsection, 3 = \subsubsection, 4 = \paragraph, 5 = \subparagraph
    starred: bool
    span: Span  # heading start to next heading of level <= own, or body end
    line: int
    parent: int | None


@dataclass(frozen=True)
class Block:
    kind: str  # paragraph | caption | abstract
    span: Span
    line_start: int
    line_end: int
    section: int | None  # index of the innermost Section
    sentences: list[Span]
    float_index: int | None


@dataclass(frozen=True)
class Float:
    kind: str  # table for any *table* environment, else figure
    label: str | None
    span: Span
    line: int
    section: int | None
    graphics: list[str]
    src: str | None
    caption: int | None  # index into ParsedDoc.blocks


@dataclass(frozen=True)
class Equation:
    """A display-math environment that carries a \\label. It is no block: the text around it is cut
    into paragraphs as if it were not listed here."""
    labels: list[str]  # in order; an align can carry several
    span: Span
    line: int
    section: int | None


@dataclass(frozen=True)
class Include:
    command: str  # input | include | subfile | import | subimport
    target: str  # the project path it resolved to, or the raw argument when not found
    span: Span
    line: int
    found: bool = False


# A section that is open at an include point: (doc index, section index, level), outermost first.
Open = tuple[int, int, int]


@dataclass(frozen=True)
class ParsedDoc:
    file: str
    lex: LexResult
    sections: list[Section]
    blocks: list[Block]
    floats: list[Float]
    labels: dict[str, int]  # label -> offset of the \label command
    body: Span
    includes: list[Include] = field(default_factory=list)
    equations: list[Equation] = field(default_factory=list)
    # Set by parse_project for a file in a multi-file paper:
    part: str = ""  # main | si: the paper part of the file; "" = by position (first doc main, others si)
    outer: tuple[Open, ...] = ()  # sections of the including files open at the include point
    order: tuple[int, ...] = ()  # include-command offsets from the top file down to this one


_BEGIN_DOC = re.compile(r"\\begin\s*\{document\}")
_END_DOC = re.compile(r"\\end\s*\{document\}")
_HEADING = re.compile(r"\\(section|subsection|subsubsection|paragraph|subparagraph)(\*?)\s*(?:\[[^\]]*\]\s*)?\{")
_LEVEL = {"section": 1, "subsection": 2, "subsubsection": 3, "paragraph": 4, "subparagraph": 5}
_TITLE_LINES = 5  # a heading title may wrap over this many lines
_LABEL_IN_TITLE = re.compile(r"\\label\s*\{([^{}\n]*)\}")
_LABEL = re.compile(r"\\label\s*\{([^{}\n]*)\}")
_LABEL_AFTER_HEADING = re.compile(r"[ \t]*(?:\n[ \t]*)?\\label\s*\{([^{}\n]*)\}")
FLOAT_ENVS = ("figure", "table", "scheme", "chart", "graph", "algorithm", "listing", "video", "teaserfigure",
              "SCfigure", "SCtable", "wrapfigure", "wraptable", "sidewaysfigure", "sidewaystable")
_FLOAT_BEGIN = re.compile(r"\\begin\s*\{(" + "|".join(FLOAT_ENVS) + r")(\*?)\}")
# Environments whose body is not paper prose: never split into paragraphs.
SKIPPED_ENVS = ("thebibliography", "IEEEbiography", "IEEEbiographynophoto")
_SKIP_BEGIN = re.compile(r"\\begin\s*\{(" + "|".join(SKIPPED_ENVS) + r")\}")
_GRAPHICS = re.compile(r"\\includegraphics\s*(?:\[[^\]]*\])?\s*\{([^{}]*)\}")
_CAPTION = re.compile(r"\\caption\s*(?:\[[^\]]*\])?\s*\{")
_SRC = re.compile(r"\s*src:\s*(\S+)")
_COMMAND = re.compile(r"\\[A-Za-z@]+\*?|\\.")
# Display math atoms; a chunk made only of these (and \label) is not a paragraph.
_DISPLAY_ATOM = re.compile(
    r"\\begin\s*\{(" + "|".join(re.escape(e) for e in sorted(DISPLAY_ENVS)) + r")\}.*?\\end\s*\{\1\}"
    r"|\\\[.*?\\\]|\$\$.*?\$\$",
    re.S,
)
# Environments that hold displayed equations; `subequations` wraps others and has its own label.
EQUATION_ENVS = sorted(DISPLAY_ENVS | {"displaymath", "flalign", "flalign*", "alignat", "alignat*", "IEEEeqnarray",
                                       "IEEEeqnarray*", "dmath", "dmath*", "subequations"})
_EQUATION_BEGIN = re.compile(r"\\begin\s*\{(" + "|".join(re.escape(e) for e in EQUATION_ENVS) + r")\}")
# Commands that carry no prose, with the number of brace arguments they take.
_NO_PROSE = {
    "footnotetext": 1, "bibliography": 1, "bibliographystyle": 1, "label": 1, "vspace": 1, "hspace": 1,
    "thispagestyle": 1, "pagestyle": 1, "maketitle": 0, "noindent": 0, "clearpage": 0, "newpage": 0,
    "appendix": 0, "tableofcontents": 0, "centering": 0, "smallskip": 0, "medskip": 0, "bigskip": 0,
    "input": 1, "include": 1, "subfile": 1, "import": 2, "subimport": 2, "includeonly": 1,
    "printbibliography": 0, "addbibresource": 1, "nocite": 1,
    "IfFileExists": 1, "InputIfFileExists": 1,  # the file name; the two branches can hold prose
}
_INCLUDE = re.compile(
    r"\\(input|include|subfile)\s*\{([^{}\n]*)\}"
    r"|\\(import|subimport)\*?\s*\{([^{}\n]*)\}\s*\{([^{}\n]*)\}")
_ENV_MARK = re.compile(r"\\(?:begin|end)\s*\{[^{}]*\}(?:\s*\[[^\]]*\])?")  # environment names are not prose
_ARG_OPEN = re.compile(r"\s*(?:\[[^\]]*\])?\s*\{")
_NO_PROSE_CMD = re.compile(r"\\(" + "|".join(_NO_PROSE) + r")\b\*?")


def parse_tex(source: str, file: str, abstract_macro: str | None = None, included: bool = False) -> ParsedDoc:
    """Structure of one file. Text before the first heading is front matter (title, authors, the
    abstract), except in an `included` file, where it is prose of the including section, and after
    an include command in the main file, where it follows included text."""
    lx = lex(source)
    m = lx.masked
    body = _body(m)

    labels: dict[str, int] = {}
    for lm in _LABEL.finditer(m, body.start, body.end):
        labels.setdefault(lm.group(1).strip(), lm.start())

    headings = _headings(m, source, body)
    sections = _sections(lx, headings, body)

    def section_at(offset: int) -> int | None:
        found = None
        for i, s in enumerate(sections):
            if s.span.start <= offset < s.span.end:
                found = i
        return found

    def block(kind: str, span: Span, sentences: list[Span], float_index: int | None) -> Block:
        return Block(kind, span, line_of(lx, span.start), line_of(lx, max(span.start, span.end - 1)),
                     section_at(span.start), sentences, float_index)

    blocks: list[Block] = []
    raw_floats = _floats(lx, body, headings)

    if abstract_macro:
        limit = headings[0][0] if headings else body.end
        macro = re.compile(r"\\" + re.escape(abstract_macro) + r"\s*\{")
        am = macro.search(m, body.start, limit)
        if am:
            close = _match_brace(m, am.end() - 1, limit)
            inner = Span(am.end(), close if close is not None else limit)
            trimmed = _trim(m, inner)
            blocks.append(block("abstract", trimmed or inner, split_sentences(m, inner, source), None))

    else:   # the standard environment, anywhere before the first heading
        limit = headings[0][0] if headings else body.end
        am = re.compile(r"\\begin\s*\{abstract\}").search(m, body.start, limit)
        if am:
            end = re.compile(r"\\end\s*\{abstract\}").search(m, am.end(), limit)
            inner = Span(am.end(), end.start() if end else limit)
            trimmed = _trim(m, inner)
            blocks.append(block("abstract", trimmed or inner, split_sentences(m, inner, source), None))

    for fi, (*_, cap) in enumerate(raw_floats):
        if cap is not None:
            blocks.append(block("caption", cap, split_sentences(m, cap, source), fi))

    float_spans = [f[1] for f in raw_floats]
    includes = [Include(im.group(1) or im.group(3), (im.group(2) or "").strip() if im.group(1)
                        else posixpath.join(im.group(4).strip(), im.group(5).strip()),
                        Span(im.start(), im.end()), line_of(lx, im.start()))
                for im in _INCLUDE.finditer(m, body.start, body.end)]
    first = headings[0][0] if headings else body.end
    lead = body.start if included else next((i.span.end for i in includes if i.span.start < first), first)
    regions = [(lead, first)] if lead < first else []
    regions += [(content_start, headings[hi + 1][0] if hi + 1 < len(headings) else body.end)
                for hi, (_, content_start, *_) in enumerate(headings)]
    holes = float_spans + [b.span for b in blocks if b.kind == "abstract"] + _skipped(m, body)
    for lo, hi in regions:
        for seg in _subtract(Span(lo, hi), holes):
            for para in _paragraphs(source, m, seg):
                blocks.append(block("paragraph", para, split_sentences(m, para, source), None))

    blocks.sort(key=lambda b: b.span.start)
    caption_of = {b.float_index: i for i, b in enumerate(blocks) if b.kind == "caption"}
    floats = [
        Float(kind, label, fspan, line_of(lx, fspan.start), section_at(fspan.start), graphics, src,
              caption_of.get(fi))
        for fi, (kind, fspan, label, graphics, src, _) in enumerate(raw_floats)
    ]
    equations = [Equation(names, sp, line_of(lx, sp.start), section_at(sp.start))
                 for names, sp in _equations(m, body, _skipped(m, body))]
    return ParsedDoc(file, lx, sections, blocks, floats, labels, body, includes, equations)


# ---------------------------------------------------------------- multi-file papers

def _resolve_include(inc: Include, includer: str, tree: Collection[str]) -> str | None:
    """Project path of an included file: relative to the project root (as LaTeX does), else to the
    including file's folder; `.tex` is added when the name has no such suffix. \\subimport is
    relative to the including file's folder only."""
    here = posixpath.dirname(includer)
    bases = [here] if inc.command == "subimport" else ["", here]
    name = inc.target
    names = [name + ".tex", name] if not name.endswith(".tex") else [name]
    for base in dict.fromkeys(bases):
        for n in names:
            path = posixpath.normpath(posixpath.join(base, n))
            if not path.startswith(("../", "/")) and path in tree:
                return path
    return None


def with_parts(docs) -> list[ParsedDoc]:
    """Docs with their part set: docs built without parse_project count as main (the first) and SI."""
    return [d if d.part else replace(d, part="main" if i == 0 else "si") for i, d in enumerate(docs)]


def section_at(doc: ParsedDoc, offset: int) -> int | None:
    """Innermost section of doc whose span holds offset."""
    found = None
    for i, s in enumerate(doc.sections):
        if s.span.start <= offset < s.span.end:
            found = i
    return found


def open_sections(docs: list[ParsedDoc], di: int, offset: int) -> tuple[Open, ...]:
    """The sections open at offset of docs[di], across include levels, outermost first."""
    d = docs[di]
    stack = list(d.outer)
    chain, i = [], section_at(d, offset)
    while i is not None:
        chain.append(i)
        i = d.sections[i].parent
    for i in reversed(chain):
        level = d.sections[i].level
        while stack and stack[-1][2] >= level:
            stack.pop()
        stack.append((di, i, level))
    return tuple(stack)


def section_parent(docs: list[ParsedDoc], di: int, si: int) -> tuple[int, int] | None:
    """(doc, section) of the parent of section si of docs[di]; a top section of an included file
    nests under the innermost section of a lower level open at the include point."""
    d = docs[di]
    s = d.sections[si]
    if s.parent is not None:
        return di, s.parent
    for dj, sj, level in reversed(d.outer):
        if level < s.level:
            return dj, sj
    return None


def block_section(docs: list[ParsedDoc], di: int, section: int | None) -> tuple[int, int] | None:
    """(doc, section) a block or other item of docs[di] belongs to; one before the file's first
    heading belongs to the section open at the include point."""
    if section is not None:
        return di, section
    d = docs[di]
    return d.outer[-1][:2] if d.outer else None


def parse_project(read: Callable[[str], str], tree: Collection[str], main: str, si: str | None = None,
                  abstract_macro: str | None = None) -> list[ParsedDoc]:
    """Parse main and SI and every file they \\input, \\include, \\subfile or \\import, recursively, in
    reading order: main, its includes depth first, then SI and its includes. Each file is its own
    doc; a missing file is kept as an Include with found=False, a file already parsed (a cycle or a
    repeat) is not parsed again. A missing SI is skipped; a missing main raises FileNotFoundError."""
    docs: list[ParsedDoc] = []
    seen: set[str] = set()

    def visit(file: str, source: str, part: str, outer: tuple[Open, ...], order: tuple[int, ...]) -> None:
        seen.add(file)
        doc = parse_tex(source, file, abstract_macro=abstract_macro, included=bool(order))
        di = len(docs)
        incs, todo = [], []
        for inc in doc.includes:
            path = _resolve_include(inc, file, tree)
            if path is None:
                incs.append(inc)
                continue
            incs.append(replace(inc, target=path, found=True))
            todo.append((path, inc))
        docs.append(replace(doc, includes=incs, part=part, outer=outer, order=order))
        for path, inc in todo:
            if path in seen:
                continue
            try:
                text = read(path)
            except FileNotFoundError:
                continue
            visit(path, text, part, open_sections(docs, di, inc.span.start), order + (inc.span.start,))

    visit(main, read(main), "main", (), ())
    if si and si not in seen:
        try:
            text = read(si)
        except FileNotFoundError:
            text = None
        if text is not None:
            visit(si, text, "si", (), ())
    return docs


def _body(m: str) -> Span:
    b = _BEGIN_DOC.search(m)
    e = _END_DOC.search(m, b.end()) if b else None
    if b and e:
        return Span(b.end(), e.start())
    return Span(0, len(m))


def _line_end(m: str, i: int, hi: int) -> int:
    j = m.find("\n", i, hi)
    return hi if j < 0 else j


def _match_brace(m: str, open_at: int, hi: int) -> int | None:
    """Offset of the '}' closing the '{' at ``open_at``, searching before ``hi``."""
    depth = 0
    i = open_at
    while i < hi:
        c = m[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _trim(m: str, span: Span) -> Span | None:
    s, e = span.start, span.end
    while s < e and m[s].isspace():
        s += 1
    while e > s and m[e - 1].isspace():
        e -= 1
    return Span(s, e) if s < e else None


def _headings(m: str, source: str, body: Span) -> list[tuple[int, int, str, str | None, int, bool]]:
    """(start, content_start, title, label, level, starred) per heading, in order.

    The title runs to its matching brace, over a few lines at most; a \\label inside it is the
    section's label and leaves the title, as does one right after the heading."""
    out = []
    for hm in _HEADING.finditer(m, body.start, body.end):
        hi = hm.end()
        for _ in range(_TITLE_LINES):
            hi = _line_end(m, hi, body.end) + 1
        hi = min(hi, body.end)
        close = _match_brace(m, hm.end() - 1, hi)
        if close is None:
            close_at = _line_end(m, hm.end(), body.end)
            title_end, content_start = close_at, close_at
        else:
            title_end, content_start = close, close + 1
        title, label = source[hm.end():title_end], None
        lt = _LABEL_IN_TITLE.search(m, hm.end(), title_end)
        if lt:
            label = lt.group(1).strip()
            title = source[hm.end():lt.start()] + source[lt.end():title_end]
        lm = _LABEL_AFTER_HEADING.match(m, content_start, body.end)
        if lm:
            label = label or lm.group(1).strip()
            content_start = lm.end()
        out.append((hm.start(), content_start, " ".join(title.split()), label, _LEVEL[hm.group(1)],
                    hm.group(2) == "*"))
    return out


def _skipped(m: str, body: Span) -> list[Span]:
    """Spans of the non-prose environments (bibliography, biographies), to the body end when unclosed."""
    out = []
    for sm in _SKIP_BEGIN.finditer(m, body.start, body.end):
        if out and sm.start() < out[-1].end:
            continue
        em = re.compile(r"\\end\s*\{" + sm.group(1) + r"\}").search(m, sm.end(), body.end)
        out.append(Span(sm.start(), em.end() if em else body.end))
    return out


def _sections(lx: LexResult, headings, body: Span) -> list[Section]:
    sections: list[Section] = []
    stack: list[int] = []  # indices of open ancestors
    for i, (start, _, title, label, level, starred) in enumerate(headings):
        end = next((h[0] for h in headings[i + 1:] if h[4] <= level), body.end)
        while stack and sections[stack[-1]].level >= level:
            stack.pop()
        parent = stack[-1] if stack else None
        sections.append(Section(title, label, level, starred, Span(start, end), line_of(lx, start), parent))
        stack.append(i)
    return sections


def _floats(lx: LexResult, body: Span, headings):
    """(kind, span, label, graphics, src, caption_inner_span) per float, in order."""
    m = lx.masked
    begins = list(_FLOAT_BEGIN.finditer(m, body.start, body.end))
    stops = sorted([*(h[0] for h in headings), body.end])
    out = []
    for fm in begins:
        if out and fm.start() < out[-1][1].end:
            continue   # a float inside a float (a wrapfigure in a figure) is part of the outer one
        # an unclosed float stops at the next float of its own kind, the next heading or the body end
        limit = next(s for s in stops if s > fm.start())
        same = next((b.start() for b in begins if b.start() > fm.start() and b.group(0) == fm.group(0)), limit)
        limit = min(limit, same)
        em = re.compile(r"\\end\s*\{" + fm.group(1) + re.escape(fm.group(2)) + r"\}").search(m, fm.end(), limit)
        if em is None:
            limit = min(limit, next((b.start() for b in begins if b.start() > fm.start()), limit))
        span = Span(fm.start(), em.end() if em else limit)
        lm = _LABEL.search(m, span.start, span.end)
        graphics = [g.group(1).strip() for g in _GRAPHICS.finditer(m, span.start, span.end)]
        src = None
        for c in lx.comments:
            if span.start <= c.span.start < span.end:
                sm = _SRC.match(c.text)
                if sm:
                    src = sm.group(1)
                    break
        cap = None
        cm = _CAPTION.search(m, span.start, span.end)
        if cm:
            close = _match_brace(m, cm.end() - 1, span.end)
            cap = Span(cm.end(), close if close is not None else (em.start() if em else span.end))
        kind = "table" if "table" in fm.group(1).lower() else "figure"
        out.append((kind, span, lm.group(1).strip() if lm else None, graphics, src, cap))
    return out


def _equations(m: str, body: Span, skipped: list[Span]) -> list[tuple[list[str], Span]]:
    """(labels, span) of each outermost display-math environment with a label. One that does not close
    before a heading or the next environment of its name is damaged and left out."""
    out: list[tuple[list[str], Span]] = []
    pos = body.start
    while em := _EQUATION_BEGIN.search(m, pos, body.end):
        pos = em.end()
        name = re.escape(em.group(1))
        close = re.compile(r"\\(begin|end)\s*\{" + name + r"\}|" + _HEADING.pattern).search(m, em.end(), body.end)
        if close is None or close.group(1) != "end":
            continue
        pos = close.end()
        labels = [x.strip() for x in _LABEL.findall(m, em.end(), close.start()) if x.strip()]
        if labels and not any(s.start <= em.start() < s.end for s in skipped):
            out.append((labels, Span(em.start(), close.end())))
    return out


def _subtract(region: Span, holes: list[Span]) -> list[Span]:
    out = []
    pos = region.start
    for h in sorted(holes, key=lambda s: s.start):
        if h.end <= pos or h.start >= region.end:
            continue
        if h.start > pos:
            out.append(Span(pos, h.start))
        pos = max(pos, h.end)
    if pos < region.end:
        out.append(Span(pos, region.end))
    return out


def _paragraphs(source: str, m: str, seg: Span) -> list[Span]:
    """Prose paragraphs in ``seg``: runs of lines separated by blank source lines.

    A full-line comment is not blank (LaTeX does not break a paragraph there); it is
    simply masked away, so it never lands at a paragraph's edge.
    """
    out = []
    run_start = seg.start
    pos = seg.start
    while pos < seg.end:
        eol = _line_end(source, pos, seg.end)
        if source[pos:eol].strip() == "":
            _close_run(m, Span(run_start, pos), out)
            run_start = eol
        pos = eol + 1
    _close_run(m, Span(run_start, seg.end), out)
    return out


def _close_run(m: str, run: Span, out: list[Span]) -> None:
    span = _trim(m, run)
    if span and _has_prose(m[span.start:span.end]):
        out.append(span)


def _has_prose(text: str) -> bool:
    """Whether text holds prose: letters left after removing display math, environment markers and
    known no-prose commands.

    Only the arguments of the commands in ``_NO_PROSE`` are discarded; an argument whose
    brace never closes keeps the rest of the text, so an unbalanced brace cannot drop prose.
    """
    text = _ENV_MARK.sub(" ", _DISPLAY_ATOM.sub(" ", text))
    kept: list[str] = []
    pos = 0
    for cm in _NO_PROSE_CMD.finditer(text):
        if cm.start() < pos:
            continue
        kept.append(text[pos:cm.start()])
        pos = cm.end()
        for _ in range(_NO_PROSE[cm.group(1)]):
            om = _ARG_OPEN.match(text, pos)
            close = _match_brace(text, om.end() - 1, len(text)) if om else None
            if close is None:
                break
            pos = close + 1
    kept.append(text[pos:])
    return any(c.isalnum() for c in _COMMAND.sub(" ", "".join(kept)))
