"""Block structure of a LaTeX file: sections, paragraph/caption/abstract blocks, floats and labels.

Everything is found by regex scans over the comment-masked text, with brace matching only
inside short, bounded arguments, so an unbalanced brace cannot hide later structure.
Offsets are character offsets into the source, end exclusive.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from papergraph.sentences import DISPLAY_ENVS, split_sentences
from papergraph.texlex import LexResult, Span, lex, line_of


@dataclass(frozen=True)
class Section:
    title: str
    label: str | None
    level: int  # 1 = \section, 2 = \subsection, 3 = \subsubsection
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
    kind: str  # figure | table
    label: str | None
    span: Span
    line: int
    section: int | None
    graphics: list[str]
    src: str | None
    caption: int | None  # index into ParsedDoc.blocks


@dataclass(frozen=True)
class ParsedDoc:
    file: str
    lex: LexResult
    sections: list[Section]
    blocks: list[Block]
    floats: list[Float]
    labels: dict[str, int]  # label -> offset of the \label command
    body: Span


_BEGIN_DOC = re.compile(r"\\begin\s*\{document\}")
_END_DOC = re.compile(r"\\end\s*\{document\}")
_HEADING = re.compile(r"\\((?:sub){0,2})section(\*?)\s*\{")
_LABEL = re.compile(r"\\label\s*\{([^{}\n]*)\}")
_LABEL_AFTER_HEADING = re.compile(r"[ \t]*(?:\n[ \t]*)?\\label\s*\{([^{}\n]*)\}")
_FLOAT_BEGIN = re.compile(r"\\begin\s*\{(figure|table)(\*?)\}")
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
# Commands that carry no prose, with the number of brace arguments they take.
_NO_PROSE = {
    "footnotetext": 1, "bibliography": 1, "bibliographystyle": 1, "label": 1, "vspace": 1, "hspace": 1,
    "thispagestyle": 1, "pagestyle": 1, "maketitle": 0, "noindent": 0, "clearpage": 0, "newpage": 0,
    "appendix": 0, "tableofcontents": 0, "centering": 0, "smallskip": 0, "medskip": 0, "bigskip": 0,
}
_ARG_OPEN = re.compile(r"\s*(?:\[[^\]]*\])?\s*\{")
_NO_PROSE_CMD = re.compile(r"\\(" + "|".join(_NO_PROSE) + r")\b\*?")


def parse_tex(source: str, file: str, abstract_macro: str | None = None) -> ParsedDoc:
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
    for hi, (_, content_start, *_) in enumerate(headings):
        region_end = headings[hi + 1][0] if hi + 1 < len(headings) else body.end
        for seg in _subtract(Span(content_start, region_end), float_spans):
            for para in _paragraphs(source, m, seg):
                blocks.append(block("paragraph", para, split_sentences(m, para, source), None))

    blocks.sort(key=lambda b: b.span.start)
    caption_of = {b.float_index: i for i, b in enumerate(blocks) if b.kind == "caption"}
    floats = [
        Float(kind, label, fspan, line_of(lx, fspan.start), section_at(fspan.start), graphics, src,
              caption_of.get(fi))
        for fi, (kind, fspan, label, graphics, src, _) in enumerate(raw_floats)
    ]
    return ParsedDoc(file, lx, sections, blocks, floats, labels, body)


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
    """(start, content_start, title, label, level, starred) per heading, in order."""
    out = []
    for hm in _HEADING.finditer(m, body.start, body.end):
        eol = _line_end(m, hm.end(), body.end)
        close = _match_brace(m, hm.end() - 1, eol)
        title_end = close if close is not None else eol
        content_start = close + 1 if close is not None else eol
        label = None
        lm = _LABEL_AFTER_HEADING.match(m, content_start, body.end)
        if lm:
            label = lm.group(1).strip()
            content_start = lm.end()
        level = len(hm.group(1)) // 3 + 1
        out.append((hm.start(), content_start, source[hm.end():title_end].strip(), label, level,
                    hm.group(2) == "*"))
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
    starts = [fm.start() for fm in _FLOAT_BEGIN.finditer(m, body.start, body.end)]
    stops = sorted([*starts, *(h[0] for h in headings), body.end])
    out = []
    for fm in _FLOAT_BEGIN.finditer(m, body.start, body.end):
        # an unclosed float stops at the next float, heading or body end
        limit = next(s for s in stops if s > fm.start())
        em = re.compile(r"\\end\s*\{" + fm.group(1) + re.escape(fm.group(2)) + r"\}").search(m, fm.end(), limit)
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
        out.append((fm.group(1), span, lm.group(1).strip() if lm else None, graphics, src, cap))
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
    """Whether text holds prose: letters left after removing display math and known no-prose commands.

    Only the arguments of the commands in ``_NO_PROSE`` are discarded; an argument whose
    brace never closes keeps the rest of the text, so an unbalanced brace cannot drop prose.
    """
    text = _DISPLAY_ATOM.sub(" ", text)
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
