"""Command line: `papergraph sync|todos|search|dismiss|show|check|serve`."""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

from papergraph.commands import DismissFinding, execute
from papergraph.config import Config, load_config
from papergraph.db import connect
from papergraph.gitmirror import Mirror
from papergraph.invariants import check_invariants
from papergraph.literature import Library
from papergraph.serve import DEFAULT_PORT, serve, web_actions
from papergraph.store import current_sentences, current_units, search
from papergraph.sync import Locked, actor, sync_paper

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
    s = sub.add_parser("serve", help="read-only graph page for an SSH tunnel")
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
    return p


def _sync(cfg: Config, a: argparse.Namespace) -> int:
    try:
        r = sync_paper(cfg, a.key, force=a.force, fetch=not a.no_fetch)
    except Locked:
        print(f"papergraph: {a.key}: another sync is running", file=sys.stderr)
        return EX_TEMPFAIL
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


_QUERIES = {"todos": _todos, "search": _search, "dismiss": _dismiss, "show": _show}


def main(argv: list[str] | None = None) -> int:
    a = _parser().parse_args(argv)
    try:
        return _main(a)
    except Exception as e:
        print(f"papergraph: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


def _main(a: argparse.Namespace) -> int:
    try:
        cfg = load_config(a.config)
    except FileNotFoundError:
        print(f"papergraph: config not found: {a.config}", file=sys.stderr)
        return 2
    if a.key not in cfg.papers:
        print(f"papergraph: unknown paper {a.key!r} (known: {', '.join(sorted(cfg.papers)) or 'none'})",
              file=sys.stderr)
        return 2
    if a.command == "sync":
        return _sync(cfg, a)
    if a.command == "check":
        return _check(cfg, a)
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
    conn = connect(cfg.db_path(a.key))
    try:
        return _QUERIES[a.command](conn, a)
    finally:
        conn.close()
