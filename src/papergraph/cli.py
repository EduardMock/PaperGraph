"""Command line: `papergraph sync|todos|search|dismiss|show|check|serve|unit|edit|edits|bullets|state|build|changes|map|refs|literature|ingest|
context|phrases|corpus|prepare|mcp`."""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path

from papergraph.build import build_paper
from papergraph.changes import change_lines, snapshot_changes
from papergraph.commands import AcceptBullets, DismissFinding, ProposeEdit, SetBullets, bullets_base, execute, raw_hash, review_record
from papergraph.config import Config, PaperConfig, load_config
from papergraph.db import connect
from papergraph.gitmirror import Mirror
from papergraph.invariants import check_invariants
from papergraph.literature import Library
from papergraph.phrases import PARTS, load_profile, phrases_data, phrases_lines, style_of
from papergraph.query import (context_data, edits_data, like_text, literature_data, literature_lines, map_data, map_lines, positioning_data,
                              positioning_lines, refs_data, refs_lines, state_data, state_lines,
                              unit_data, unit_lines, writer_data, writer_lines)
from papergraph.serve import DEFAULT_PORT, serve, web_actions
from papergraph.store import current_sentences, current_units, search, unit_raw
from papergraph.sync import Locked, actor, ingest_reviews, run_command, sync_paper
from papergraph.vault.render import REPORTED_SNAPSHOTS
from papergraph.vault.writer import index_problem

