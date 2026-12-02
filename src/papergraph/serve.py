"""Read-only graph viewer: `papergraph serve KEY` serves one page and its JSON on 127.0.0.1.

The page is reached through an SSH tunnel. Every request reads the SQLite state read-only, so a
sync running at the same time is picked up on reload and nothing here can change the state.
"""
from __future__ import annotations

import errno
import json
import re
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path

from papergraph.config import PaperConfig
from papergraph.vault.render import _FLOAT_KINDS, _first_words, _plain, _View

_SI = re.compile(r"^(Figure|Table) S(\d+)$")
_SHOWN = ("section", "abstract", "paragraph") + _FLOAT_KINDS
DEFAULT_PORT = 8770 


def _owner(units: list[sqlite3.Row], file: str | None, line: int | None) -> str | None:
    """The innermost shown unit of `file` whose line range covers `line`."""
    best = None
    for u in units:
        if u["file"] != file or line is None or u["line_start"] is None:
            continue
        if u["line_start"] <= line <= (u["line_end"] or u["line_start"]):
            if best is None or (u["line_end"] - u["line_start"]) < (best["line_end"] - best["line_start"]):
                best = u
    return best["id"] if best is not None else None


def graph_data(conn: sqlite3.Connection, paper: PaperConfig) -> dict:
    """Nodes (sections, abstract, paragraphs, floats) and edges (\\ref and SI mentions) of the
    current snapshot, with findings, todos and notes attached to the unit they sit in."""
    v = _View(conn, paper)
    shown = [u for u in v.live if u["kind"] in _SHOWN]
    ids = {u["id"] for u in shown}
    # captions carry the refs of their float
    caption_float: dict[str, str] = {}
    floats = [u for u in v.live if u["kind"] in _FLOAT_KINDS]
    for c in (u for u in v.live if u["kind"] == "caption"):
        for f in floats:
            if f["file"] == c["file"] and f["start_off"] <= c["start_off"] < f["end_off"]:
                caption_float[c["id"]] = f["id"]
    si_floats: dict[tuple[str, int], str] = {}
    for kind in _FLOAT_KINDS:
        sis = [f for f in floats if f["file"] != paper.main and f["kind"] == kind]
        for n, f in enumerate(sis, 1):
            si_floats[(kind, n)] = f["id"]

    nodes: dict[str, dict] = {}
    for u in shown:
        if u["kind"] == "section":
            title = _plain(u["title"]) or "(untitled)"
        elif u["kind"] in _FLOAT_KINDS:
            title = v.float_name(u)
        elif u["kind"] == "abstract":
            title = "Abstract"
        else:
            title = _first_words(u["text_plain"])
        parent = u["parent_id"]
        nodes[u["id"]] = {
            "id": u["id"], "kind": u["kind"], "file": u["file"], "main": u["file"] == paper.main,
            "parent": parent if parent in ids else None, "level": u["level"], "label": u["label"],
            "title": title, "line": u["line_start"], "line_end": u["line_end"], "words": u["words"] or 0,
            "total_words": v.total_words(u["id"]) if u["kind"] == "section" else None,
            "target": v.word_target(u["id"]) if u["kind"] == "section" else None,
            "path": v.path(u) if u["kind"] == "section" or u["kind"] in _FLOAT_KINDS else None,
            "note": (v.notes.get(u["id"]) or "").strip(), "findings": [], "todos": [], "cites": [],
        }

    edges: dict[tuple[str, str, str], dict] = {}
    for uid, refs in v.unit_refs.items():
        src = caption_float.get(uid, uid)
        if src not in nodes:
            continue
        for r in refs:
            dst = None
            if r["kind"] == "cite":
                if r["target"] not in nodes[src]["cites"]:
                    nodes[src]["cites"].append(r["target"])
                continue
            if r["kind"] == "ref":
                t = v.resolve(r["target"], nodes[src]["file"])
                dst = t["id"] if t is not None else None
            elif r["kind"] == "si":
                m = _SI.match(r["target"])
                if m:
                    dst = si_floats.get((m.group(1).lower(), int(m.group(2))))
            if dst in nodes and dst != src:
                edges.setdefault((src, dst, r["kind"]), {"source": src, "target": dst, "kind": r["kind"]})

    for f in v.findings:
        if f["status"] != "open":
            continue
        uid = f["unit_id"] if f["unit_id"] in nodes else _owner(shown, f["file"], f["line"])
        if uid in nodes:
            nodes[uid]["findings"].append({"rule": f["rule"], "severity": f["severity"],
                                           "line": f["line"], "message": f["message"]})
    for t in v.todos:
        uid = _owner(shown, t["file"], t["line"])
        if uid in nodes:
            nodes[uid]["todos"].append({"state": t["state"], "line": t["line"], "text": _plain(t["text"])})

    return {"paper": paper.key, "sha": v.sha, "main": paper.main,
            "nodes": list(nodes.values()), "edges": list(edges.values())}


def _page() -> bytes:
    return files("papergraph").joinpath("web/graph.html").read_bytes()


def make_server(db_path: Path, paper: PaperConfig, host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    page = _page()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            route = self.path.split("?", 1)[0]
            if route in ("/", "/index.html"):
                self._send(200, page, "text/html; charset=utf-8")
            elif route == "/api/graph":
                conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
                conn.row_factory = sqlite3.Row
                try:
                    body = json.dumps(graph_data(conn, paper)).encode()
                finally:
                    conn.close()
                self._send(200, body, "application/json")
            else:
                self._send(404, b"not found", "text/plain")

        def log_message(self, fmt: str, *args) -> None:  # quiet; errors still reach stderr
            pass

    return ThreadingHTTPServer((host, port), Handler)


def serve(db_path: Path, paper: PaperConfig, host: str, port: int) -> int:
    try:
        server = make_server(db_path, paper, host, port)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            print(f"papergraph: port {port} on {host} is in use; pick another with --port (0 = any free port)",
                  file=sys.stderr)
            return 1
        raise
    real_port = server.server_address[1]
    print(f"papergraph: serving {paper.key} on http://{host}:{real_port}  (Ctrl-C to stop)")
    print(f"  from your laptop: ssh -N -L {real_port}:127.0.0.1:{real_port} <server>  then open http://localhost:{real_port}")
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
