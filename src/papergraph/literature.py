"""References: the paper's .bib entries, the matching Zotero items and passages from the ZotPilot
index. Everything is read-only; a missing database only means less detail."""
from __future__ import annotations

import html
import re
import sqlite3
import unicodedata
from pathlib import Path

from papergraph.textnorm import to_plain

_ENTRY = re.compile(r"@(\w+)\s*\{\s*([^,\s]+)\s*,")
_FIELD = re.compile(r"\s*,?\s*([A-Za-z][\w-]*)\s*=\s*")
_SKIP = {"comment", "string", "preamble"}
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9-]{3,}")
_STOP = frozenset("""this that with from have were been their which these those there where when than then
also into such both each more most other some only over under between within using used based show shown
shows results result method methods paper study work figure table section""".split())


def _value(text: str, i: int) -> tuple[str, int]:
    """A field value starting at text[i]: {braced}, "quoted" or a bare token."""
    if i < len(text) and text[i] in "{\"":
        close, depth, j = ("}" if text[i] == "{" else '"'), 0, i
        while j < len(text):
            ch = text[j]
            if ch == "\\":
                j += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            if (close == "}" and depth == 0) or (close == '"' and ch == '"' and j > i and depth == 0):
                return text[i + 1:j], j + 1
            j += 1
        return text[i + 1:], len(text)
    m = re.compile(r"[^,}\s]*").match(text, i)
    return m.group(0), m.end()


def parse_bib(text: str) -> dict[str, dict[str, str]]:
    """key -> {type, title, author, year, journal, doi, url, ...} with plain-text values."""
    out: dict[str, dict[str, str]] = {}
    starts = [m for m in _ENTRY.finditer(text) if m.group(1).lower() not in _SKIP]
    for n, m in enumerate(starts):
        body = text[m.end():starts[n + 1].start() if n + 1 < len(starts) else len(text)]
        entry, i = {"type": m.group(1).lower()}, 0
        while True:
            f = _FIELD.match(body, i)
            if f is None:
                break
            raw, i = _value(body, f.end())
            entry[f.group(1).lower()] = " ".join(to_plain(raw).split()) if f.group(1).lower() not in ("doi", "url") else raw.strip()
        out[m.group(2)] = entry
    return out


def short_authors(author: str) -> str:
    names = [a.strip() for a in re.split(r"\s+and\s+", author or "") if a.strip()]
    last = [n.split(",")[0].strip() if "," in n else n.split()[-1] for n in names]
    if not last:
        return ""
    return last[0] if len(last) == 1 else f"{last[0]} and {last[1]}" if len(last) == 2 else f"{last[0]} et al."


