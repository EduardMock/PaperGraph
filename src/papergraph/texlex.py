"""Comment-aware lexing helpers for LaTeX source. Offsets are character offsets, end exclusive."""
from __future__ import annotations

import bisect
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
