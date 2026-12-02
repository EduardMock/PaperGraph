"""Graph viewer: `papergraph serve KEY` serves one page and its JSON on 127.0.0.1.

The page is reached through an SSH tunnel or the tailnet. GET requests read the SQLite state
read-only. The one write is POST /api/note, which goes through the command layer like any other
edit; `--read-only` turns it off.
"""
from __future__ import annotations

import errno
import json
import re
import sqlite3
import sys
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from papergraph.config import PaperConfig
from papergraph.gitmirror import Mirror
from papergraph.preview import image, resolve_graphic, table_rows
from papergraph.store import current_snapshot
from papergraph.texlex import lex
from papergraph.textnorm import text_hash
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


SaveNote = Callable[[str, str, "str | None"], "tuple[str, str | None]"]
_MAX_BODY = 200_000


def graph_data(conn: sqlite3.Connection, paper: PaperConfig, vault: str | None = None,
               editable: bool = False) -> dict:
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
            "note_hash": text_hash(v.notes[u["id"]]) if u["id"] in v.notes else None,
            "images": len(json.loads(u["extra"] or "{}").get("graphics") or []) if u["kind"] in _FLOAT_KINDS else 0,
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

    return {"paper": paper.key, "sha": v.sha, "main": paper.main, "vault": vault, "editable": editable,
            "nodes": list(nodes.values()), "edges": list(edges.values())}


def unit_data(conn: sqlite3.Connection, paper: PaperConfig, uid: str, mirror: Mirror | None = None) -> dict | None:
    """Everything the detail panel shows for one unit: full plain text, and for a float its full
    caption, its image list and, for a table, the parsed rows. None for an unknown or retired id."""
    u = conn.execute("SELECT * FROM units WHERE id = ? AND retired_snapshot IS NULL", (uid,)).fetchone()
    if u is None:
        return None
    out: dict = {"id": uid, "kind": u["kind"], "text": "", "caption": "", "images": 0, "rows": [], "src": None}
    if u["kind"] in ("paragraph", "abstract"):
        out["text"] = _plain(u["text_plain"])
    if u["kind"] in _FLOAT_KINDS:
        cap = conn.execute(
            "SELECT text_plain FROM units WHERE kind = 'caption' AND retired_snapshot IS NULL AND file = ? "
            "AND start_off >= ? AND start_off < ? ORDER BY start_off LIMIT 1",
            (u["file"], u["start_off"], u["end_off"])).fetchone()
        out["caption"] = _plain(cap["text_plain"]) if cap is not None else ""
        extra = json.loads(u["extra"] or "{}")
        out["src"] = extra.get("src")
        out["images"] = len(extra.get("graphics") or [])
        snap = current_snapshot(conn)
        if mirror is not None and snap is not None:
            try:
                lx = lex(mirror.read(snap["sha"], u["file"]))
                out["rows"] = table_rows(lx.masked[u["start_off"]:u["end_off"]])
            except (FileNotFoundError, RuntimeError):
                pass
    return out


def image_data(conn: sqlite3.Connection, uid: str, index: int, mirror: Mirror,
               cache_dir: Path | None) -> tuple[bytes, str] | None:
    """The `index`-th graphic of a live float at the current snapshot, browser-ready."""
    u = conn.execute("SELECT extra FROM units WHERE id = ? AND retired_snapshot IS NULL", (uid,)).fetchone()
    snap = current_snapshot(conn)
    if u is None or snap is None:
        return None
    graphics = json.loads(u["extra"] or "{}").get("graphics") or []
    if not 0 <= index < len(graphics):
        return None
    path = resolve_graphic(graphics[index], mirror.ls(snap["sha"]))
    if path is None:
        return None
    try:
        return image(mirror.read_bytes(snap["sha"], path), path, cache_dir)
    except FileNotFoundError:
        return None


def _page() -> bytes:
    return files("papergraph").joinpath("web/graph.html").read_bytes()


def make_server(db_path: Path, paper: PaperConfig, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
                mirror: Mirror | None = None, cache_dir: Path | None = None,
                vault: str | None = None, save_note: SaveNote | None = None) -> ThreadingHTTPServer:
    """`save_note(owner_id, body, base_hash)` makes notes editable; without it the server is read-only."""
    page = _page()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes, ctype: str, cache: str = "no-store") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: object | None) -> None:
            if data is None:
                self._send(404, b"not found", "text/plain")
            else:
                self._send(200, json.dumps(data).encode(), "application/json")

        def do_GET(self) -> None:  # noqa: N802
            url = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            if url.path in ("/", "/index.html"):
                return self._send(200, page, "text/html; charset=utf-8")
            if url.path not in ("/api/graph", "/api/unit", "/api/image"):
                return self._send(404, b"not found", "text/plain")
            conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            try:
                if url.path == "/api/graph":
                    self._json(graph_data(conn, paper, vault, save_note is not None))
                elif url.path == "/api/unit":
                    self._json(unit_data(conn, paper, q.get("id", ""), mirror))
                else:
                    idx = q.get("i", "0")
                    got = (image_data(conn, q.get("id", ""), int(idx), mirror, cache_dir)
                           if mirror is not None and idx.isdigit() else None)
                    if got is None:
                        self._send(404, b"not found", "text/plain")
                    else:   # the URL carries the commit sha, so the image for it never changes
                        self._send(200, got[0], got[1], "private, max-age=86400" if q.get("v") else "no-store")
            finally:
                conn.close()

        def do_POST(self) -> None:  # noqa: N802
            if urlsplit(self.path).path != "/api/note" or save_note is None:
                return self._send(404, b"not found", "text/plain")
            origin = self.headers.get("Origin")
            if origin is not None and urlsplit(origin).netloc != self.headers.get("Host"):
                return self._send(403, b"cross-origin request refused", "text/plain")
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                return self._send(415, b"send application/json", "text/plain")
            try:
                length = int(self.headers.get("Content-Length", ""))
                if not 0 < length <= _MAX_BODY:
                    raise ValueError
                data = json.loads(self.rfile.read(length))
                owner, body, base = data["id"], data["body"], data.get("base_hash")
                if not isinstance(owner, str) or not isinstance(body, str) or not isinstance(base, (str, type(None))):
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                return self._send(400, b"bad request", "text/plain")
            try:
                status, reason = save_note(owner, body, base)
            except ValueError as e:
                return self._send(400, str(e).encode(), "text/plain")
            except Exception as e:   # e.g. a sync holds the lock
                return self._send(503, f"{type(e).__name__}: {e}".encode(), "text/plain")
            self._json({"status": status, "reason": reason})

        def log_message(self, fmt: str, *args) -> None:  # quiet; errors still reach stderr
            pass

    return ThreadingHTTPServer((host, port), Handler)


def serve(db_path: Path, paper: PaperConfig, host: str, port: int,
          mirror: Mirror | None = None, cache_dir: Path | None = None,
          vault: str | None = None, save_note: SaveNote | None = None) -> int:
    try:
        server = make_server(db_path, paper, host, port, mirror, cache_dir, vault, save_note)
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            print(f"papergraph: port {port} on {host} is in use; pick another with --port (0 = any free port)",
                  file=sys.stderr)
            return 1
        raise
    real_port = server.server_address[1]
    print(f"papergraph: serving {paper.key} on http://{host}:{real_port}  (Ctrl-C to stop)")
    sys.stdout.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
