"""References: the paper's .bib entries, the matching Zotero items, passages from the ZotPilot index, and the
claims of literature review notes (form: docs/LITERATURE.md). Zotero and the index are read-only; a missing
database only means less detail."""
from __future__ import annotations

import html
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

from papergraph.db import next_id
from papergraph.textnorm import lf, to_plain

if TYPE_CHECKING:
    from papergraph.gitmirror import Mirror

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
        """citation key -> {zotero_key, uri, pdf_uri, has_pdf, abstract, doi} for the keys found in Zotero."""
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
                ab, doi = (z.execute("SELECT v.value FROM itemData d JOIN itemDataValues v ON v.valueID=d.valueID "
                                     "JOIN fields f ON f.fieldID=d.fieldID WHERE d.itemID=? AND f.fieldName=?",
                                     (item_id, field)).fetchone() for field in ("abstractNote", "DOI"))
                out[ck] = {"zotero_key": it["key"], "uri": f"zotero://select/{base}/items/{it['key']}",
                           "pdf_uri": f"zotero://open-pdf/{base}/items/{pdf['key']}" if pdf else None,
                           "has_pdf": pdf is not None, "abstract": ab["value"] if ab else "",
                           "doi": normal_doi(doi["value"]) if doi else ""}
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

    # ---------------------------------------------------------------- one item in full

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


# ---------------------------------------------------------------- the bibliography of the paper

DOIS_KEY = "bib_dois"   # meta: citation key -> DOI ("" without one) of every entry of the bibliography


def normal_doi(text: str | None) -> str:
    """A DOI in lower case without the address in front of it; "" for a text that is none."""
    m = re.search(r"10\.\d{4,9}/\S+", text or "")
    return m.group(0).rstrip(".,;").lower() if m else ""


def bibliography(conn: sqlite3.Connection, mirror: Mirror | None, sha: str | None) -> dict[str, dict[str, str]]:
    """The entries of the .bib files that sync found, and the inline \\bibitem entries, by citation key."""
    row = conn.execute("SELECT value FROM meta WHERE key='bibliography'").fetchone()
    meta = json.loads(row[0]) if row else {"files": ["references.bib"], "items": {}}
    bib: dict[str, dict[str, str]] = {}
    for f in meta.get("files", []) if mirror is not None and sha is not None else ():
        try:
            for k, e in parse_bib(mirror.read(sha, f)).items():
                bib.setdefault(k, e)
        except (FileNotFoundError, RuntimeError):
            pass
    for k, text in (meta.get("items") or {}).items():
        bib.setdefault(k, {"type": "bibitem", "title": text})
    return bib


def read_dois(conn: sqlite3.Connection, mirror: Mirror, sha: str) -> dict[str, str]:
    return {k: normal_doi(e.get("doi") or e.get("url")) for k, e in bibliography(conn, mirror, sha).items()}


def refresh_dois(conn: sqlite3.Connection, mirror: Mirror, sha: str) -> dict[str, str]:
    """Keep the DOIs of the bibliography, so that a review note without a citation key finds its key. A changed
    bibliography can join or part the entries of the review notes."""
    dois = read_dois(conn, mirror, sha)
    with conn:
        conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value "
                     "WHERE value != excluded.value", (DOIS_KEY, json.dumps(dois)))
        _keep_refs(conn, conn.execute("SELECT coalesce(max(seq), 0) FROM events").fetchone()[0])
    return dois


# ---------------------------------------------------------------- review notes: the form

LEVELS = ("full text", "full text in part", "abstract only", "secondary")
ABOUT = ("method", "result", "adjustment", "mismatch")
FINDINGS = ("pattern", "reason", "known", "gap", "novelty")   # known: what a paper must not claim as new
MAX_QUOTE = 40          # words, as in the section sheet
_REVIEW = re.compile(r"---\n(?:(?!---\n).*\n)*?type: *literature-review *\n(?:(?!---\n).*\n)*?---\n")
_PART = re.compile(r"##+ +(?:(Paper): *(\S.*?)|(Claim|Finding) +(\d+)|(Notes))\s*")
_NAMED = re.compile(r"- ([a-z][a-z ]*):(?:\s+(.*))?")
_FIELDS = {"Paper": ("doi", "key", "title", "authors", "year", "journal", "checked", "scope", "remark"),
           "Claim": ("statement", "source", "about", "scope", "quote", "page", "via"),
           "Finding": ("kind", "statement", "rests on", "remark")}