EX_TEMPFAIL = 75
_TODO_STATES = (("live", "Live"), ("dormant", "Dormant"), ("plain", "Plain"))


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="papergraph")
    p.add_argument("--config", type=Path,
                   default=Path(os.environ.get("PAPERGRAPH_CONFIG") or "config.toml"))
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("sync", help="mirror, snapshot, lint and write the vault")
    s.add_argument("--paper", required=True, dest="key")
    s.add_argument("--force", action="store_true")
    s.add_argument("--no-fetch", action="store_true")
    s = sub.add_parser("todos", help="live, dormant and plain todos")
    s.add_argument("key")
    s = sub.add_parser("search", help="full-text search")
    s.add_argument("key")
    s.add_argument("query")
    s = sub.add_parser("dismiss", help="dismiss a finding by fingerprint")
    s.add_argument("key")
    s.add_argument("fp")
    s.add_argument("--reason", required=True)
    s = sub.add_parser("serve", help="the web app on 127.0.0.1")
    s.add_argument("key")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"default {DEFAULT_PORT}; 0 = any free port")
    s.add_argument("--read-only", action="store_true", help="no note editing from the page")
    s = sub.add_parser("show", help="unit and sentence ids covering FILE:LINE")
    s.add_argument("key")
    s.add_argument("location")
    s = sub.add_parser("check", help="verify invariants and list open findings (no sync)")
    s.add_argument("key")
    s.add_argument("--strict", action="store_true", help="also fail on open error findings")
    s = sub.add_parser("unit", help="one unit: place, raw text, base hash, links in and out, bullets, open edit")
    s.add_argument("key")
    s.add_argument("unit")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("edit", help="propose a new raw text for a paragraph or abstract")
    s.add_argument("key")
    s.add_argument("unit")
    _text_source(s)
    s.add_argument("--base", help="base hash the text started from (see `unit`); default: the current one")
    s.add_argument("--allow-anchors", action="store_true", help="let citations, references, macros, ... change")
    s.add_argument("--record", type=Path, metavar="FILE", help="JSON: bullets, style, style_digest, procedure_digest, reviewer, review")
    s = sub.add_parser("edits", help="pending, conflict and last refused edits")
    s.add_argument("key")
    s = sub.add_parser("bullets", help="set, show or accept the draft bullets of a unit")
    s.add_argument("key")
    s.add_argument("unit")
    g = _text_source(s)
    g.add_argument("--from-text", action="store_true", help="store the current raw text as the bullets")
    g.add_argument("--accept", action="store_true", help="record that the author accepts the bullets of --base")
    g.add_argument("--show", action="store_true", help="the bullets, and their base on stderr")
    s.add_argument("--base", help="base of the bullets you have read; --accept needs it")
    s = sub.add_parser("state", help="per paragraph: is the prose missing, current, stale or changed by the author, and why")
    s.add_argument("key")
    s.add_argument("--unit", metavar="U", help="one unit, with the accepted versions of its bullets")
    s.add_argument("--style", help="the style you want: prose of another one is stale")
    s.add_argument("--style-digest", metavar="D", help="the same for the version of the style")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("build", help="write the pending edits into the paper as one commit on the local branch")
    s.add_argument("key")
    s.add_argument("--dry-run", action="store_true", help="print the diff and the edit gates, commit nothing")
    s.add_argument("--only", default="", metavar="UNIT,...", help="build only the edits of these units")
    s.add_argument("--message", default="", help="text for the body of the commit message")
    s.add_argument("--undo", action="store_true", help="revert the newest commit, which must be a build")
    s = sub.add_parser("changes", help="what each snapshot changed, newest first")
    s.add_argument("key")
    s.add_argument("--since", metavar="SHA", help="only the snapshots after this commit")
    s.add_argument("--last", type=int, metavar="N", help=f"default {REPORTED_SNAPSHOTS} without --since")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("map", help="the units in reading order with what they point to and what points to them")
    s.add_argument("key")
    s.add_argument("--section", metavar="RX", help="only units inside a section whose title or label matches")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("refs", help="citation keys: cited together, bridging sections, cited once")
    s.add_argument("key")
    s.add_argument("--key", dest="cite", metavar="K", help="one citation key with its sentences")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("literature", help="cited papers with their Zotero item, index state and review claims, and the findings across papers")
    s.add_argument("key")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--key", dest="cite", metavar="K", help="one citation key or DOI")
    g.add_argument("--section", metavar="RX", help="only papers cited in a section whose title or label matches")
    g.add_argument("--findings", action="store_true", help="the closest papers and the findings across papers, for the positioning table")
    s.add_argument("--find", metavar="TEXT", help="with --key: passages of the index for these words, else the review claims")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("ingest", help="take in literature review notes, a file or a folder (form: docs/LITERATURE.md)")
    s.add_argument("key")
    s.add_argument("path", type=Path)
    g = s.add_mutually_exclusive_group()
    g.add_argument("--check", action="store_true", help="only say what is wrong, store nothing")
    g.add_argument("--remove", action="store_true", help="take the stored notes of this path out again")
    s = sub.add_parser("context", help="everything needed to rewrite one paragraph or the abstract")
    s.add_argument("key")
    s.add_argument("unit")
    s.add_argument("--for-writer", action="store_true", help="one text for a writer: bullets, links, target of the style, samples")
    _style(s)
    _exclusions(s)
    s.add_argument("--part", choices=PARTS, help="default: from the section titles")
    s.add_argument("--move", help="default: from cue words in the bullets")
    s.add_argument("--no-exemplars", action="store_true", help="leave the sample paragraphs out")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("phrases", help="how the sentences of each prose paragraph are built, next to a style")
    s.add_argument("key")
    s.add_argument("unit", nargs="?")
    _style(s)
    s.add_argument("--json", action="store_true")
    c = sub.add_parser("corpus", help="published paragraphs of a style as a second vault").add_subparsers(dest="action", required=True)
    s = c.add_parser("build", help="make the vault, its search index and the profile of the style")
    s.add_argument("--style", required=True)
    s.add_argument("--papers", type=Path, required=True, help="folder with the reference papers (.pdf, or .txt with # headings)")
    s.add_argument("--out", type=Path, required=True, help="folder of the corpus, outside every git repository")
    s = c.add_parser("find", help="the paragraphs that fit a part and a move")
    s.add_argument("--corpus", type=Path, help="default: style_corpus of --paper")
    s.add_argument("--part", choices=(*PARTS, "unknown"))
    s.add_argument("--move")
    s.add_argument("--like", metavar="TEXT|UNIT", help="a text, or a unit of --paper")
    s.add_argument("--paper", metavar="KEY", help="the paper of the config that a unit in --like belongs to")
    _exclusions(s)
    s.add_argument("-n", type=int, default=2)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("prepare", help="give every marked paragraph of a bullet draft its own block in the work clone")
    s.add_argument("key")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--report-only", action="store_true", help="print the report, write nothing")
    g.add_argument("--undo", action="store_true", help="restore the bytes from before the preparation")
    g.add_argument("--reassign", action="store_true", help="a prepared file was changed before its sync: let the ids follow the "
                   "text; the bullets of the split paragraphs have to be accepted again")
    s = sub.add_parser("mcp", help="MCP server on stdin and stdout for a writing agent")
    s.add_argument("--config", type=Path, default=argparse.SUPPRESS)
    return p


