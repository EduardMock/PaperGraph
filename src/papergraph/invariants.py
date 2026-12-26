"""Read-only consistency checks over the database, the mirror and the vault.

Codes: I1 sentence tiling, I2 ids, I3 stored hashes, I4 anchors, I5 event log, I6 vault files on disk,
I7 forbidden vault strings outside the editable regions, I8 storage layout, I10 dismissed findings, I11 papergraph commits in observe mode.
"""
from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from papergraph.anchors import Anchor, resolve_anchor
from papergraph.config import PaperConfig, vault_git_dir
from papergraph.gitmirror import Mirror
from papergraph.store import current_sentences, current_snapshot, current_units
from papergraph.texlex import LexResult, Span, lex
from papergraph.textnorm import text_hash
from papergraph.vault.render import split_notes, strip_regions

BLOCK_KINDS = frozenset({"paragraph", "caption", "abstract"})
FORBIDDEN = ("- [ ]", "\\begin{", "\\cite{", "\\ref{")
_TRIGGERS = ("events_no_update", "events_no_delete")


@dataclass(frozen=True)
class Violation:
    code: str
    detail: str


def check_invariants(conn: sqlite3.Connection, vault: Path, mirror: Mirror, paper: PaperConfig,
                     state_dir: Path) -> list[Violation]:
    """Run every check; reads only, never writes, leaves no transaction open."""
    vault, state_dir = Path(vault), Path(state_dir)
    out: list[Violation] = []
    out += _check_text(conn, mirror)
    out += _check_ids(conn)
    out += _check_events(conn)
    out += _check_vault(conn, vault)
    out += _check_layout(conn, vault, mirror, paper, state_dir)
    out += [Violation("I10", f"finding {r[0]} dismissed at seq {r[1]} but open") for r in conn.execute(
        "SELECT fp, dismissed_seq FROM findings WHERE dismissed_seq IS NOT NULL AND status='open' ORDER BY fp")]
    if paper.default_mode == "observe":
        out += [Violation("I11", f"commit {c.sha[:7]} on {paper.branch} is a papergraph commit in observe mode")
                for c in mirror.log(paper.branch, 300) if c.message.startswith("papergraph:")]
    return out


def _check_text(conn: sqlite3.Connection, mirror: Mirror) -> list[Violation]:
    """I1, I3, I4 against the files of the current snapshot, each read from the mirror once."""
    snap = current_snapshot(conn)
    if snap is None:
        return []
    sha, out = snap["sha"], []
    lexed: dict[str, LexResult | None] = {}

    def source(file: str) -> LexResult | None:
        if file not in lexed:
            try:
                lexed[file] = lex(mirror.read(sha, file))
            except FileNotFoundError:
                lexed[file] = None
                out.append(Violation("I3", f"{file} missing at {sha[:7]}"))
        return lexed[file]

    blocks = {u["id"]: u for u in current_units(conn) if u["kind"] in BLOCK_KINDS}
    by_unit: dict[str, list[sqlite3.Row]] = {uid: [] for uid in blocks}
    for s in current_sentences(conn):
        if s["unit_id"] in by_unit:
            by_unit[s["unit_id"]].append(s)
        else:
            out.append(Violation("I1", f"sentence {s['id']} sits in {s['unit_id']}, not a live block"))

    for uid, u in blocks.items():
        lx = source(u["file"])
        if lx is None:
            continue
        lo, hi = u["start_off"], u["end_off"]
        if text_hash(lx.masked[lo:hi]) != u["text_hash"]:
            out.append(Violation("I3", f"unit {uid} hash differs from {u['file']}[{lo}:{hi}]"))
        covered, prev = [False] * (hi - lo), lo
        for s in sorted(by_unit[uid], key=lambda r: r["ord"]):
            a, b = s["start_off"], s["end_off"]
            if not lo <= a < b <= hi:
                out.append(Violation("I1", f"sentence {s['id']} [{a}:{b}] outside unit {uid} [{lo}:{hi}]"))
            elif a < prev:
                out.append(Violation("I1", f"sentence {s['id']} [{a}:{b}] overlaps its predecessor in {uid}"))
            else:
                covered[a - lo:b - lo] = [True] * (b - a)
            prev = max(prev, b)
            if text_hash(lx.masked[a:b]) != s["text_hash"]:
                out.append(Violation("I3", f"sentence {s['id']} hash differs from {u['file']}[{a}:{b}]"))
            anchor = Anchor(u["file"], s["anchor_exact"], s["anchor_prefix"], s["anchor_suffix"], None, sha,
                            s["line"])
            r = resolve_anchor(anchor, lx.source)
            if r.status not in ("exact", "exact-global") or r.span != Span(a, b):
                out.append(Violation("I4", f"sentence {s['id']} anchor resolves {r.status} {r.span}, "
                                           f"stored [{a}:{b}]"))
        gaps = [lo + i for i, c in enumerate(covered) if not c and not lx.masked[lo + i].isspace()]
        if gaps:
            out.append(Violation("I1", f"unit {uid} text at offset {gaps[0]} not covered by a sentence "
                                       f"({len(gaps)} chars)"))
    return out