_NEEDED = {"Paper": ("title",), "Claim": ("statement", "source", "scope"), "Finding": ("kind", "statement", "rests on")}


def is_review(text: str) -> bool:
    return _REVIEW.match(lf(text)) is not None


def review_files(path: Path) -> tuple[dict[str, str], list[str]]:
    """({absolute path: text}, names left out) of a review note, or of the review notes directly in a folder. Other
    Markdown files of a folder are left out. A file that is named itself is always taken, and refused later if it is none."""
    texts = {}
    for f in sorted(path.glob("*.md")) if path.is_dir() else [path]:
        try:
            texts[str(f)] = f.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"{f} is not UTF-8 text") from None
    left_out = [Path(f).name for f, t in texts.items() if path.is_dir() and not is_review(t)]
    texts = {f: t for f, t in texts.items() if Path(f).name not in left_out}
    if not texts:
        raise ValueError(f"no review note in {path}: a review note has the property `type: literature-review` at its top")
    return texts, left_out


def read_review(text: str) -> tuple[list[dict], list[dict], list[tuple[int, str]]]:
    """(papers with their claims, findings, problems as (line, what is wrong)) of one review note."""
    text = lf(text)
    m = _REVIEW.match(text)
    if m is None:
        return [], [], [(1, "not a review note: the properties at its top need the line `type: literature-review`")]
    papers, findings, problems = [], [], []
    part, field, reading, free = None, None, False, False   # reading: the lines have to be fields; free: below `## Notes`
    for n, line in enumerate(text[m.end():].split("\n"), text[:m.end()].count("\n") + 1):
        if line.startswith("##"):
            h, field = _PART.fullmatch(line), None
            if free and line.startswith("###") and h is None:
                continue
            part, reading, below_notes, free = None, False, free, False
            if h is None or line.startswith("###") != (h.group(3) == "Claim"):
                problems.append((n, f"unknown heading {line!r}: use `## Paper: <name>`, `### Claim <n>`, `## Finding <n>` or `## Notes`"))
            elif h.group(1):
                papers.append(part := {"what": "Paper", "name": h.group(2), "line": n, "claims": []})
            elif h.group(3) == "Finding":
                findings.append(part := {"what": "Finding", "name": f"finding {h.group(4)}", "n": int(h.group(4)), "line": n})
            elif h.group(3):
                part = {"what": "Claim", "name": f"claim {h.group(4)}", "n": int(h.group(4)), "line": n}
                if not papers or below_notes or findings and findings[-1]["line"] > papers[-1]["line"]:
                    problems.append((n, "a claim has to stand below its paper"))
                else:
                    papers[-1]["claims"].append(part)
            reading, free = part is not None, h is not None and h.group(5) is not None
        elif not reading or not line.strip():
            continue
        elif f := _NAMED.fullmatch(line):
            field = f.group(1).strip()
            if field not in _FIELDS[part["what"]]:
                problems.append((n, f"unknown field {field!r}. A {part['what'].lower()} has: {', '.join(_FIELDS[part['what']])}"))
            elif field in part:
                problems.append((n, f"{field} is given twice"))
            else:
                part[field] = (f.group(2) or "").strip()
                continue
            field = None
        elif line[0] in " \t" and field:
            part[field] = f"{part[field]} {line.strip()}".strip()
        elif line[0] not in " \t":
            problems.append((n, "neither a field `- name: value` nor a heading. Free text goes below `## Notes`"))
    _check_parts(papers, findings, problems)
    return papers, findings, sorted(problems)


