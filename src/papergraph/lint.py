"""Damage and lint findings over parsed documents, and their persistence."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass, replace
from typing import Sequence

from papergraph.sentences import DISPLAY_ENVS
from papergraph.texlex import CITE_NAME, VERBATIM_ENVS
from papergraph.store import slugify
from papergraph.texitems import extract_refs
from papergraph.texlex import brace_errors, line_of
from papergraph.texparse import ParsedDoc, block_section, section_parent, with_parts
from papergraph.textnorm import count_words, text_macros, to_plain

OVERSIZE = 3000
UNTITLED = "(untitled)"   # as vault.render.UNTITLED; lint must not import the vault
MIN_KEY_LEN = 6

_CITE_CMD = re.compile(
    r"\\" + CITE_NAME + r"\*?\s*(?:\[[^\]]*\]\s*){0,2}\{[^{}]*\}"
    r"|\\(?:url|path|nolinkurl)\s*\{[^{}]*\}"
    r"|\\href\s*\{[^{}]*\}"
)
_LABEL = re.compile(r"\\label\s*\{([^{}\n]*)\}")
_REPEAT = re.compile(r"\b(\w{3,})\s+\1\b", re.IGNORECASE)
_BRACED = r"\{(?:[^{}]|\{[^{}]*\})*\}"
_TRAIL_TODO = re.compile(r"\\(?:todo|TODO|footnote)\s*(?:\[[^\]]*\])?\s*" + _BRACED + r"\s*$")
_LIST_ENVS = ("itemize", "enumerate", "description")
_BREAK_ENVS = "|".join(re.escape(e) for e in sorted(DISPLAY_ENVS) + list(_LIST_ENVS) + list(VERBATIM_ENVS))
_TRAIL_DISPLAY = re.compile(
    r"\\begin\s*\{(" + _BREAK_ENVS + r")\}.*\\end\s*\{\1\}\s*$"
    r"|\\\[.*\\\]\s*$|\$\$.*\$\$\s*$",
    re.S,
)
_NEXT_DISPLAY = re.compile(r"\s*(?:\\begin\s*\{(?:" + _BREAK_ENVS + r")\}|\\\[|\$\$)")
_TRAIL_ENV_MARK = re.compile(r"\\(?:begin|end)\s*\{[^{}]*\}\s*$")
_TRAIL_INCLUDE = re.compile(r"\\(?:input|include|subfile)\s*\{[^{}]*\}\s*$|\\(?:sub)?import\*?\s*\{[^{}]*\}\s*\{[^{}]*\}\s*$")
_SIGN_OFF_WORDS = 6
_ENDS = ".?!:"


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: str  # error | warn | info
    file: str
    line: int
    message: str
    # Never a line number. Block and section rules start with a provisional location key
    # (BLOCK_KEY / SECTION_KEY + "<file>:<start_off>"); bind_units rewrites it to the unit id.
    key: str
    unit_id: str | None = None


BLOCK_KEY = "block@"
SECTION_KEY = "section@"


# Labels that packages define, not the author: lastpage (LastPage), totpages (TotPages).
_PACKAGE_LABELS = frozenset({"LastPage", "TotPages", "VeryLastPage"})

def fingerprint(f: Finding) -> str:
    return hashlib.sha256(f"{f.rule}|{f.file}|{f.key}".encode("utf-8")).hexdigest()[:12]


def _blank_cites(text: str) -> str:
    return _CITE_CMD.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


def _truncated(text: str) -> bool:
    """Prose that just stops; a trailing display, list or verbatim environment or an include command
    ends a paragraph legitimately."""
    text = text.rstrip()
    while True:
        if _TRAIL_DISPLAY.search(text) or _TRAIL_INCLUDE.search(text):   # an included file continues it
            return False
        new = _TRAIL_ENV_MARK.sub("", _TRAIL_TODO.sub("", text)).rstrip()
        if new == text:
            break
        text = new
    text = text.rstrip(")]}'\" \t\n")
    return bool(text) and text[-1] not in _ENDS


def lint_docs(docs: Sequence[ParsedDoc], bib_keys: frozenset[str] | None,
              word_targets: dict[str, int] | None = None) -> list[Finding]:
    """Findings over the parsed docs; bib_keys None (no bibliography) skips the cite-key rules."""
    out: list[Finding] = []
    seen: set[str] = set()

    def add(rule: str, severity: str, doc: ParsedDoc, line: int, message: str, key: str) -> None:
        f = Finding(rule, severity, doc.file, line, message, key)
        fp = fingerprint(f)
        if fp not in seen:
            seen.add(fp)
            out.append(f)

    all_labels = {label for d in docs for label in d.labels}
    long_keys = sorted(k for k in bib_keys or () if len(k) >= MIN_KEY_LEN)
    ref_targets = {r.target for d in docs for r in extract_refs(d) if r.kind == "ref"}
    label_files: dict[str, int] = {}
    docs = with_parts(docs)
    # Structure across files: a section of an included file can be the child of a section elsewhere.
    has_para: set[tuple[int, int]] = set()
    kids: dict[tuple[int, int], list[tuple[int, int]]] = {}
    own_words: dict[tuple[int, int], int] = {}
    macros: dict[str, str] = {}
    for d in docs:
        for k, v in text_macros(d.lex.source).items():
            macros.setdefault(k, v)
    for di, d in enumerate(docs):
        for b in d.blocks:
            sec = block_section(docs, di, b.section)
            if sec is not None and b.kind == "paragraph":
                has_para.add(sec)
            if sec is not None and word_targets and b.kind in ("paragraph", "abstract"):
                own_words[sec] = own_words.get(sec, 0) + count_words(d.lex.masked[b.span.start:b.span.end], macros)
        for si in range(len(d.sections)):
            parent = section_parent(docs, di, si)
            if parent is not None:
                kids.setdefault(parent, []).append((di, si))

    def total_words(ref: tuple[int, int]) -> int:
        return own_words.get(ref, 0) + sum(total_words(k) for k in kids.get(ref, []))

    for di, doc in enumerate(docs):
        for inc in doc.includes:
            if not inc.found:
                add("input-missing", "warn", doc, inc.line, f"Included file {inc.target} not found",
                    f"{inc.command}|{inc.target}")
        lx = doc.lex
        m = lx.masked
        for b in doc.blocks:
            text = m[b.span.start:b.span.end]
            if b.kind == "paragraph":
                bkey = f"{BLOCK_KEY}{doc.file}:{b.span.start}"
                errs = brace_errors(m, b.span)
                if errs:
                    add("brace-unbalanced", "error", doc, line_of(lx, errs[0][0]),
                        "Unbalanced brace in paragraph", bkey)
                blanked = _blank_cites(text)
                hits = [(blanked.find(k), k) for k in long_keys if k in blanked]
                if hits:
                    idx, k = min(hits)
                    add("cite-key-outside-cite", "error", doc, line_of(lx, b.span.start + idx),
                        f"Citation key {k} appears outside a cite command", f"{bkey}|{k}")
                followed = _NEXT_DISPLAY.match(m, b.span.end, doc.body.end)   # "as follows" + a display
                sign_off = "\\hfill" in text and count_words(text) < _SIGN_OFF_WORDS
                if _truncated(text) and not followed and not sign_off:
                    add("para-truncated", "warn", doc, b.line_end, "Paragraph looks truncated", bkey)
                if len(text) > OVERSIZE:
                    add("para-oversize", "warn", doc, b.line_end,
                        f"Paragraph longer than {OVERSIZE} characters", bkey)
            pm = _REPEAT.search(to_plain(_CITE_CMD.sub(" [cite] ", text)))   # "\\cite{a} and \\cite{b} and"
            if pm:
                word = pm.group(1).lower()
                raw = re.search(r"\b" + re.escape(word) + r"\s+" + re.escape(word) + r"\b", text, re.IGNORECASE)
                line = line_of(lx, b.span.start + raw.start()) if raw else b.line_start
                add("word-repeated", "info", doc, line, f"Word '{word}' repeated", f"{BLOCK_KEY}{doc.file}:{b.span.start}|{word}")
            if b.kind == "abstract" and not b.sentences:
                add("abstract-empty", "warn", doc, b.line_start, "Abstract has no sentence", "abstract")

        for r in extract_refs(doc):
            if r.kind == "cite" and bib_keys is not None and r.target not in bib_keys:
                add("cite-unknown-key", "error", doc, r.line, f"Unknown citation key {r.target}", r.target)
            elif r.kind == "ref" and r.target not in all_labels and r.target not in _PACKAGE_LABELS:
                add("ref-unknown-label", "error", doc, r.line, f"Unknown label {r.target}", r.target)

        for lm in _LABEL.finditer(m, doc.body.start, doc.body.end):
            label = lm.group(1).strip()
            label_files[label] = label_files.get(label, 0) + 1
            if label_files[label] == 2:
                add("label-duplicate", "error", doc, line_of(lx, lm.start()), f"Label {label} defined twice", label)

        def skey(s) -> str:
            return f"{SECTION_KEY}{doc.file}:{s.span.start}"

        labelled = any(s.label for s in doc.sections)   # a paper that labels no section is not asked to
        for si, s in enumerate(doc.sections):
            if s.starred:
                continue
            if s.label is None and labelled and s.level <= 3:
                add("section-unlabelled", "info", doc, s.line, f"Section '{s.title or UNTITLED}' has no label", skey(s))
            if (di, si) not in has_para and (di, si) not in kids:
                add("section-empty", "warn", doc, s.line, f"Section '{s.title or UNTITLED}' is empty", skey(s))

        if word_targets:
            for si, s in enumerate(doc.sections):
                target = word_targets.get(slugify(s.label, s.title))
                total = total_words((di, si)) if target is not None else 0
                if target is not None and total > target:
                    add("word-budget", "info", doc, s.line, f"Section has {total} words, target {target}",
                        skey(s))

        if doc.part == "main":
            for fl in doc.floats:
                if fl.label and fl.label not in ref_targets:
                    add("float-unreferenced", "warn", doc, fl.line, f"{fl.kind} {fl.label} is never referenced",
                        fl.label)
    return out


def bind_units(conn: sqlite3.Connection, findings: list[Finding]) -> list[Finding]:
    """Rewrite provisional location keys to `<unit id>|<extra>` using the live units of the stored snapshot.

    A unit keeps its id across edits, so the fingerprint of a block or section finding survives edits
    elsewhere in the paragraph and line shifts. A key whose unit is not live stays provisional.
    """
    ids: dict[str, str] = {}
    # no finding is about an equation, and one can start where its paragraph starts
    for r in conn.execute("SELECT id, kind, file, start_off FROM units WHERE retired_snapshot IS NULL AND kind != 'equation'"):
        prefix = SECTION_KEY if r["kind"] == "section" else BLOCK_KEY
        ids[f"{prefix}{r['file']}:{r['start_off']}"] = r["id"]
    out = []
    for f in findings:
        if f.key.startswith((BLOCK_KEY, SECTION_KEY)):
            loc, sep, extra = f.key.partition("|")
            uid = ids.get(loc)
            if uid is not None:
                f = replace(f, key=uid + sep + extra, unit_id=uid)
        out.append(f)
    return out


def record_findings(conn: sqlite3.Connection, snapshot_id: int, findings: list[Finding]) -> None:
    """Upsert findings by fingerprint; dismissed ones never change, unseen open ones resolve."""
    current: dict[str, Finding] = {}
    for f in findings:
        current.setdefault(fingerprint(f), f)
    known = {row[0]: row[1] for row in conn.execute("SELECT fp, status FROM findings")}
    for fp, f in current.items():
        status = known.get(fp)
        if status is None:
            conn.execute(
                "INSERT INTO findings(fp, rule, severity, file, line, unit_id, message, first_snapshot, last_snapshot, "
                "status) VALUES(?,?,?,?,?,?,?,?,?, 'open')",
                (fp, f.rule, f.severity, f.file, f.line, f.unit_id, f.message, snapshot_id, snapshot_id))
        elif status != "dismissed":
            conn.execute(
                "UPDATE findings SET status='open', severity=?, file=?, line=?, unit_id=?, message=?, last_snapshot=? "
                "WHERE fp=?", (f.severity, f.file, f.line, f.unit_id, f.message, snapshot_id, fp))
    for fp, status in known.items():
        if status == "open" and fp not in current:
            conn.execute("UPDATE findings SET status='resolved' WHERE fp=?", (fp,))
    conn.commit()
