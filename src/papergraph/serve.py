"""Graph viewer: `papergraph serve KEY` serves one page and its JSON on 127.0.0.1.

The page is reached through an SSH tunnel or the tailnet. GET requests read the SQLite state
read-only. Writes (notes, flags, links) are POSTs that go through the command layer like any other
edit; `--read-only` turns it off.
"""
from __future__ import annotations

import errno
import getpass
import json
import re
import shutil
import sqlite3
import sys
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from papergraph.commands import FLAGS, AddLink, RemoveLink, SetFlag
from papergraph.config import Config, PaperConfig
from papergraph.gitmirror import Mirror
from papergraph.literature import Library, parse_bib, short_authors
from papergraph.preview import image, resolve_graphic, table_rows
from papergraph.store import current_snapshot
from papergraph.texlex import lex
from papergraph.textnorm import text_hash
from papergraph.vaultview import OWN_DIR, list_vault, read_note
from papergraph.vault.render import _FLOAT_KINDS, _first_words, _plain, _safe, _View, section_name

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


Action = Callable[[dict], "tuple[str, str | None]"]
_MAX_BODY = 500_000


def _user() -> str:
    try:
        return getpass.getuser()
    except Exception:   # no passwd entry for this uid
        return ""


def _caption_floats(v: _View) -> dict[str, str]:
    floats = [u for u in v.live if u["kind"] in _FLOAT_KINDS]
    out: dict[str, str] = {}
    for c in (u for u in v.live if u["kind"] == "caption"):
        for f in floats:
            if f["file"] == c["file"] and f["start_off"] <= c["start_off"] < f["end_off"]:
                out[c["id"]] = f["id"]
    return out


def _annotations(conn: sqlite3.Connection) -> tuple[dict[str, str], list[dict]]:
    """The user's flags and links; empty for a database opened before those tables existed."""
    try:
        flags = {r["owner_id"]: r["flag"] for r in conn.execute("SELECT owner_id, flag FROM flags")}
        links = [dict(r) for r in conn.execute("SELECT id, src, dst, label FROM user_links ORDER BY id")]
    except sqlite3.OperationalError:
        return {}, []
    return flags, links