def _check_parts(papers: list[dict], findings: list[dict], problems: list[tuple[int, str]]) -> None:
    """Fill the fields that are not there, and say what is wrong with those that are."""
    def wrong(part: dict, what: str) -> None:
        problems.append((part["line"], f"{part['name']}: {what}"))

    def one_of(part: dict, field: str, values: tuple[str, ...]) -> None:
        if part[field] and part[field] not in values:
            wrong(part, f"{field} is {part[field]!r}, expected one of: {', '.join(values)}")

    def numbered(parts: list[dict]) -> None:
        for n, count in Counter(p["n"] for p in parts).items():
            if count > 1:
                wrong(next(p for p in parts if p["n"] == n), "the number is used twice")
    for p in papers:
        for c in p["claims"]:                      # a scope of the paper holds for its claims
            c["scope"] = c.get("scope") or p.get("scope", "")
    for part in [*papers, *(c for p in papers for c in p["claims"]), *findings]:
        for field in _FIELDS[part["what"]]:
            part.setdefault(field, "")
        if missing := [f for f in _NEEDED[part["what"]] if not part[f]]:
            wrong(part, f"without {', '.join(missing)}")
    for p in papers:
        if p["doi"] and not normal_doi(p["doi"]):
            wrong(p, f"{p['doi']!r} is no DOI")
        elif not p["doi"] and not p["key"]:
            wrong(p, "without doi and key. One of them has to say which paper it is")
        p["doi"] = normal_doi(p["doi"])
        numbered(p["claims"])
        for c in p["claims"]:
            c["quote"] = c["quote"].strip("\"“”„")
            if c["source"] == "record only":
                wrong(c, "nobody read anything for this statement. Put it into the remark of the paper and leave the claim out")
            else:
                one_of(c, "source", LEVELS)
            one_of(c, "about", ABOUT)
            if (words := len(c["quote"].split())) > MAX_QUOTE:
                wrong(c, f"{p['name']}: the quote has {words} words, at most {MAX_QUOTE} are allowed")
    numbered(findings)
    for f in findings:
        one_of(f, "kind", FINDINGS)


# ---------------------------------------------------------------- review notes: several files together

def combine(files: dict[str, str], dois: dict[str, str]) -> tuple[list[dict], list[dict], list[tuple[str, int, str]]]:
    """(references, findings, problems as (file, line, what)) of all review notes. Entries of the same paper in
    several files are one reference. `dois` is the bibliography: it gives an entry its missing key or DOI.
    Each claim and finding has its `origin`: file, line, entry."""
    problems, papers, findings = [], [], []
    for file, text in sorted(files.items()):
        ps, fs, wrong = read_review(text)
        problems += [(file, n, what) for n, what in wrong]
        papers += [{**p, "file": file} for p in ps]
        findings += [{**f, "file": file} for f in fs]
    said: dict[str, str] = {}
    for p in papers:
        if p["key"] and p["doi"] and said.setdefault(p["key"], p["doi"]) != p["doi"]:
            problems.append((p["file"], p["line"], f"{p['name']}: key {p['key']} has the DOI {said[p['key']]} in another entry"))
    known = {**{k: d for k, d in dois.items() if d}, **said}
    refs: dict[str, dict] = {}
    for p in papers:
        doi = p["doi"] or known.get(p["key"], "")
        keys = list(dict.fromkeys(k for k in [p["key"], *(k for k, d in known.items() if d == doi)] if k))
        name = doi or p["key"]
        r = refs.setdefault(name, {**{f: "" for f in _FIELDS["Paper"] if f not in ("scope", "remark")}, "doi": doi, "key": "", "keys": [], "claims": [],
                                   "remarks": [], "entries": []})
        if any(e["file"] == p["file"] for e in r["entries"]):
            problems.append((p["file"], p["line"], f"{p['name']}: the paper has two entries in this file. Put its claims into one"))
        for f in ("title", "authors", "year", "journal", "checked"):
            r[f] = r[f] or p[f]
        r["remarks"] += [p["remark"]] if p["remark"] else []
        r["keys"] += [k for k in keys if k not in r["keys"]]
        r["key"] = r["keys"][0] if r["keys"] else ""
        r["entries"].append({"file": p["file"], "line": p["line"], "entry": p["name"]})
        r["claims"] += [{**{f: c[f] for f in _FIELDS["Claim"]}, "n": c["n"], "secondary": c["source"] == "secondary",
                         "origin": {"file": p["file"], "line": c["line"], "entry": p["name"], "claim": c["n"]}} for c in p["claims"]]
    out = []
    for f in findings:
        whole, rests = f["rests on"].strip().lower() == "all", []
        if whole:
            rests = [{"name": n, "claim": None} for n, r in refs.items() if any(e["file"] == f["file"] for e in r["entries"])]
        for name in () if whole else filter(None, re.split(r",\s+|,$", f["rests on"])):
            name, _, claim = name.strip().partition("#")
            r = named(list(refs.values()), name)
            hits = [c for c in r["claims"] if str(c["n"]) == claim] if r else []
            hits = [c for c in hits if c["origin"]["file"] == f["file"]] or hits
            if r is None:
                problems.append((f["file"], f["line"], f"{f['name']} rests on {name}, which has no entry"))
            elif claim and len(hits) != 1:
                problems.append((f["file"], f["line"], f"{f['name']} rests on claim {claim} of {name}, which "
                                 + ("is in several files. Put the finding into one of them" if hits else "does not exist")))
            else:
                rests.append({"name": r["doi"] or r["key"], "claim": hits[0]["origin"] if claim else None})
        out.append({"n": f["n"], "kind": f["kind"], "statement": f["statement"], "remark": f["remark"], "whole_file": whole, "rests_on": rests,
                    "origin": {"file": f["file"], "line": f["line"], "entry": f["name"]}})
    return sorted(refs.values(), key=lambda r: (r["key"] or r["title"]).lower()), out, problems