def _style(s: argparse.ArgumentParser) -> None:
    s.add_argument("--corpus", type=Path, help="style corpus (default: style_corpus in the config)")
    s.add_argument("--style", help="name of the style (default: style in the config, else the only one of the corpus)")


def _exclusions(s: argparse.ArgumentParser) -> None:
    s.add_argument("--exclude-paper", action="append", default=[], metavar="P", help="no sample from this paper, e.g. the one being written")
    s.add_argument("--split-plan", type=Path, metavar="FILE", help="JSON {split: [papers]}; needs --allow")
    s.add_argument("--allow", action="append", default=[], metavar="SPLIT", help="samples only from papers of this split")


def _text_source(s: argparse.ArgumentParser):
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--file", type=Path)
    g.add_argument("--stdin", action="store_true")
    return g


def _given_text(a: argparse.Namespace) -> str:
    """The text of --file or --stdin; bytes that are not UTF-8 are an error, never replaced."""
    return (sys.stdin.buffer.read() if a.stdin else a.file.read_bytes()).decode("utf-8")


def _sync(cfg: Config, a: argparse.Namespace) -> int:
    r = sync_paper(cfg, a.key, force=a.force, fetch=not a.no_fetch)
    print(f"{r.key} {r.sha[:7]} changed={'yes' if r.changed else 'no'} "
          f"written={len(r.write.written)} findings_open={r.findings_open}")
    return 0


def _todos(conn: sqlite3.Connection, a: argparse.Namespace) -> int:
    rows = conn.execute("SELECT file, line, state, text FROM todos ORDER BY file, line, id").fetchall()
    for state, title in _TODO_STATES:
        print(f"{title}:")
        mine = [r for r in rows if r["state"] == state]
        for r in mine:
            print(f"  {r['file']}:{r['line']} {' '.join((r['text'] or '').split())}")
        if not mine:
            print("  none")
    return 0


def _search(conn: sqlite3.Connection, a: argparse.Namespace) -> int:
    hits = search(conn, a.query)
    for h in hits:
        print(f"{h['owner_id']} {h['kind']} {' '.join(h['snippet'].split())}")
    return 0 if hits else 1


def _dismiss(conn: sqlite3.Connection, a: argparse.Namespace) -> int:
    r = execute(conn, DismissFinding(a.fp, a.reason), actor(), "cli")
    if r.status == "rejected":
        print(f"papergraph: cannot dismiss {a.fp}: {r.reason}", file=sys.stderr)
        return 1
    print(f"dismissed {a.fp}")
    return 0


def _show(conn: sqlite3.Connection, a: argparse.Namespace) -> int:
    file, _, line_s = a.location.rpartition(":")
    if not file or not line_s.isdigit():
        print(f"papergraph: expected FILE:LINE, got {a.location!r}", file=sys.stderr)
        return 2
    line = int(line_s)
    units = {u["id"]: u for u in current_units(conn)}
    out = [f"{u['id']} {u['kind']} {u['file']}:{u['line_start']}-{u['line_end']}" for u in units.values()
           if u["file"] == file and u["line_start"] is not None and u["line_start"] <= line <= u["line_end"]]
    out += [f"{s['id']} sentence {file}:{s['line']}-{s['line']}" for s in current_sentences(conn)
            if s["line"] == line and units[s["unit_id"]]["file"] == file]
    for row in out:
        print(row)
    return 0 if out else 1