class Library:
    """Zotero items by citation key, and text passages of indexed PDFs."""

    def __init__(self, zotero_dir: Path | None = None, chroma: Path | None = None,
                 attachments: Path | None = None):
        self.zotero_dir = Path(zotero_dir) if zotero_dir else None
        self.attachments = Path(attachments) if attachments else None   # base of linked files
        self._catalog: tuple[float, dict] | None = None
        self.zotero = Path(zotero_dir) / "zotero.sqlite" if zotero_dir else None
        self.bbt = Path(zotero_dir) / "better-bibtex.sqlite" if zotero_dir else None
        self.chroma = Path(chroma) / "chroma.sqlite3" if chroma else None

    @staticmethod
    def _open(path: Path | None) -> sqlite3.Connection | None:
        if path is None or not path.is_file():
            return None
        try:   # immutable: never lock or change a database another program owns
            conn = sqlite3.connect(path.resolve().as_uri() + "?immutable=1", uri=True)
            conn.row_factory = sqlite3.Row
            return conn
        except sqlite3.Error:
            return None

    def items(self, keys: set[str]) -> dict[str, dict]:
        """citation key -> {zotero_key, uri, pdf_uri, has_pdf, abstract} for the keys found in Zotero."""
        z = self._open(self.zotero)
        if z is None:
            return {}
        try:
            found: dict[str, int] = {}
            for r in z.execute(
                    "SELECT v.value AS ck, i.itemID AS id FROM items i JOIN itemData d ON d.itemID=i.itemID "
                    "JOIN itemDataValues v ON v.valueID=d.valueID JOIN fields f ON f.fieldID=d.fieldID "
                    "WHERE f.fieldName='citationKey' AND i.itemID NOT IN (SELECT itemID FROM deletedItems)"):
                if r["ck"] in keys:
                    found[r["ck"]] = r["id"]
            b = self._open(self.bbt)
            if b is not None:
                try:
                    for r in b.execute("SELECT citationKey, itemID FROM citationkey"):
                        if r["citationKey"] in keys:
                            found.setdefault(r["citationKey"], r["itemID"])
                except sqlite3.Error:
                    pass
                finally:
                    b.close()
            groups = {r["libraryID"]: r["groupID"] for r in z.execute("SELECT libraryID, groupID FROM groups")}
            out = {}
            for ck, item_id in found.items():
                it = z.execute("SELECT key, libraryID FROM items WHERE itemID=?", (item_id,)).fetchone()
                if it is None:
                    continue
                base = f"groups/{groups[it['libraryID']]}" if it["libraryID"] in groups else "library"
                pdf = z.execute("SELECT i.key FROM itemAttachments a JOIN items i ON i.itemID=a.itemID "
                                "WHERE a.parentItemID=? AND a.contentType='application/pdf' LIMIT 1", (item_id,)).fetchone()
                ab = z.execute("SELECT v.value FROM itemData d JOIN itemDataValues v ON v.valueID=d.valueID "
                               "JOIN fields f ON f.fieldID=d.fieldID WHERE d.itemID=? AND f.fieldName='abstractNote'",
                               (item_id,)).fetchone()
                out[ck] = {"zotero_key": it["key"], "uri": f"zotero://select/{base}/items/{it['key']}",
                           "pdf_uri": f"zotero://open-pdf/{base}/items/{pdf['key']}" if pdf else None,
                           "has_pdf": pdf is not None, "abstract": ab["value"] if ab else ""}
            return out
        except sqlite3.Error:
            return {}
        finally:
            z.close()

    def indexed(self) -> set[str]:
        """Citation keys whose PDF text is in the ZotPilot index."""
        c = self._open(self.chroma)
        if c is None:
            return set()
        try:
            return {r[0] for r in c.execute("SELECT DISTINCT string_value FROM embedding_metadata WHERE key='citation_key'")}
        except sqlite3.Error:
            return set()
        finally:
            c.close()

    def passages(self, citekey: str, query: str, limit: int = 5) -> list[dict]:
        """The chunks of one indexed paper that share most content words with `query`,
        best first; with an empty query, its first chunks."""
        c = self._open(self.chroma)
        if c is None:
            return []
        try:
            rows = c.execute(
                "SELECT d.string_value AS text, p.int_value AS page, n.int_value AS n FROM embedding_metadata k "
                "JOIN embedding_metadata d ON d.id=k.id AND d.key='chroma:document' "
                "LEFT JOIN embedding_metadata p ON p.id=k.id AND p.key='page_num' "
                "LEFT JOIN embedding_metadata n ON n.id=k.id AND n.key='chunk_index' "
                "WHERE k.key='citation_key' AND k.string_value=? ORDER BY n.int_value", (citekey,)).fetchall()
        except sqlite3.Error:
            return []
        finally:
            c.close()
        terms = {w.lower() for w in _WORD.findall(query)} - _STOP
        scored = []
        for r in rows:
            low = (r["text"] or "").lower()
            hits = sorted(t for t in terms if t in low)
            if terms and not hits:
                continue
            at = min((low.find(t) for t in hits), default=0)
            start = max(0, at - 220)
            text = " ".join((r["text"] or "")[start:start + 700].split())
            scored.append({"page": r["page"], "text": ("…" if start else "") + text + "…", "hits": hits, "score": len(hits)})
        scored.sort(key=lambda x: -x["score"])
        return scored[:limit]

    # ---------------------------------------------------------------- browsing the whole library

    def _citation_keys(self, z: sqlite3.Connection) -> dict[int, str]:
        keys = {r["id"]: r["ck"] for r in z.execute(
            "SELECT d.itemID AS id, v.value AS ck FROM itemData d JOIN itemDataValues v ON v.valueID=d.valueID "
            "JOIN fields f ON f.fieldID=d.fieldID WHERE f.fieldName='citationKey'")}
        b = self._open(self.bbt)
        if b is not None:
            try:
                for r in b.execute("SELECT itemID, citationKey FROM citationkey"):
                    keys.setdefault(r["itemID"], r["citationKey"])
            except sqlite3.Error:
                pass
            finally:
                b.close()
        return keys

    def catalog(self) -> dict:
        """Every regular item of the library with what a list needs, plus the collection tree.
        Cached until zotero.sqlite changes."""
        if self.zotero is None or not self.zotero.is_file():
            return {"available": False, "items": [], "collections": []}
        mtime = self.zotero.stat().st_mtime
        if self._catalog is not None and self._catalog[0] == mtime:
            return self._catalog[1]
        z = self._open(self.zotero)
        if z is None:
            return {"available": False, "items": [], "collections": []}
        try:
            libs = {r["libraryID"]: r["name"] for r in z.execute("SELECT libraryID, name FROM groups")}
            items = {r["itemID"]: {"key": r["key"], "type": r["typeName"], "added": (r["dateAdded"] or "")[:10],
                                   "library": libs.get(r["libraryID"], "My Library"), "title": "", "year": "",
                                   "venue": "", "creators": [], "collections": [], "tags": [], "has_pdf": False,
                                   "citekey": ""}
                     for r in z.execute(
                         "SELECT i.itemID, i.key, i.libraryID, i.dateAdded, t.typeName FROM items i "
                         "JOIN itemTypes t ON t.itemTypeID=i.itemTypeID "
                         "WHERE t.typeName NOT IN ('attachment','note','annotation') "
                         "AND i.itemID NOT IN (SELECT itemID FROM deletedItems)")}
            for r in z.execute(
                    "SELECT d.itemID, f.fieldName, v.value FROM itemData d JOIN itemDataValues v ON v.valueID=d.valueID "
                    "JOIN fields f ON f.fieldID=d.fieldID WHERE f.fieldName IN "
                    "('title','date','publicationTitle','bookTitle','publisher','repository','websiteTitle')"):
                it = items.get(r["itemID"])
                if it is None:
                    continue
                if r["fieldName"] == "title":
                    it["title"] = r["value"]
                elif r["fieldName"] == "date":
                    m = re.search(r"\d{4}", r["value"] or "")
                    it["year"] = m.group(0) if m else ""
                elif not it["venue"] or r["fieldName"] == "publicationTitle":
                    it["venue"] = r["value"]
            for r in z.execute("SELECT ic.itemID, c.lastName, c.firstName FROM itemCreators ic "
                               "JOIN creators c ON c.creatorID=ic.creatorID ORDER BY ic.itemID, ic.orderIndex"):
                if r["itemID"] in items:
                    items[r["itemID"]]["creators"].append(r["lastName"] or r["firstName"] or "")
            for r in z.execute("SELECT itemID, collectionID FROM collectionItems"):
                if r["itemID"] in items:
                    items[r["itemID"]]["collections"].append(r["collectionID"])
            for r in z.execute("SELECT it.itemID, t.name FROM itemTags it JOIN tags t ON t.tagID=it.tagID"):
                if r["itemID"] in items:
                    items[r["itemID"]]["tags"].append(r["name"])
            for r in z.execute("SELECT DISTINCT parentItemID AS id FROM itemAttachments "
                               "WHERE contentType='application/pdf' AND parentItemID IS NOT NULL"):
                if r["id"] in items:
                    items[r["id"]]["has_pdf"] = True
            for item_id, ck in self._citation_keys(z).items():
                if item_id in items:
                    items[item_id]["citekey"] = ck
            collections = [{"id": r["collectionID"], "name": r["collectionName"], "parent": r["parentCollectionID"],
                            "library": libs.get(r["libraryID"], "My Library")}
                           for r in z.execute("SELECT collectionID, collectionName, parentCollectionID, libraryID "
                                              "FROM collections ORDER BY collectionName COLLATE NOCASE")]
        except sqlite3.Error:
            return {"available": False, "items": [], "collections": []}
        finally:
            z.close()
        indexed = self.indexed()
        out = sorted(items.values(), key=lambda it: (it["creators"][:1] or ["~"], it["year"], it["title"]))
        for it in out:
            it["indexed"] = bool(it["citekey"]) and it["citekey"] in indexed
            it["authors"] = (it["creators"][0] if len(it["creators"]) == 1 else
                             f"{it['creators'][0]} and {it['creators'][1]}" if len(it["creators"]) == 2 else
                             f"{it['creators'][0]} et al." if it["creators"] else "")
        data = {"available": True, "items": out, "collections": collections}
        self._catalog = (mtime, data)
        return data

    def item(self, key: str) -> dict | None:
        """Everything about one item: fields, abstract, notes, the user's PDF annotations, attachments."""
        z = self._open(self.zotero)
        if z is None:
            return None
        try:
            it = z.execute("SELECT i.itemID, i.key, i.libraryID, t.typeName FROM items i JOIN itemTypes t "
                           "ON t.itemTypeID=i.itemTypeID WHERE i.key=?", (key,)).fetchone()
            if it is None:
                return None
            item_id = it["itemID"]
            groups = {r["libraryID"]: r["groupID"] for r in z.execute("SELECT libraryID, groupID FROM groups")}
            base = f"groups/{groups[it['libraryID']]}" if it["libraryID"] in groups else "library"
            fields = {r["fieldName"]: r["value"] for r in z.execute(
                "SELECT f.fieldName, v.value FROM itemData d JOIN itemDataValues v ON v.valueID=d.valueID "
                "JOIN fields f ON f.fieldID=d.fieldID WHERE d.itemID=?", (item_id,))}
            creators = [" ".join(x for x in (r["firstName"], r["lastName"]) if x) for r in z.execute(
                "SELECT c.firstName, c.lastName FROM itemCreators ic JOIN creators c ON c.creatorID=ic.creatorID "
                "WHERE ic.itemID=? ORDER BY ic.orderIndex", (item_id,))]
            atts = []
            for a in z.execute("SELECT i.key, a.itemID, a.contentType, a.path, a.linkMode FROM itemAttachments a "
                               "JOIN items i ON i.itemID=a.itemID WHERE a.parentItemID=? "
                               "AND a.itemID NOT IN (SELECT itemID FROM deletedItems)", (item_id,)):
                name = (a["path"] or "").split(":", 1)[-1]
                atts.append({"key": a["key"], "id": a["itemID"], "name": name, "type": a["contentType"] or "",
                             "available": self._file(a["key"], a["path"], a["linkMode"]) is not None,
                             "uri": f"zotero://open-pdf/{base}/items/{a['key']}" if a["contentType"] == "application/pdf" else None})
            notes = [_untag(r["note"]) for r in z.execute(
                "SELECT note FROM itemNotes WHERE parentItemID=? AND itemID NOT IN (SELECT itemID FROM deletedItems)", (item_id,))]
            annotations = []
            if atts:
                marks = ",".join("?" * len(atts))
                for r in z.execute(
                        f"SELECT text, comment, color, pageLabel FROM itemAnnotations WHERE parentItemID IN ({marks}) "
                        "AND itemID NOT IN (SELECT itemID FROM deletedItems) ORDER BY parentItemID, sortIndex",
                        [a["id"] for a in atts]):
                    if r["text"] or r["comment"]:
                        annotations.append({"text": r["text"] or "", "comment": r["comment"] or "",
                                            "color": r["color"] or "", "page": r["pageLabel"] or ""})
            ck = self._citation_keys(z).get(item_id, "")
            for a in atts:
                del a["id"]
            return {"key": key, "type": it["typeName"], "citekey": ck, "title": fields.get("title", ""),
                    "creators": creators, "abstract": fields.get("abstractNote", ""),
                    "fields": {k: v for k, v in fields.items() if k not in ("title", "abstractNote", "citationKey") and v},
                    "tags": [r["name"] for r in z.execute(
                        "SELECT t.name FROM itemTags it JOIN tags t ON t.tagID=it.tagID WHERE it.itemID=? ORDER BY t.name", (item_id,))],
                    "notes": [n for n in notes if n], "annotations": annotations, "attachments": atts,
                    "uri": f"zotero://select/{base}/items/{key}", "indexed": bool(ck) and ck in self.indexed()}
        except sqlite3.Error:
            return None
        finally:
            z.close()

    def _file(self, att_key: str, path: str | None, link_mode: int | None) -> Path | None:
        """The attachment's file on this machine, only inside the Zotero folders."""
        if not path:
            return None
        if path.startswith("attachments:") and self.attachments is not None:
            root, rel = self.attachments, path.split(":", 1)[1]
        elif path.startswith("storage:") and self.zotero_dir is not None:
            root, rel = self.zotero_dir / "storage" / att_key, path.split(":", 1)[1]
        else:
            return None
        for form in ("NFC", "NFD"):       # the same name can be stored in either Unicode form
            cand = (root / unicodedata.normalize(form, rel))
            try:
                real = cand.resolve()
                real.relative_to(root.resolve())
            except (OSError, ValueError):
                continue
            if real.is_file():
                return real
        return None

    def attachment_file(self, att_key: str) -> tuple[Path, str] | None:
        """(file, content type) of an attachment by its Zotero key, when the file is on this machine."""
        z = self._open(self.zotero)
        if z is None:
            return None
        try:
            a = z.execute("SELECT a.path, a.linkMode, a.contentType FROM itemAttachments a JOIN items i "
                          "ON i.itemID=a.itemID WHERE i.key=?", (att_key,)).fetchone()
        except sqlite3.Error:
            return None
        finally:
            z.close()
        if a is None:
            return None
        f = self._file(att_key, a["path"], a["linkMode"])
        return (f, a["contentType"] or "application/octet-stream") if f is not None else None


_TAG = re.compile(r"<[^>]+>")


def _untag(note: str | None) -> str:
    """Plain text of a Zotero note (stored as HTML)."""
    text = re.sub(r"</(p|div|h\d|li)>|<br\s*/?>", "\n", note or "", flags=re.I)
    return re.sub(r"\n{3,}", "\n\n", html.unescape(_TAG.sub("", text))).strip()
