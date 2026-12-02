"""Comment-aware lexing helpers for LaTeX source. Offsets are character offsets, end exclusive.

The masked text has the same length as the source, with comments and verbatim material (\\verb
arguments, the bodies of verbatim-like environments) blanked, so no structure is read from them.
"""
from __future__ import annotations

import bisect
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Span:
    start: int
    end: int


@dataclass(frozen=True)
class Comment:
    line: int
    span: Span  # '%' to end of line, newline excluded
    text: str  # excludes '%'
    full_line: bool


@dataclass(frozen=True)
class LexResult:
    source: str
    masked: str
    comments: list[Comment]
    line_starts: list[int]


# Citation command names: \cite and its natbib/biblatex/revtex variants (\citep, \citeauthor, \parencite,
# \textcite, \autocite, \footcite, \onlinecite, ...).
CITE_NAME = r"(?:[Oo]nline|[Pp]aren|[Tt]ext|[Aa]uto|[Ff]oot|[Ss]mart|[Ss]uper)?[Cc]ite[a-zA-Z]*"

VERBATIM_ENVS = ("verbatim", "verbatim*", "Verbatim", "Verbatim*", "BVerbatim", "LVerbatim", "lstlisting",
                 "minted", "comment")
_VERB = re.compile(r"\\verb\*?([^A-Za-z*\s])")
_VERB_ENV = re.compile(r"\\begin\s*\{(" + "|".join(re.escape(e) for e in VERBATIM_ENVS) + r")\}")


def _blank(text: str) -> str:
    return "".join(c if c == "\n" else " " for c in text)


def lex(source: str) -> LexResult:
    line_starts = [0]
    comments: list[Comment] = []
    masked: list[str] = []
    n = len(source)
    i = 0
    line = 1
    while i < n:
        c = source[i]
        if c == "\\":
            vm = _VERB.match(source, i)
            if vm:   # \verb|...|: blank the whole command, on one line
                end = source.find(vm.group(1), vm.end())
                eol = source.find("\n", vm.end())
                if end >= 0 and (eol < 0 or end < eol):
                    masked.append(" " * (end + 1 - i))
                    i = end + 1
                    continue
            em = _VERB_ENV.match(source, i)
            if em:   # a verbatim environment: keep \begin{..}, blank the body up to \end{..}
                close = re.compile(r"\\end\s*\{" + re.escape(em.group(1)) + r"\}").search(source, em.end())
                stop = close.start() if close else n
                masked.append(em.group(0))
                masked.append(_blank(source[em.end():stop]))
                for j in range(em.end(), stop):
                    if source[j] == "\n":
                        line += 1
                        line_starts.append(j + 1)
                i = stop
                continue
            # a backslash escapes the next character (but never a newline's line count)
            masked.append(c)
            if i + 1 < n:
                nxt = source[i + 1]
                masked.append(nxt)
                if nxt == "\n":
                    line += 1
                    line_starts.append(i + 2)
                i += 2
            else:
                i += 1
            continue
        if c == "\n":
            masked.append(c)
            line += 1
            line_starts.append(i + 1)
            i += 1
            continue
        if c == "%":
            end = source.find("\n", i)
            if end == -1:
                end = n
            ls = line_starts[-1]
            comments.append(
                Comment(line, Span(i, end), source[i + 1 : end], source[ls:i].strip() == "")
            )
            masked.append(" " * (end - i))
            i = end
            continue
        masked.append(c)
        i += 1
    return LexResult(source, "".join(masked), comments, line_starts)


def line_of(lx: LexResult, offset: int) -> int:
    """1-based line number containing offset."""
    return bisect.bisect_right(lx.line_starts, offset)


def brace_errors(masked: str, span: Span) -> list[tuple[int, str]]:
    """Unbalanced braces in masked[span]; escaped braces are ignored."""
    errors: list[tuple[int, str]] = []
    stack: list[int] = []
    i = span.start
    while i < span.end:
        c = masked[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            stack.append(i)
        elif c == "}":
            if stack:
                stack.pop()
            else:
                errors.append((i, "unmatched-close"))
        i += 1
    errors.extend((pos, "unclosed-open") for pos in stack)
    return sorted(errors)