def _check_ids(conn: sqlite3.Connection) -> list[Violation]:
    out: list[Violation] = []
    live = [r[0] for r in conn.execute(
        "SELECT id FROM units WHERE retired_snapshot IS NULL "
        "UNION ALL SELECT id FROM sentences WHERE retired_snapshot IS NULL")]
    seen: set[str] = set()
    for i in live:
        if i in seen:
            out.append(Violation("I2", f"id {i} is live twice"))
        seen.add(i)
    ever = [r[0] for r in conn.execute("SELECT id FROM units UNION ALL SELECT id FROM sentences")]
    for prefix, nxt in conn.execute("SELECT prefix, next FROM id_seq ORDER BY prefix"):
        pat = re.compile(re.escape(prefix) + r"(\d+)")
        top = max((int(m.group(1)) for i in ever if (m := pat.fullmatch(i))), default=0)
        if nxt <= top:
            out.append(Violation("I2", f"id_seq {prefix} next={nxt} would reuse {prefix}{top}"))
    return out


def _check_events(conn: sqlite3.Connection) -> list[Violation]:
    out: list[Violation] = []
    seqs = [r[0] for r in conn.execute("SELECT seq FROM events ORDER BY seq")]
    if seqs != list(range(1, len(seqs) + 1)):
        gap = next(n for n, s in enumerate(seqs, 1) if s != n)
        out.append(Violation("I5", f"events.seq not gap-free: expected {gap}, found {seqs[gap - 1]}"))
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    out += [Violation("I5", f"trigger {t} missing") for t in _TRIGGERS if t not in names]
    return out


def _check_vault(conn: sqlite3.Connection, vault: Path) -> list[Violation]:
    out: list[Violation] = []
    for (path,) in conn.execute("SELECT path FROM vault_files ORDER BY path"):
        f = vault / path
        if not f.is_file():
            out.append(Violation("I6", f"tracked vault file {path} missing"))
            continue
        # Only the generated part: the user owns everything below the notes marker and the editable regions.
        text = strip_regions(split_notes(f.read_text(encoding="utf-8", errors="replace"))[0])
        out += [Violation("I7", f"{path} contains {bad!r}") for bad in FORBIDDEN if bad in text]
    return out


def _check_layout(conn: sqlite3.Connection, vault: Path, mirror: Mirror, paper: PaperConfig,
                  state_dir: Path) -> list[Violation]:
    out: list[Violation] = []
    if vault.is_dir():
        for root, dirs, files in os.walk(vault):
            if ".git" in dirs or ".git" in files:
                out.append(Violation("I8", f"{Path(root, '.git')} inside the vault"))
            dirs[:] = [d for d in dirs if d != ".git"]
    db_file = next((r[2] for r in conn.execute("PRAGMA database_list") if r[1] == "main"), "")
    home = state_dir.resolve()
    for what, p in (("database", db_file), ("mirror", mirror.path), ("vault git", vault_git_dir(state_dir, paper.key))):
        if not p or not Path(p).resolve().is_relative_to(home):
            out.append(Violation("I8", f"{what} {p or '(in memory)'} is not under {state_dir}"))
    return out