def graph_data(conn: sqlite3.Connection, paper: PaperConfig, vault: str | None = None,
               editable: bool = False, vault_path: str | None = None) -> dict:
    """Nodes (sections, abstract, paragraphs, floats) and edges (\\ref and SI mentions) of the
    current snapshot, with findings, todos and notes attached to the unit they sit in."""
    v = _View(conn, paper)
    shown = [u for u in v.live if u["kind"] in _SHOWN]
    ids = {u["id"] for u in shown}
    floats = [u for u in v.live if u["kind"] in _FLOAT_KINDS]
    caption_float = _caption_floats(v)   # captions carry the refs of their float
    si_floats: dict[tuple[str, int], str] = {}
    for kind in _FLOAT_KINDS:
        sis = [f for f in floats if not v.is_main(f["file"]) and f["kind"] == kind]
        for n, f in enumerate(sis, 1):
            si_floats[(kind, n)] = f["id"]

    nodes: dict[str, dict] = {}
    for u in shown:
        if u["kind"] == "section":
            title = section_name(u["title"])
        elif u["kind"] in _FLOAT_KINDS:
            title = v.float_name(u)
        elif u["kind"] == "abstract":
            title = "Abstract"
        else:
            title = _first_words(u["text_plain"])
        parent = u["parent_id"]
        nodes[u["id"]] = {
            "id": u["id"], "kind": u["kind"], "file": u["file"], "main": v.is_main(u["file"]),
            "parent": parent if parent in ids else None, "level": u["level"], "label": u["label"],
            "title": title, "line": u["line_start"], "line_end": u["line_end"], "words": u["words"] or 0,
            "total_words": v.total_words(u["id"]) if u["kind"] == "section" else None,
            "target": v.word_target(u["id"]) if u["kind"] == "section" else None,
            "path": v.path(u),
            "note": (v.notes.get(u["id"]) or "").strip(), "findings": [], "todos": [], "cites": [], "flag": None,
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

    flags, links = _annotations(conn)
    for uid, flag in flags.items():
        if uid in nodes:
            nodes[uid]["flag"] = flag
    return {"paper": paper.key, "sha": v.sha, "main": paper.main, "vault": vault, "vault_path": vault_path, "editable": editable,
            "server_user": _user(),   # for the mount command the page suggests
            "flags": list(FLAGS), "links": [k for k in links if k["src"] in nodes and k["dst"] in nodes],
            "nodes": list(nodes.values()), "edges": list(edges.values())}


def unit_data(conn: sqlite3.Connection, paper: PaperConfig, uid: str, mirror: Mirror | None = None) -> dict | None:
    """Everything the detail panel shows for one unit: full plain text, and for a float its full
    caption, its image list and, for a table, the parsed rows. None for an unknown or retired id."""
    u = conn.execute("SELECT * FROM units WHERE id = ? AND retired_snapshot IS NULL", (uid,)).fetchone()
    if u is None:
        return None
    out: dict = {"id": uid, "kind": u["kind"], "text": "", "caption": "", "images": 0, "rows": [], "src": None}
    if u["kind"] in ("paragraph", "abstract"):
        out["text"] = _safe(u["text_plain"])
    if u["kind"] in _FLOAT_KINDS:
        cap = conn.execute(
            "SELECT text_plain FROM units WHERE kind = 'caption' AND retired_snapshot IS NULL AND file = ? "
            "AND start_off >= ? AND start_off < ? ORDER BY start_off LIMIT 1",
            (u["file"], u["start_off"], u["end_off"])).fetchone()
        out["caption"] = _safe(cap["text_plain"]) if cap is not None else ""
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


def references_data(conn: sqlite3.Connection, paper: PaperConfig, mirror: Mirror | None,
                    library: Library | None) -> dict:
    """Every reference of the paper: entries of its .bib files (the ones sync found) and inline
    \\bibitem entries, joined with where they are cited, the Zotero item and whether its PDF text is
    indexed. Keyed by citation key."""
    v = _View(conn, paper)
    snap = current_snapshot(conn)
    row = conn.execute("SELECT value FROM meta WHERE key='bibliography'").fetchone()
    meta = json.loads(row[0]) if row else {"files": ["references.bib"], "items": {}}
    bib: dict[str, dict[str, str]] = {}
    if mirror is not None and snap is not None:
        for f in meta.get("files", []):
            try:
                for k, e in parse_bib(mirror.read(snap["sha"], f)).items():
                    bib.setdefault(k, e)
            except (FileNotFoundError, RuntimeError):
                pass
    for k, text in (meta.get("items") or {}).items():
        bib.setdefault(k, {"type": "bibitem", "title": text})
    caption_float, shown = _caption_floats(v), {u["id"] for u in v.live if u["kind"] in _SHOWN}
    texts = {r["id"]: r["text_plain"] for r in conn.execute(
        "SELECT id, text_plain FROM sentences WHERE retired_snapshot IS NULL")}

    def top_section(uid: str) -> str:
        u = v.by_id.get(uid)
        while u is not None and u["parent_id"] in v.by_id:
            u = v.by_id[u["parent_id"]]
        return _plain(u["title"]) if u is not None and u["kind"] == "section" and u["title"] else ""

    contexts: dict[str, list[dict]] = {}
    for r in conn.execute("SELECT target, sentence_id FROM refs WHERE kind='cite' ORDER BY id"):
        uid = v.sentence_unit.get(r["sentence_id"], r["sentence_id"])
        uid = caption_float.get(uid, uid)
        if uid not in shown:
            continue
        ctx = {"unit": uid, "section": top_section(uid), "main": v.is_main(v.by_id[uid]["file"]),
               "sentence": _safe(texts.get(r["sentence_id"], ""))}
        if ctx not in contexts.setdefault(r["target"], []):
            contexts[r["target"]].append(ctx)
    keys = set(bib) | set(contexts)
    items = library.items(keys) if library is not None else {}
    indexed = library.indexed() if library is not None else set()
    refs = {}
    for k in sorted(keys, key=str.lower):
        e, z = bib.get(k, {}), items.get(k, {})
        refs[k] = {"key": k, "in_bib": k in bib, "type": e.get("type", ""), "title": e.get("title", ""),
                   "authors": short_authors(e.get("author", "")), "author": e.get("author", ""),
                   "year": e.get("year", ""), "venue": e.get("journal") or e.get("booktitle") or e.get("publisher") or "",
                   "doi": e.get("doi", ""), "url": e.get("url", ""), "contexts": contexts.get(k, []),
                   "zotero": bool(z), "zotero_key": z.get("zotero_key"), "uri": z.get("uri"), "pdf_uri": z.get("pdf_uri"), "has_pdf": bool(z.get("has_pdf")),
                   "abstract": z.get("abstract", ""), "indexed": k in indexed}
    return {"sha": v.sha, "refs": refs, "zotero_available": library is not None and bool(items or indexed)}


def web_actions(cfg: Config, key: str) -> dict[str, Action]:
    """The edits the page may make; each goes through the command layer under the sync lock."""
    from papergraph.sync import edit_note, save_own, web_command   # sync imports the vault writer; keep serve light

    def text(d: dict, k: str, optional: bool = False) -> str | None:
        val = d.get(k)
        if val is None and optional:
            return None
        if not isinstance(val, str):
            raise ValueError(f"{k} must be text")
        return val

    return {
        "note": lambda d: edit_note(cfg, key, text(d, "id"), text(d, "body"), text(d, "base_hash", True)),
        "flag": lambda d: web_command(cfg, key, SetFlag(text(d, "id"), text(d, "flag", True))),
        "link": lambda d: web_command(cfg, key, AddLink(text(d, "src"), text(d, "dst"), text(d, "label", True) or "")),
        "unlink": lambda d: web_command(cfg, key, RemoveLink(text(d, "id"))),
        "vault/save": lambda d: save_own(cfg, key, text(d, "path"), text(d, "content"), text(d, "base_sha", True)),
    }


_WEB = files("papergraph").joinpath("web")
_STATIC_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_CTYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
           ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon", ".woff2": "font/woff2", ".woff": "font/woff",
           ".json": "application/json", ".map": "application/json", ".webmanifest": "application/manifest+json"}