def named(refs: list[dict], name: str) -> dict | None:
    """The reference with this citation key or DOI."""
    return next((r for r in refs if name in r["keys"] or r["doi"] and r["doi"] == normal_doi(name)), None)


def review_problems(files: dict[str, str], new: set[str], sources: dict[str, dict[str, str]]) -> list[str]:
    """What is wrong with the review notes `files`, as `file:line: reason`. The keys and DOIs of the files in
    `new` are compared with `sources`: name of the source -> {citation key: DOI}."""
    problems = combine(files, {k: d for s in reversed(sources.values()) for k, d in s.items()})[2]
    for file in sorted(new):
        for p in read_review(files[file])[0]:
            if not p["key"]:
                continue
            holds = {name: s[p["key"]] for name, s in sources.items() if p["key"] in s}
            if not holds:
                problems.append((file, p["line"], f"{p['name']}: unknown key {p['key']}, it is not in {' or '.join(sources)}"
                                 + (". Leave the key out, the DOI is enough" if p["doi"] else "")))
            problems += [(file, p["line"], f"{p['name']}: the DOI {p['doi']} is not the one of {p['key']} in {name}, {doi}")
                         for name, doi in holds.items() if doi and p["doi"] and doi != p["doi"]]
    return [f"{file}:{n}: {what}" for file, n, what in sorted(set(problems))]


def store_reviews(conn: sqlite3.Connection, files: dict[str, str], seq: int) -> None:
    """Replace the stored review notes by `files`."""
    old = stored_reviews(conn)
    conn.executemany("DELETE FROM literature_notes WHERE file=?", [(f,) for f in old if f not in files])
    conn.executemany("INSERT OR REPLACE INTO literature_notes(file, body, seq) VALUES(?,?,?)",
                     [(f, body, seq) for f, body in files.items() if old.get(f) != body])
    _keep_refs(conn, seq)


def _rows_of(refs: list[dict], rows: list[sqlite3.Row]) -> list[sqlite3.Row | None]:
    """The stored row of each reference: the one with its DOI, else the one with its key. No row serves two."""
    out: list[sqlite3.Row | None] = [None] * len(refs)
    left = list(rows)
    for by in ("doi", "key"):
        for i, r in enumerate(refs):
            row = next((x for x in left if r[by] and x[by] == r[by]), None) if out[i] is None else None
            if row is not None:
                out[i] = row
                left.remove(row)
    return out