def _check(cfg: Config, a: argparse.Namespace) -> int:
    path = cfg.db_path(a.key)
    if not path.is_file():
        print(f"papergraph: {a.key}: no database at {path}; run sync first", file=sys.stderr)
        return 2
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        violations = check_invariants(conn, cfg.vault_path(a.key), Mirror(cfg.mirror_path(a.key)),
                                      cfg.papers[a.key], cfg.state_dir)
        findings = conn.execute("SELECT rule, severity, file, line, message FROM findings WHERE status='open' "
                                "ORDER BY coalesce(file, ''), coalesce(line, 0), rule").fetchall()
    finally:
        conn.close()
    for v in violations:
        print(f"VIOLATION {v.code} {v.detail}")
    for f in findings:
        print(f"{f['rule']} {f['file']}:{f['line']} {f['message']}")
    print(f"check: {len(violations)} violations, {len(findings)} open findings")
    if violations or (a.strict and any(f["severity"] == "error" for f in findings)):
        return 1
    return 0


def _show_answer(a: argparse.Namespace, data: dict, lines: Callable[[dict], list[str]]) -> int:
    print(json.dumps(data, ensure_ascii=False, indent=2) if a.json else "\n".join(lines(data)))
    return 0


def _ask(conn: sqlite3.Connection, paper: PaperConfig, a: argparse.Namespace) -> int:
    """`unit`, `context`, `map`, `refs` and `state`: a question of papergraph.query."""
    try:
        if a.command == "state":
            if (problem := index_problem(conn)) is not None:
                print(f"papergraph: the search index is out of date since {problem['first']['at']}: use file search", file=sys.stderr)
            return _show_answer(a, state_data(conn, paper, a.unit, style=a.style, style_digest=a.style_digest), state_lines)
        if a.command == "map":
            return _show_answer(a, map_data(conn, paper, a.section), map_lines)
        if a.command == "refs":
            return _show_answer(a, refs_data(conn, paper, a.cite), refs_lines)
        if a.command == "phrases":
            corpus, style = style_of(paper, a.corpus, a.style)
            return _show_answer(a, phrases_data(conn, paper, a.unit, load_profile(corpus, style) if corpus else None), phrases_lines)
        if a.command == "context" and a.for_writer:
            from papergraph.corpus import allowed_papers
            papers = allowed_papers(style_of(paper, a.corpus)[0], a.exclude_paper, a.split_plan, a.allow)
            return _show_answer(a, writer_data(conn, paper, a.unit, corpus=a.corpus, style=a.style, papers=papers, part=a.part,
                                               move=a.move, samples=0 if a.no_exemplars else 2), writer_lines)
        return _show_answer(a, (unit_data if a.command == "unit" else context_data)(conn, paper, a.unit), unit_lines)
    except LookupError as e:
        print(f"papergraph: {e}", file=sys.stderr)
        return 1


def _literature(conn: sqlite3.Connection, cfg: Config, a: argparse.Namespace) -> int:
    if a.findings:
        if a.find:
            raise ValueError("--find needs --key")
        return _show_answer(a, positioning_data(conn, cfg.papers[a.key]), positioning_lines)
    try:
        library = Library(cfg.zotero_dir, cfg.zotpilot_chroma)
        return _show_answer(a, literature_data(conn, cfg.papers[a.key], library, a.cite, a.section, a.find), literature_lines)
    except LookupError as e:
        print(f"papergraph: {e}", file=sys.stderr)
        return 1


