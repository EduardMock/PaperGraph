"""Identity matching: carry stored ids over to freshly parsed items."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from rapidfuzz import fuzz, process


@dataclass(frozen=True)
class Item:
    key: str  # old items: the stored id; new items: any caller-chosen unique string
    text_hash: str
    norm: str
    group: str
    ord: int


@dataclass(frozen=True)
class Match:
    new_key: str
    old_id: str | None
    score: float
    how: str  # hash | hint | history | fuzzy | new


def _by_ord(items: list[Item]) -> list[Item]:
    return sorted(items, key=lambda i: i.ord)


def _hash_pass(old: list[Item], new: list[Item]) -> dict[str, tuple[str, float, str]]:
    old_by_hash: dict[str, list[Item]] = defaultdict(list)
    for o in old:
        old_by_hash[o.text_hash].append(o)
    new_by_hash: dict[str, list[Item]] = defaultdict(list)
    for n in new:
        new_by_hash[n.text_hash].append(n)

    found: dict[str, tuple[str, float, str]] = {}
    for h, news in new_by_hash.items():
        olds = old_by_hash.get(h)
        if not olds:
            continue
        groups = {n.group for n in news} & {o.group for o in olds}
        for g in groups:
            for o, n in zip(_by_ord([x for x in olds if x.group == g]), _by_ord([x for x in news if x.group == g])):
                found[n.key] = (o.key, 100.0, "hash")
        paired_new = set(found)
        used_old = {v[0] for v in found.values()}
        left_old = _by_ord([o for o in olds if o.key not in used_old])
        left_new = _by_ord([n for n in news if n.key not in paired_new])
        for o, n in zip(left_old, left_new):
            found[n.key] = (o.key, 100.0, "hash")
    return found


def _fuzzy_pass(old: list[Item], new: list[Item], min_ratio: float) -> dict[str, tuple[str, float, str]]:
    if not old or not new:
        return {}
    cands, texts = [], [n.norm for n in new]
    for o in old:
        for _, raw, j in process.extract(o.norm, texts, scorer=fuzz.ratio, score_cutoff=min_ratio, limit=None):
            n = new[j]
            bonus = 1.0 if o.group == n.group else 0.0
            cands.append((-(raw + bonus), abs(o.ord - n.ord), o.key, n.key, raw))
    cands.sort(key=lambda c: c[:4])
    found: dict[str, tuple[str, float, str]] = {}
    used_old: set[str] = set()
    for _, _, okey, nkey, raw in cands:
        if okey in used_old or nkey in found:
            continue
        used_old.add(okey)
        found[nkey] = (okey, raw, "fuzzy")
    return found


def _hint_pass(old: list[Item], new: list[Item], hints: dict[str, list[str]]) -> dict[str, tuple[str, float, str]]:
    """New items whose hash was announced for an old item that is still unmatched."""
    free = {o.key for o in old}
    found: dict[str, tuple[str, float, str]] = {}
    for n in _by_ord(new):
        okey = next((k for k in hints.get(n.text_hash, ()) if k in free), None)
        if okey is not None:
            free.discard(okey)
            found[n.key] = (okey, 100.0, "hint")
    return found


def _history_pass(old: list[Item], new: list[Item], history: dict[str, set[str]]) -> dict[str, tuple[str, float, str]]:
    """New items whose hash exactly one unmatched old item of the same group had in an earlier version."""
    free = {o.key: o.group for o in old}
    found: dict[str, tuple[str, float, str]] = {}
    for n in _by_ord(new):
        olds = [k for k in history.get(n.text_hash, ()) if free.get(k) == n.group]
        if len(olds) == 1:
            del free[olds[0]]
            found[n.key] = (olds[0], 100.0, "history")
    return found


def match_items(old: list[Item], new: list[Item], min_ratio: float = 85.0, hints: dict[str, list[str]] | None = None,
                history: dict[str, set[str]] | None = None) -> list[Match]:
    """Match by hash, then by `hints` (hash -> old ids announced for it), then by `history` (hash -> old ids
    that had it in an earlier version), then fuzzily."""
    found = _hash_pass(old, new)
    for known, run in ((hints, _hint_pass), (history, _history_pass)):
        if known:
            used = {v[0] for v in found.values()}
            found.update(run([o for o in old if o.key not in used], [n for n in new if n.key not in found], known))
    used_old = {v[0] for v in found.values()}
    rest_old = [o for o in old if o.key not in used_old]
    rest_new = [n for n in new if n.key not in found]
    found.update(_fuzzy_pass(rest_old, rest_new, min_ratio))
    return [
        Match(n.key, *found[n.key][:2], found[n.key][2]) if n.key in found else Match(n.key, None, 0.0, "new")
        for n in new
    ]
