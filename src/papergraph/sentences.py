"""Sentence splitting on comment-masked LaTeX. Offsets are character offsets, end exclusive."""
from __future__ import annotations

import re

from papergraph.texlex import Span

ABBREVIATIONS = frozenset(
    {"al", "e.g", "i.e", "Fig", "Figs", "Eq", "Eqs", "Ref", "Refs", "vs", "cf", "ca", "resp", "Sec", "Tab"}
)
_DISPLAY_BASE = ("equation", "align", "gather", "multline", "eqnarray")
DISPLAY_ENVS = frozenset(_DISPLAY_BASE) | {name + "*" for name in _DISPLAY_BASE}

_BEGIN = re.compile(r"\\begin\s*\{([^{}]*)\}")
_BLANK_LINE = re.compile(r"\n[ \t]*\n")
# Trailing markup ignored when asking whether a display body ends with '.'.
_BODY_TAIL = re.compile(r"(?:\s|\\\\|\\label\s*\{[^{}]*\}|\\nonumber\b|\\notag\b)+$")


def split_sentences(masked: str, span: Span, source: str | None = None) -> list[Span]:
    """Split ``masked[span.start:span.end]`` into sentence spans that tile its non-whitespace text.

    With ``source`` (the unmasked text, same offsets), a line is blank only if it is blank in the
    source, so a full-line comment inside a paragraph does not end a sentence.
    """
    lo, hi = span.start, span.end
    cuts = _boundaries(masked, lo, hi, masked if source is None else source)
    out: list[Span] = []
    start = lo
    for cut in [*cuts, hi]:
        s, e = start, cut
        while s < e and masked[s].isspace():
            s += 1
        while e > s and masked[e - 1].isspace():
            e -= 1
        if s < e:
            out.append(Span(s, e))
        start = cut
    return out


def _boundaries(text: str, lo: int, hi: int, lines: str) -> list[int]:
    """Offsets just past each sentence end inside [lo, hi); blank lines are judged in ``lines``."""
    cuts: list[int] = []
    depth = 0
    math_close: str | None = None  # closing delimiter while inside inline math
    i = lo
    while i < hi:
        c = text[i]
        if c == "\n" and _BLANK_LINE.match(lines, i, hi):
            # a paragraph break ends the sentence and any damage from unbalanced braces or math
            cuts.append(i)
            depth, math_close = 0, None
            i += 1
            continue
        if math_close is not None:
            if text.startswith(math_close, i, hi):
                i += len(math_close)
                math_close = None
                continue
            i += 2 if c == "\\" else 1
            continue
        if c == "\\":
            atom_end = _display_atom_end(text, i, hi)
            if atom_end is not None:
                end, body = atom_end
                if _BODY_TAIL.sub("", body).endswith(".") and _next_starts_sentence(text, end, hi):
                    cuts.append(end)
                i = end
                continue
            if text.startswith("\\(", i, hi):
                math_close = "\\)"
            i += 2
            continue
        if c == "$":
            math_close = "$$" if text.startswith("$$", i, hi) else "$"
            i += len(math_close)
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth = max(0, depth - 1)
        elif c in ".?!" and depth == 0 and _is_boundary(text, i, lo, hi):
            cuts.append(i + 1)
        i += 1
    return cuts


def _display_atom_end(text: str, i: int, hi: int) -> tuple[int, str] | None:
    """If a display environment or ``\\[`` starts at ``i`` and closes before ``hi``, return (end, body)."""
    m = _BEGIN.match(text, i, hi)
    if m and m.group(1) in DISPLAY_ENVS:
        close = re.compile(r"\\end\s*\{" + re.escape(m.group(1)) + r"\}").search(text, m.end(), hi)
        if close:
            return close.end(), text[m.end():close.start()]
    elif text.startswith("\\[", i, hi):
        j = text.find("\\]", i + 2, hi)
        if j >= 0:
            return j + 2, text[i + 2:j]
    return None  # not a display atom, or unclosed: treat as ordinary text


def _is_boundary(text: str, i: int, lo: int, hi: int) -> bool:
    """Whether the '.', '?' or '!' at ``i`` ends a sentence."""
    j = i + 1
    # must be followed by whitespace or the span end; this also rules out "\ ", "~" and "1.34"
    if j < hi and not text[j].isspace():
        return False
    if text[i] == ".":
        k = i
        while k > lo and (text[k - 1].isalpha() or text[k - 1] == "."):
            k -= 1
        if text[k:i] in ABBREVIATIONS:
            return False
    return _next_starts_sentence(text, j, hi)


def _next_starts_sentence(text: str, j: int, hi: int) -> bool:
    while j < hi and text[j].isspace():
        j += 1
    return j >= hi or text[j].isupper() or text[j] in "\\$"