def _ingest(cfg: Config, a: argparse.Namespace) -> int:
    status, lines = ingest_reviews(cfg, a.key, a.path, "cli", check=a.check, remove=a.remove)
    print("\n".join(lines), file=sys.stderr if status == "rejected" else sys.stdout)
    return 1 if status == "rejected" else 0


def _corpus(a: argparse.Namespace) -> int:
    """`corpus build` and `corpus find`. The config is read only for --paper."""
    from papergraph.corpus import allowed_papers, build, find, found_lines
    if a.action == "build":
        r = build(a.papers, a.out, a.style)
        for paper, parts in r["counts"].items():
            print(f"{paper}: {sum(parts.values())} paragraphs ({', '.join(f'{p} {n}' for p, n in parts.items())})")
        print("moves: " + ", ".join(f"{m} {n}" for m, n in r["moves"].items()))
        print(f"{r['paragraphs']} paragraphs in {r['out']}, skipped by name: {', '.join(r['skipped']) or 'none'}")
        for name in r["empty"]:
            print(f"papergraph: warning: no paragraph found in {name}", file=sys.stderr)
        if r["index"]:
            print(f"papergraph: warning: no search index: {r['index']}", file=sys.stderr)
        return 0
    corpus, like = a.corpus, a.like
    if a.paper:
        cfg = load_config(a.config)
        if a.paper not in cfg.papers:
            raise ValueError(f"unknown paper {a.paper!r}")
        corpus = corpus or cfg.papers[a.paper].style_corpus
        if like and cfg.db_path(a.paper).is_file():
            conn = connect(cfg.db_path(a.paper))
            try:
                like = like_text(conn, like)
            finally:
                conn.close()
    if corpus is None:
        raise ValueError("name the corpus with --corpus, or a paper with style_corpus in its config")
    if like and re.fullmatch(r"u\d+", like):
        raise ValueError(f"{like} is no unit that can be read: name its paper with --paper")
    found = find(corpus, part=a.part, move=a.move, like=like, papers=allowed_papers(corpus, a.exclude_paper, a.split_plan, a.allow), n=a.n)
    print(json.dumps(found, ensure_ascii=False, indent=2) if a.json else "\n".join(found_lines(found)))
    return 0 if found else 1


def _edits(conn: sqlite3.Connection, a: argparse.Namespace) -> int:
    rows = edits_data(conn)
    for e in rows:
        print(f"{e['id']} {e['unit_id']} {e['status']} {e['origin']}" + (f": {e['reason']}" if e["reason"] else ""))
    if not rows:
        print("none")
    return 0


def _changes(conn: sqlite3.Connection, a: argparse.Namespace) -> int:
    last = a.last if a.last is not None or a.since else REPORTED_SNAPSHOTS
    changes = snapshot_changes(conn, last=last, since=a.since)
    print(json.dumps(changes, ensure_ascii=False, indent=2) if a.json else "\n".join(change_lines(changes)))
    return 0


_QUERIES = {"todos": _todos, "search": _search, "dismiss": _dismiss, "show": _show, "edits": _edits, "changes": _changes}


def _write(cfg: Config, a: argparse.Namespace) -> int:
    """`edit` and `bullets`: one command, under the sync lock, with the vault brought in step."""
    conn = connect(cfg.db_path(a.key))
    try:
        row = conn.execute("SELECT body FROM bullets WHERE unit_id=?", (a.unit,)).fetchone()
        seen = bullets_base(row[0] if row else None)   # before the vault is read: its newer bullets are kept beside these
        if a.command == "bullets" and a.show:
            print(row[0] if row else "")
            print(f"base {seen}", file=sys.stderr)
            return 0
    finally:
        conn.close()
    if a.command == "bullets" and a.accept and not a.base:
        raise ValueError("--accept needs --base, the base of the bullets that were read; `bullets --show` prints both")
    text = _given_text(a) if a.stdin or a.file else None
    record = review_record(json.loads(a.record.read_text(encoding="utf-8"))) if getattr(a, "record", None) else None

    def make(conn: sqlite3.Connection):
        raw = unit_raw(conn, a.unit)
        if a.command == "edit":
            return ProposeEdit(a.unit, text, a.base or raw_hash(raw or ""), "cli", a.allow_anchors, record)
        if a.accept:
            return AcceptBullets(a.unit, a.base)
        if a.from_text and raw is None:
            raise ValueError(f"{a.unit} is not a live paragraph or abstract")
        return SetBullets(a.unit, raw if a.from_text else text, a.base or seen)
    status, reason = run_command(cfg, a.key, make, "cli")
    print(f"{a.unit} {status}" + (f": {reason}" if reason else ""), file=sys.stderr if status == "rejected" else sys.stdout)
    return 1 if status == "rejected" else 0