def _page() -> bytes:
    return _WEB.joinpath("index.html").read_bytes()


def _static(route: str) -> tuple[bytes, str] | None:
    """A file of the built page: /<name> or /assets/<name>, plain names only."""
    parts = route.strip("/").split("/")
    if len(parts) > 2 or (len(parts) == 2 and parts[0] != "assets") or not all(_STATIC_NAME.match(x) for x in parts):
        return None
    ctype = _CTYPES.get(Path(parts[-1]).suffix.lower())
    target = _WEB.joinpath(*parts)
    if ctype is None or not target.is_file():
        return None
    return target.read_bytes(), ctype


def make_server(db_path: Path, paper: PaperConfig, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
                mirror: Mirror | None = None, cache_dir: Path | None = None,
                vault: str | None = None, actions: dict[str, Action] | None = None,
                library: Library | None = None, vault_dir: Path | None = None) -> ThreadingHTTPServer:
    """`actions` (see web_actions) makes the page editable; without them the server is read-only.
    `vault` is the vault's name (for obsidian:// links), `vault_dir` its folder (for the vault view)."""
    actions = actions or {}
    ref_cache: dict[str, dict] = {}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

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

        def _db(self) -> sqlite3.Connection:
            conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            return conn

        def _file(self, path: Path, ctype: str) -> None:
            """Stream a file from disk (a PDF from the Zotero folders)."""
            size = path.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", "inline")
            self.send_header("Cache-Control", "private, max-age=3600")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            with path.open("rb") as fh:
                shutil.copyfileobj(fh, self.wfile, 256 * 1024)

        def do_GET(self) -> None:  # noqa: N802
            url = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            route = url.path
            if route in ("/", "/index.html"):
                return self._send(200, _page(), "text/html; charset=utf-8")
            if not route.startswith("/api/"):
                got = _static(route)
                if got is None:
                    return self._send(404, b"not found", "text/plain")
                return self._send(200, got[0], got[1],
                                  "public, max-age=31536000, immutable" if route.startswith("/assets/") else "no-cache")
            name = route[5:]
            try:
                if name == "passages":
                    return self._json({"passages": library.passages(q.get("key", ""), q.get("q", "")) if library else []})
                if name == "zotero/item":
                    return self._json(library.item(q.get("key", "")) if library else None)
                if name == "zotero/file":
                    got = library.attachment_file(q.get("key", "")) if library else None
                    return self._file(*got) if got else self._send(404, b"not on this machine", "text/plain")
                if name == "vault/note":
                    return self._json(read_note(vault_dir, q.get("path", "")) if vault_dir else None)
                if name not in ("graph", "unit", "image", "refs", "vault"):
                    return self._send(404, b"not found", "text/plain")
                conn = self._db()
                try:
                    if name == "graph":
                        self._json(graph_data(conn, paper, vault, bool(actions), str(vault_dir) if vault_dir else None))
                    elif name == "unit":
                        self._json(unit_data(conn, paper, q.get("id", ""), mirror))
                    elif name == "vault":
                        owners = {r["path"]: r["owner_id"] for r in conn.execute("SELECT path, owner_id FROM vault_files")}
                        self._json(list_vault(vault_dir, owners) if vault_dir else {"files": [], "own_dir": OWN_DIR})
                    elif name == "refs":
                        snap = current_snapshot(conn)
                        sha = snap["sha"] if snap is not None else ""
                        if sha not in ref_cache:
                            ref_cache.clear()
                            ref_cache[sha] = references_data(conn, paper, mirror, library)
                        self._json(ref_cache[sha])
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
            except (BrokenPipeError, ConnectionResetError):
                pass   # the browser went away mid-response

        def do_POST(self) -> None:  # noqa: N802
            route = urlsplit(self.path).path
            action = actions.get(route[5:]) if route.startswith("/api/") else None
            if action is None:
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
                if not isinstance(data, dict):
                    raise ValueError
            except (ValueError, TypeError):
                return self._send(400, b"bad request", "text/plain")
            try:
                status, reason = action(data)
            except (ValueError, KeyError, TypeError) as e:
                return self._send(400, str(e).encode(), "text/plain")
            except Exception as e:   # e.g. a sync holds the lock
                return self._send(503, f"{type(e).__name__}: {e}".encode(), "text/plain")
            self._json({"status": status, "reason": reason})

        def log_message(self, fmt: str, *args) -> None:  # quiet; errors still reach stderr
            pass

    return ThreadingHTTPServer((host, port), Handler)


def serve(db_path: Path, paper: PaperConfig, host: str, port: int,
          mirror: Mirror | None = None, cache_dir: Path | None = None,
          vault: str | None = None, actions: dict[str, Action] | None = None,
          library: Library | None = None, vault_dir: Path | None = None) -> int:
    try:
        server = make_server(db_path, paper, host, port, mirror, cache_dir, vault, actions, library, vault_dir)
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
