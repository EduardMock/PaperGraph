"""Text-quote anchors: store a quote with context and re-find it after the source changes."""
from __future__ import annotations

from dataclasses import dataclass

from rapidfuzz import fuzz

from papergraph.texlex import Span


@dataclass(frozen=True)
class Anchor:
    file: str
    exact: str
    prefix: str
    suffix: str
    section: str | None
    sha: str
    line_hint: int


@dataclass(frozen=True)
class Resolution:
    status: str  # exact | exact-global | fuzzy | orphaned
    span: Span | None
    score: float


_ORPHANED = Resolution("orphaned", None, 0.0)


def make_anchor(source: str, span: Span, file: str, section: str | None, sha: str,
                line: int, context: int = 64) -> Anchor:
    return Anchor(
        file=file,
        exact=source[span.start:span.end],
        prefix=source[max(0, span.start - context):span.start],
        suffix=source[span.end:span.end + context],
        section=section,
        sha=sha,
        line_hint=line,
    )


def _occurrences(source: str, needle: str) -> list[Span]:
    out: list[Span] = []
    if not needle:
        return out
    i = source.find(needle)
    while i != -1:
        out.append(Span(i, i + len(needle)))
        i = source.find(needle, i + 1)
    return out


def _side_score(expected: str, actual: str) -> float:
    if not expected and not actual:
        return 100.0
    return fuzz.ratio(expected, actual)


def _context_score(anchor: Anchor, source: str, span: Span) -> float:
    before = source[max(0, span.start - len(anchor.prefix)):span.start]
    after = source[span.end:span.end + len(anchor.suffix)]
    return (_side_score(anchor.prefix, before) + _side_score(anchor.suffix, after)) / 2


def _fuzzy(anchor: Anchor, source: str, min_ratio: float) -> tuple[Span, float] | None:
    needle = anchor.prefix + anchor.exact + anchor.suffix
    if not needle or not source:
        return None
    al = fuzz.partial_ratio_alignment(needle, source, score_cutoff=min_ratio)
    if al is None or al.score < min_ratio:
        return None
    lo = len(anchor.prefix)
    hi = lo + len(anchor.exact)
    start = al.dest_start + max(0, lo - al.src_start)
    end = al.dest_end - max(0, al.src_end - hi)
    start = max(0, min(start, len(source)))
    end = max(0, min(end, len(source)))
    if end <= start:
        return None
    return Span(start, end), float(al.score)


def _overlaps(a: Span, b: Span) -> bool:
    return a.start < b.end and b.start < a.end


def resolve_anchor(anchor: Anchor, source: str, section_span: Span | None = None,
                   min_ratio: float = 85.0) -> Resolution:
    candidates = _occurrences(source, anchor.exact)
    status = "exact-global"
    if section_span is not None:
        inside = [c for c in candidates
                  if c.start >= section_span.start and c.end <= section_span.end]
        if inside:
            candidates, status = inside, "exact"

    fuzzy = _fuzzy(anchor, source, min_ratio)

    if candidates:
        scored = sorted(((_context_score(anchor, source, c), c) for c in candidates),
                        key=lambda t: t[0], reverse=True)
        best_score, best = scored[0]
        if len(scored) > 1 and scored[1][0] == best_score:
            return _ORPHANED
        if fuzzy is not None:
            f_span, f_score = fuzzy
            if not _overlaps(f_span, best) and f_score > best_score:
                return Resolution("fuzzy", f_span, f_score)
        return Resolution(status, best, 100.0)

    if fuzzy is not None:
        return Resolution("fuzzy", fuzzy[0], fuzzy[1])
    return _ORPHANED