def _build(cfg: Config, a: argparse.Namespace) -> int:
    report = build_paper(cfg, a.key, dry_run=a.dry_run, only=tuple(u for u in a.only.split(",") if u),
                         message=a.message, undo=a.undo)
    print("\n".join(report.lines))
    return report.code


def _prepare(cfg: Config, a: argparse.Namespace) -> int:
    from papergraph.prepare import prepare_paper
    code, lines = prepare_paper(cfg, a.key, report_only=a.report_only, undo=a.undo, reassign=a.reassign)
    print("\n".join(lines))
    return code


def main(argv: list[str] | None = None) -> int:
    a = _parser().parse_args(argv)
    try:
        return _main(a)
    except Locked:
        print(f"papergraph: {a.key}: another sync is running", file=sys.stderr)
        return EX_TEMPFAIL
    except Exception as e:
        print(f"papergraph: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


def _main(a: argparse.Namespace) -> int:
    if a.command == "corpus":
        return _corpus(a)
    try:
        cfg = load_config(a.config)
    except FileNotFoundError:
        print(f"papergraph: config not found: {a.config}", file=sys.stderr)
        return 2
    if a.command == "mcp":
        try:
            from papergraph.mcp_server import make_server
        except ModuleNotFoundError as e:
            print(f"papergraph: {e}; the server needs the extra: pip install 'papergraph[mcp]'", file=sys.stderr)
            return 1
        make_server(cfg).run("stdio")
        return 0
    if a.key not in cfg.papers:
        print(f"papergraph: unknown paper {a.key!r} (known: {', '.join(sorted(cfg.papers)) or 'none'})",
              file=sys.stderr)
        return 2
    if a.command == "sync":
        return _sync(cfg, a)
    if a.command == "check":
        return _check(cfg, a)
    if a.command == "prepare":
        return _prepare(cfg, a)
    if a.command == "serve":
        path = cfg.db_path(a.key)
        if not path.is_file():
            print(f"papergraph: {a.key}: no database at {path}; run sync first", file=sys.stderr)
            return 2
        connect(path).close()   # bring an older database up to the current schema before read-only use
        return serve(path, cfg.papers[a.key], a.host, a.port, Mirror(cfg.mirror_path(a.key)),
                     cfg.state_dir / "cache" / "preview", cfg.vault_path(a.key).name,
                     None if a.read_only else web_actions(cfg, a.key),
                     Library(cfg.zotero_dir, cfg.zotpilot_chroma, cfg.zotero_attachments), cfg.vault_path(a.key))
    if not cfg.db_path(a.key).is_file():
        print(f"papergraph: {a.key}: no database at {cfg.db_path(a.key)}; run sync first", file=sys.stderr)
        return 2
    if a.command == "build":
        return _build(cfg, a)
    if a.command in ("edit", "bullets"):
        return _write(cfg, a)
    if a.command == "ingest":
        return _ingest(cfg, a)
    conn = connect(cfg.db_path(a.key))
    try:
        if a.command in ("unit", "context", "map", "refs", "state", "phrases"):
            return _ask(conn, cfg.papers[a.key], a)
        if a.command == "literature":
            return _literature(conn, cfg, a)
        return _QUERIES[a.command](conn, a)
    finally:
        conn.close()