def _keep_refs(conn: sqlite3.Connection, seq: int) -> None:
    """Give every reference its row. A paper keeps the id of its reference (`r0001`) for good, so that what the
    author writes below its vault note stays with it."""
    refs = combine(stored_reviews(conn), _dois(conn))[0]
    for r, row in zip(refs, _rows_of(refs, conn.execute("SELECT * FROM literature_refs ORDER BY id").fetchall())):
        if row is None:
            conn.execute("INSERT INTO literature_refs(id, doi, key, title, seq) VALUES(?,?,?,?,?)",
                         (next_id(conn, "r"), r["doi"], r["key"], r["title"], seq))
        else:
            conn.execute("UPDATE literature_refs SET doi=?, key=?, title=? WHERE id=?",
                         (r["doi"] or row["doi"], r["key"] or row["key"], r["title"], row["id"]))


def stored_reviews(conn: sqlite3.Connection) -> dict[str, str]:
    return {r["file"]: r["body"] for r in conn.execute("SELECT file, body FROM literature_notes ORDER BY file")}


def _dois(conn: sqlite3.Connection) -> dict[str, str]:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (DOIS_KEY,)).fetchone()
    return json.loads(row[0]) if row else {}


def reviews(conn: sqlite3.Connection) -> tuple[list[dict], list[dict]]:
    """(references with their `id` and claims, findings) of the stored review notes. A reference that lost its
    last entry is still there, without claims, while the author has a text below its vault note."""
    refs, findings, _ = combine(stored_reviews(conn), _dois(conn))
    rows = conn.execute("SELECT * FROM literature_refs ORDER BY id").fetchall()
    for r, row in zip(refs, _rows_of(refs, rows)):
        r["id"] = row["id"]
    ids, kept = {r["id"] for r in refs}, {r[0] for r in conn.execute("SELECT owner_id FROM notes WHERE trim(body) != ''")}
    return refs + [{**{f: "" for f in _FIELDS["Paper"] if f not in ("scope", "remark")}, "id": r["id"], "doi": r["doi"], "key": r["key"], "title": r["title"],
                    "keys": [r["key"]] if r["key"] else [], "claims": [], "remarks": [], "entries": []}
                   for r in rows if r["id"] not in ids and r["id"] in kept], findings


def level_text(claim: dict) -> str:
    """How far a claim can be trusted. A claim that nobody read in the paper itself says so in capitals."""
    if claim["source"] == "secondary":
        return "SECONDARY SOURCE, not read in this paper" + (f", taken from {claim['via']}" if claim["via"] else "")
    return {"abstract only": "ABSTRACT ONLY, the paper was not read",
            "full text in part": "FULL TEXT IN PART, not read as a whole"}.get(claim["source"], claim["source"]) \
        + (f", p. {claim['page']}" if claim["page"] else "")


def origin_text(origin: dict) -> str:
    return f"{origin['file']}:{origin['line']} ({origin['entry']}" + (f", claim {origin['claim']})" if "claim" in origin else ")")


def lookup(conn: sqlite3.Connection, library: Library, key: str, query: str, limit: int = 5) -> list[dict]:
    """What is known about one paper for the words of a claim. `found` says what each hit is: `index`, a passage that
    can be read, or `review note`, a claim of a review with its source level. A claim comes only when the index
    has no passage, and it has no field `text`, so that it is never taken for one."""
    if found := library.passages(key, query, limit):
        return [{"found": "index", **p} for p in found]
    r = named(reviews(conn)[0], key)
    terms = {w.lower() for w in _WORD.findall(query)} - _STOP
    score = lambda c: sum(t in f"{c['statement']} {c['quote']} {c['scope']}".lower() for t in terms)
    return [{"found": "review note", "level": level_text(c), **c} for c in sorted(r["claims"] if r else [], key=lambda c: -score(c))]
