"""What a reader or a writing agent asks of a paper: its graph, the map, one unit, the references and
everything needed to rewrite one paragraph.

Reads only, one connection in, plain data out. The web app, the command line and the MCP server show
these answers. The `*_lines` functions are the same answers as text.
"""
from __future__ import annotations

import itertools
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path

from papergraph.changes import FIRST_WORDS
from papergraph.commands import bullets_base, raw_hash
from papergraph.config import PaperConfig
from papergraph.dependencies import rendering_states
from papergraph.literature import Library, level_text, lookup, named, normal_doi, origin_text, reviews
from papergraph.phrases import is_prose, load_profile, paper_text, style_of, target_lines, target_of, unit_part, unit_profile
from papergraph.store import EDITABLE_KINDS, accepted_versions, bullet_versions, open_edit, unit_labels
from papergraph.texlex import lex
from papergraph.textnorm import text_hash
from papergraph.vault.render import (_FLOAT_KINDS, _LABELLED, LAST_BUILD_KEY, _first_words, _plain, _safe, _View,
                                     section_name)

_SI = re.compile(r"^(Figure|Table) S(\d+)$")
_LABEL = re.compile(r"\\label\s*\{([^{}\n]*)\}")
_SHOWN = ("section", "abstract", "paragraph") + _LABELLED
_LETTER = {"paragraph": "P", "abstract": "A", "figure": "F", "table": "T", "equation": "E"}


# ---------------------------------------------------------------- shared parts

def _owner(units: list[sqlite3.Row], file: str | None, line: int | None) -> str | None:
    """The innermost unit of `units` in `file` whose line range covers `line`."""
    best = None
    for u in units:
        if u["file"] != file or line is None or u["line_start"] is None:
            continue
        if u["line_start"] <= line <= (u["line_end"] or u["line_start"]):
            if best is None or (u["line_end"] - u["line_start"]) < (best["line_end"] - best["line_start"]):
                best = u
    return best["id"] if best is not None else None


def _caption_floats(v: _View) -> dict[str, str]:
    """Caption id -> id of its float; a caption speaks for its float."""
    floats = [u for u in v.live if u["kind"] in _FLOAT_KINDS]
    out: dict[str, str] = {}
    for c in (u for u in v.live if u["kind"] == "caption"):
        for f in floats:
            if f["file"] == c["file"] and f["start_off"] <= c["start_off"] < f["end_off"]:
                out[c["id"]] = f["id"]
    return out


def _title(v: _View, u: sqlite3.Row) -> str:
    if u["kind"] == "section":
        return section_name(u["title"])
    if u["kind"] in _LABELLED:
        return v.float_name(u)
    return "Abstract" if u["kind"] == "abstract" else _first_words(u["text_plain"], FIRST_WORDS)


def _sections(v: _View, uid: str) -> list[sqlite3.Row]:
    """The sections a unit sits in, outermost first; a section counts itself."""
    out, u = [], v.by_id.get(uid)
    while u is not None:
        if u["kind"] == "section":
            out.append(u)
        u = v.by_id.get(u["parent_id"])
    return out[::-1]


def _path(v: _View, uid: str) -> list[str]:
    return [section_name(s["title"]) for s in _sections(v, uid)]


def _pointers(v: _View, captions: dict[str, str]) -> dict[str, list[dict]]:
    """Unit id -> what it points to with \\ref or an SI mention, in text order, each target once:
    {kind: ref | si, target, id}. The id is None when the target is no unit of the paper."""
    si_floats: dict[tuple[str, int], str] = {}
    for kind in _FLOAT_KINDS:
        sis = [u for u in v.live if u["kind"] == kind and not v.is_main(u["file"])]
        si_floats.update(((kind, n), f["id"]) for n, f in enumerate(sis, 1))
    out: dict[str, list[dict]] = {}
    for uid, refs in v.unit_refs.items():
        src = captions.get(uid, uid)
        if src not in v.by_id:
            continue
        for r in refs:
            if r["kind"] == "ref":
                t = v.resolve(r["target"], v.by_id[src]["file"])
                dst = t["id"] if t is not None else None
            elif r["kind"] == "si":
                m = _SI.match(r["target"])
                dst = si_floats.get((m.group(1).lower(), int(m.group(2)))) if m else None
            else:
                continue
            p = {"kind": r["kind"], "target": r["target"], "id": dst}
            if p not in out.setdefault(src, []):
                out[src].append(p)
    return out


def _cites(v: _View, captions: dict[str, str]) -> dict[str, list[str]]:
    """Unit id -> its citation keys, in text order, each once."""
    out: dict[str, list[str]] = {}
    for uid, refs in v.unit_refs.items():
        keys = [r["target"] for r in refs if r["kind"] == "cite"]
        if keys:
            src = captions.get(uid, uid)
            out[src] = list(dict.fromkeys(out.get(src, []) + keys))
    return out


def citations(conn: sqlite3.Connection, v: _View) -> dict[str, list[dict]]:
    """Citation key -> where it is cited, in the order of the paper: {unit, kind, section (the top one),
    path, main, sentence, sentence_id}. A key in the body of a table or figure belongs to that float and
    has no sentence (sentence_id None)."""
    captions = _caption_floats(v)
    shown = {u["id"] for u in v.live if u["kind"] in _SHOWN}
    texts = {r["id"]: r["text_plain"] for r in conn.execute(
        "SELECT id, text_plain FROM sentences WHERE retired_snapshot IS NULL")}
    out: dict[str, list[dict]] = {}
    for r in conn.execute("SELECT target, sentence_id FROM refs WHERE kind='cite' ORDER BY id"):
        uid = v.sentence_unit.get(r["sentence_id"], r["sentence_id"])
        uid = captions.get(uid, uid)
        if uid not in shown:
            continue
        path = _path(v, uid)
        c = {"unit": uid, "kind": v.by_id[uid]["kind"], "section": path[0] if path else "", "path": path,
             "main": v.is_main(v.by_id[uid]["file"]), "sentence": _safe(texts.get(r["sentence_id"], "")),
             "sentence_id": r["sentence_id"] if r["sentence_id"] in texts else None}
        if c not in out.setdefault(r["target"], []):
            out[r["target"]].append(c)
    return out


# ---------------------------------------------------------------- graph

def graph(conn: sqlite3.Connection, paper: PaperConfig, view: _View | None = None) -> dict:
    """Nodes (sections, abstract, paragraphs, floats, equations) and edges (\\ref and SI mentions) of the
    current snapshot, with the user's flags, links and notes, and findings and todos on the unit they sit in."""
    v = view or _View(conn, paper)
    shown = [u for u in v.live if u["kind"] in _SHOWN]
    ids = {u["id"] for u in shown}
    captions = _caption_floats(v)
    cites = _cites(v, captions)
    nodes: dict[str, dict] = {}
    for u in shown:
        parent = u["parent_id"]
        nodes[u["id"]] = {
            "id": u["id"], "kind": u["kind"], "file": u["file"], "main": v.is_main(u["file"]),
            "parent": parent if parent in ids else None, "level": u["level"], "label": u["label"],
            "title": _title(v, u), "line": u["line_start"], "line_end": u["line_end"], "words": u["words"] or 0,
            "total_words": v.total_words(u["id"]) if u["kind"] == "section" else None,
            "target": v.word_target(u["id"]) if u["kind"] == "section" else None,
            "path": v.path(u),
            "note": (v.notes.get(u["id"]) or "").strip(), "findings": [], "todos": [],
            "cites": cites.get(u["id"], []), "flag": v.flag_of.get(u["id"]),
            "note_hash": text_hash(v.notes[u["id"]]) if u["id"] in v.notes else None,
            "images": len(json.loads(u["extra"] or "{}").get("graphics") or []) if u["kind"] in _FLOAT_KINDS else 0,
        }
    edges = {(src, p["id"], p["kind"]): {"source": src, "target": p["id"], "kind": p["kind"]}
             for src, points in _pointers(v, captions).items() if src in nodes
             for p in points if p["id"] in nodes and p["id"] != src}

    owners = [u for u in shown if u["kind"] != "equation"]   # its paragraph keeps what sits on these lines
    for f in v.findings:
        if f["status"] != "open":
            continue
        uid = f["unit_id"] if f["unit_id"] in nodes else _owner(owners, f["file"], f["line"])
        if uid in nodes:
            nodes[uid]["findings"].append({"rule": f["rule"], "severity": f["severity"],
                                           "line": f["line"], "message": f["message"]})
    for t in v.todos:
        uid = _owner(owners, t["file"], t["line"])
        if uid in nodes:
            nodes[uid]["todos"].append({"state": t["state"], "line": t["line"], "text": _plain(t["text"])})
    return {"paper": paper.key, "sha": v.sha, "main": paper.main,
            "links": [dict(k) for k in v.links if k["src"] in nodes and k["dst"] in nodes],
            "nodes": list(nodes.values()), "edges": list(edges.values())}


# ---------------------------------------------------------------- map

def map_data(conn: sqlite3.Connection, paper: PaperConfig, section: str | None = None) -> dict:
    """The paper in reading order: per unit its place, what it points to, what points to it, its citation
    keys and marks. `section` (a regular expression, case ignored) keeps the units with a match in the
    title or label of any section around them; the abstract matches as "Abstract"."""
    v = _View(conn, paper)
    g, pointers = graph(conn, paper, v), _pointers(v, _caption_floats(v))
    rx = re.compile(section, re.I) if section else None
    incoming: dict[str, list[str]] = {}
    for e in g["edges"]:
        if e["source"] not in incoming.setdefault(e["target"], []):
            incoming[e["target"]].append(e["source"])

    def wanted(n: dict) -> bool:
        names = [x for s in _sections(v, n["id"]) for x in (section_name(s["title"]), s["label"]) if x]
        return any(rx.search(x) for x in names + (["Abstract"] if n["kind"] == "abstract" else []))
    units = [{**{k: n[k] for k in ("id", "kind", "label", "title", "file", "line", "line_end", "level", "words")},
              "path": _path(v, n["id"]), "points_to": pointers.get(n["id"], []),
              "pointed_from": incoming.get(n["id"], []), "cites": n["cites"],
              "links": [{"id": k["id"], "to": k["dst"], "label": k["label"]} for k in g["links"] if k["src"] == n["id"]],
              "flag": n["flag"], "note": bool(n["note"])}
             for n in g["nodes"] if rx is None or wanted(n)]
    return {"paper": g["paper"], "sha": g["sha"], "units": units}


def map_lines(data: dict) -> list[str]:
    out = []
    for u in data["units"]:
        if u["kind"] == "section":
            out += ["", f"{'#' * (u['level'] + 1)} {u['title']}  [{u['id']}{', ' + u['label'] if u['label'] else ''}]"]
        else:
            name = u["label"] if u["kind"] in _LABELLED and u["label"] else u["title"]
            out.append(f"- {_LETTER[u['kind']]} {u['id']} {u['file']}:{u['line']}-{u['line_end']} ({u['words']} w) {name}")
        marks = ([f"flag={u['flag']}"] if u["flag"] else []) + (["note"] if u["note"] else [])
        if marks:
            out[-1] += f"  [{', '.join(marks)}]"
        if u["points_to"]:
            out.append("    -> " + ", ".join(f"{p['target']}={p['id'] or '?'}" for p in u["points_to"]))
        if u["pointed_from"]:
            out.append("    <- " + ", ".join(u["pointed_from"]))
        if u["cites"]:
            out.append("    cites " + ", ".join(u["cites"]))
        out += [f"    link -> {k['to']}: {k['label']}" for k in u["links"]]
    return out[1:] if out and not out[0] else out


# ---------------------------------------------------------------- references

def refs_data(conn: sqlite3.Connection, paper: PaperConfig, key: str | None = None) -> dict:
    """Where each citation key is cited, which keys are cited together, which bridge top-level sections
    and which are cited once. With `key`, the same for one key; LookupError when it is not cited."""
    v = _View(conn, paper)
    where = citations(conn, v)
    if key is not None and key not in where:
        raise LookupError(f"{key} is not cited in the current version")
    in_sentence: dict[str, set[str]] = {}
    in_unit: dict[str, set[str]] = {}
    for k, contexts in where.items():
        for c in contexts:
            in_unit.setdefault(c["unit"], set()).add(k)
            if c["sentence_id"] is not None:
                in_sentence.setdefault(c["sentence_id"], set()).add(k)
    pairs = lambda held: Counter(p for ks in held.values() for p in itertools.combinations(sorted(ks), 2))
    by_sentence, by_unit = pairs(in_sentence), pairs(in_unit)
    keys = {k: {"sections": list(dict.fromkeys(c["section"] for c in where[k] if c["section"])), "contexts": where[k]}
            for k in sorted(where, key=str.lower)}
    together = [{"keys": list(p), "sentences": by_sentence[p], "units": n}
                for p, n in sorted(by_unit.items(), key=lambda x: (-by_sentence[x[0]], -x[1], x[0]))]
    head = {"paper": paper.key, "sha": v.sha}
    if key is not None:
        return {**head, "key": key, **keys[key],
                "together": [{"key": next(k for k in t["keys"] if k != key), "sentences": t["sentences"], "units": t["units"]}
                             for t in together if key in t["keys"]]}
    return {**head, "keys": keys, "together": together, "groups": _groups(list(by_sentence)),
            "bridges": [k for k in keys if len(keys[k]["sections"]) > 1],
            "once": [k for k in keys if len(keys[k]["contexts"]) == 1]}


def _groups(pairs: list[tuple[str, str]]) -> list[list[str]]:
    """Connected groups of keys, largest first."""
    groups: list[set[str]] = []
    for p in pairs:
        hit = [g for g in groups if g & set(p)]
        groups = [g for g in groups if g not in hit] + [set(p).union(*hit)]
    return sorted((sorted(g, key=str.lower) for g in groups), key=lambda g: (-len(g), g))


def refs_lines(data: dict) -> list[str]:
    place = lambda c: f"[{' > '.join(c['path']) or c['kind']}] {c['unit']}"
    if "key" in data:
        out = [f"# {data['key']}: cited {len(data['contexts'])}x in {', '.join(data['sections']) or 'no section'}"]
        out += [f"- {place(c)}: {c['sentence'] or '(in the ' + c['kind'] + ')'}" for c in data["contexts"]]
        out += ["", "## Cited in the same unit as"]
        return out + ([f"- {t['key']}: {t['units']} units, {t['sentences']} sentences" for t in data["together"]] or ["(none)"])
    keys = data["keys"]
    out = [f"# {len(keys)} cited keys", "", "## Cited together in one sentence"]
    out += [f"- {', '.join(g)}" for g in data["groups"]] or ["(none)"]
    out += ["", "## Bridge two or more sections"]
    out += [f"- {k}: {', '.join(keys[k]['sections'])}" for k in data["bridges"]] or ["(none)"]
    out += ["", "## Cited once", ", ".join(data["once"]) or "(none)", "", "## Per section"]
    per: dict[str, list[str]] = {}
    for k, d in keys.items():
        for s in d["sections"] or ["(no section)"]:
            per.setdefault(s, []).append(k)
    return out + [f"- {s}: {', '.join(ks)}" for s, ks in per.items()]


# ---------------------------------------------------------------- literature: Zotero, index and review notes

def literature_data(conn: sqlite3.Connection, paper: PaperConfig, library: Library, key: str | None = None,
                    section: str | None = None, find: str | None = None) -> dict:
    """Per citation key: where it is cited, its Zotero item, whether its text is indexed, and the claims of the review notes. Of
    the whole paper, with the reviewed papers that it does not cite, of the units that `section` matches (as in
    `map_data`), or of one `key` or DOI. `find` looks for the words of a claim in one paper (literature.lookup)."""
    if find and key is None:
        raise ValueError("the words to find need a key")
    refs, cited = reviews(conn)[0], refs_data(conn, paper)
    keys = list(cited["keys"])
    if section is not None:
        units = map_data(conn, paper, section)["units"]
        if not units:
            raise LookupError(f"no section matches {section!r}")
        inside = {k for u in units for k in u["cites"]}
        keys = [k for k in keys if k in inside]
    if key is not None:
        r = named(refs, key)
        keys = [k for k in keys if k == key or r is not None and k in r["keys"]] or ([key] if r is None else [])
        if r is None and key not in cited["keys"]:
            raise LookupError(f"{key} is not cited in the current version and has no review note")
    alone = [r for r in refs if not set(r["keys"]) & set(cited["keys"])] if section is None else []
    alone = [r for r in alone if key is None or r is named(refs, key)]
    items, indexed = library.items({*keys, *(k for r in alone for k in r["keys"])}), library.indexed()

    def entry(k: str, r: dict | None) -> dict:
        here = cited["keys"].get(k, {"sections": [], "contexts": []})
        z = items.get(k)
        return {"key": k, "doi": r["doi"] if r else z["doi"] if z else "", "title": r["title"] if r else "", "cited": bool(here["contexts"]),
                "sections": here["sections"], "units": list(dict.fromkeys(c["unit"] for c in here["contexts"])),
                "together": [next(x for x in t["keys"] if x != k) for t in cited["together"] if k in t["keys"]],
                "zotero": {x: z[x] for x in ("uri", "pdf_uri", "has_pdf")} | {"has_abstract": bool(z["abstract"])} if z else None,
                "indexed": k in indexed, "remarks": r["remarks"] if r else [], "claims": [{"level": level_text(c), **c} for c in r["claims"]] if r else []}
    papers = [entry(k, named(refs, k)) for k in keys] + [entry(r["key"], r) for r in alone]
    return {"paper": paper.key, "sha": cited["sha"], "section": section, "index_available": bool(indexed), "papers": papers,
            "unread": [p["key"] for p in papers if p["cited"] and not p["claims"] and not p["indexed"]],
            "weak": [p["key"] for p in papers if p["cited"] and p["claims"] and not p["indexed"] and all(c["source"] != "full text" for c in p["claims"])],
            **({"find": find, "found": lookup(conn, library, papers[0]["key"] or key, find)} if find else {})}


def claim_lines(c: dict) -> list[str]:
    """A claim of a review note, never without its source level."""
    return [f"- [{level_text(c)}] {c['statement']}", f"  scope: {c['scope']}" + (f". About: {c['about']}" if c["about"] else ""),
            *([f"  quote: \"{c['quote']}\""] if c["quote"] else []), f"  from {origin_text(c['origin'])}"]


def literature_lines(data: dict) -> list[str]:
    papers = data["papers"]
    out = [f"# {len(papers)} papers, {sum(bool(p['claims']) for p in papers)} with review claims, {sum(p['indexed'] for p in papers)} with indexed full text",
           f"No review note and no indexed full text: {', '.join(data['unread']) or 'none'}",
           f"Cited, and nobody read the full text as a whole: {', '.join(data['weak']) or 'none'}"]
    if not data["index_available"]:
        out.append("No search index can be read, so no paper counts as indexed.")
    for p in papers:
        out += ["", f"## {p['key'] or p['doi']}" + (f": {p['title']}" if p["title"] else ""),
                f"cited in {', '.join(p['sections']) or 'no section'} ({', '.join(p['units'])})" if p["cited"] else "not cited in the draft"]
        out += [f"cited together with {', '.join(p['together'])}"] if p["together"] else []
        out += [f"DOI {p['doi']}"] if p["doi"] else []
        z = p["zotero"]
        out.append((f"Zotero {z['uri']}, PDF: {'yes' if z['has_pdf'] else 'no'}, abstract: {'yes' if z['has_abstract'] else 'no'}" if z else "not found in Zotero")
                   + f", indexed: {'yes' if p['indexed'] else 'no'}")
        out += [x for c in p["claims"] for x in claim_lines(c)] or ["no review claims"]
        out += [f"remark of the reviewer, no statement of the paper: {x}" for x in p["remarks"]]
    if "find" in data:
        out += ["", f"## Found for: {data['find']}"]
        for f in data["found"]:
            out += claim_lines(f) if f["found"] == "review note" else [f"- [passage of the index, p. {f['page']}] {f['text']}"]
        if not data["found"]:
            out.append("nothing: no passage in the index and no review claim")
        elif data["found"][0]["found"] == "review note":
            out.append("The index has no passage for these words. These are claims of review notes, not passages.")
    return out


def positioning_data(conn: sqlite3.Connection, paper: PaperConfig) -> dict:
    """The findings across papers with the entries they rest on, for the positioning table. `closest` are the papers that a
    finding of the kind `novelty` names one by one; a finding on `all` entries of its file names none."""
    refs, findings = reviews(conn)
    cited, by_name = refs_data(conn, paper)["keys"], {r["doi"] or r["key"]: r for r in refs}
    out, closest = [], []
    for f in findings:
        supports = []
        for s in f["rests_on"]:
            r = by_name[s["name"]]
            claims = [c for c in r["claims"] if s["claim"] is None or c["origin"] == s["claim"]]
            supports.append({"key": r["key"], "doi": r["doi"], "title": r["title"], "claim": s["claim"]["claim"] if s["claim"] else None,
                             "levels": list(dict.fromkeys(c["source"] for c in claims)), "secondary": any(c["secondary"] for c in claims)})
            if f["kind"] == "novelty" and not f["whole_file"] and r not in closest:
                closest.append(r)
        out.append({**{k: f[k] for k in ("kind", "statement", "remark", "whole_file", "origin")}, "supports": supports,
                    "secondary": any(s["secondary"] for s in supports)})
    return {"paper": paper.key, "findings": out, "closest": [
        {**{k: r[k] for k in ("key", "doi", "title", "authors", "year", "journal")}, "cited": any(k in cited for k in r["keys"]),
         "claims": [{"level": level_text(c), **c} for c in r["claims"]]} for r in closest]}


def support_text(s: dict) -> str:
    return (s["key"] or s["doi"]) + (f" claim {s['claim']}" if s["claim"] else "") + \
        f" ({', '.join(x.upper() if x != 'full text' else x for x in s['levels']) or 'NOT READ'})"


def rests_text(f: dict) -> str:
    """The support of a finding on all entries of its file: how many, and how many of them were not read in full."""
    return f"all {len(f['supports'])} entries of its file, {sum('full text' not in s['levels'] for s in f['supports'])} of them without a claim from the full text"


def positioning_lines(data: dict) -> list[str]:
    out = [f"# Positioning: {len(data['closest'])} closest papers, {len(data['findings'])} findings", "", "## Closest papers: what they did"]
    for p in data["closest"]:
        out += ["", f"### {p['key'] or p['doi']}: {p['title']}" + (f" ({p['year']})" if p["year"] else "") + ("" if p["cited"] else ", NOT CITED in the draft"),
                *([x for c in p["claims"] for x in claim_lines(c)] or ["NOT READ: the review note has only the record"])]
    out += [] if data["closest"] else ["(none: no finding of the kind novelty names single papers)"]
    for title, kinds in (("What none of them did", ("novelty", "gap")), ("What is known, do not claim it as new", ("known",)),
                         ("Patterns and reasons across the papers", ("pattern", "reason"))):
        out += ["", f"## {title}"]
        mine = [f for k in kinds for f in data["findings"] if f["kind"] == k]
        for f in mine:
            out += [f"- [{f['kind']}] {f['statement']}",
                    "  rests on " + (rests_text(f) if f["whole_file"] else ", ".join(map(support_text, f["supports"])))]
            out += [f"  remark: {f['remark']}"] if f["remark"] else []
            if f["secondary"]:
                out.append("  CAUTION: rests on a SECONDARY SOURCE for " + ", ".join(s["key"] or s["doi"] for s in f["supports"] if s["secondary"]))
            out.append(f"  from {origin_text(f['origin'])}")
        out += [] if mine else ["(none)"]
    return out


# ---------------------------------------------------------------- one unit

def _live_unit(v: _View, uid: str, captions: dict[str, str]) -> sqlite3.Row:
    u = v.by_id.get(captions.get(uid, uid))
    if u is None or u["retired_snapshot"] is not None:
        raise LookupError(f"{uid} is not a live unit of {v.paper.key}")
    if u["kind"] in EDITABLE_KINDS and u["id"] not in v.raw:
        raise LookupError(f"the raw text of {uid} is not stored yet; run a sync first")
    return u


def _edit_info(e: sqlite3.Row | None) -> dict | None:
    return {k: e[k] for k in ("id", "status", "reason", "origin", "new_tex")} if e is not None else None


def _pointed_from(v: _View, u: sqlite3.Row, captions: dict[str, str]) -> list[dict]:
    """The units that point to `u`, or to a label inside its text (an equation or a list item of a
    paragraph), in reading order: {id, kind, title, section, target}."""
    inside = {x.strip() for x in _LABEL.findall(lex(v.raw[u["id"]]).masked)} if u["id"] in v.raw else set()
    out = []
    for src, points in _pointers(v, captions).items():
        for p in points:
            t = v.by_id.get(p["id"])
            hit = t is not None and t["id"] == u["id"] or p["kind"] == "ref" and p["target"] in inside and (
                t is None or t["file"] == u["file"] and u["start_off"] <= t["start_off"] < u["end_off"])
            if hit and src != u["id"]:
                s = v.by_id[src]
                out.append({"id": src, "kind": s["kind"], "title": _title(v, s),
                            "section": v.section_title(s["parent_id"]), "target": p["target"]})
    return sorted(out, key=lambda x: v.order(v.by_id[x["id"]]))


def caption_text(v: _View, uid: str, captions: dict[str, str]) -> str:
    return " ".join(_safe(v.by_id[c]["text_plain"]) for c, f in captions.items() if f == uid)


def unit_data(conn: sqlite3.Connection, paper: PaperConfig, uid: str, view: _View | None = None) -> dict:
    """One live unit: its place, raw text and base hash, links in and out, bullets, marks and edits.
    `raw` is None for a section or float, `base` for every unit that cannot be edited. A caption id gives
    its float. LookupError for an unknown or retired id."""
    v = view or _View(conn, paper)
    captions = _caption_floats(v)
    u = _live_unit(v, uid, captions)
    uid, raw, last = u["id"], v.raw.get(u["id"]), v.last_edit.get(u["id"])
    if u["kind"] == "equation":
        raw = json.loads(u["extra"])["raw"]
    bullets = v.bullets.get(uid) or ""
    accepted = accepted_versions(conn).get(uid)
    section = v.by_id.get(u["parent_id"])
    points = []
    for p in _pointers(v, captions).get(uid, []):
        t = v.by_id.get(p["id"])
        points.append({**p, "unit_kind": t["kind"] if t is not None else None,
                       "title": _title(v, t) if t is not None else None,
                       "caption": caption_text(v, t["id"], captions) if t is not None and t["kind"] in _FLOAT_KINDS else None,
                       "tex": json.loads(t["extra"])["raw"] if t is not None and t["kind"] == "equation" else None})
    links = []
    for k in v.links:
        if uid in (k["src"], k["dst"]):
            other = v.by_id.get(k["dst"] if k["src"] == uid else k["src"])
            links.append({"id": k["id"], "direction": "out" if k["src"] == uid else "in", "unit": other["id"],
                          "title": _title(v, other), "label": k["label"]})
    return {"id": uid, "kind": u["kind"], "file": u["file"], "line_start": u["line_start"], "line_end": u["line_end"],
            "section": section["title"] if section is not None else None, "path": _path(v, uid),
            "title": _title(v, u), "labels": unit_labels(u), "words": u["words"], "raw": raw,
            "base": raw_hash(raw) if u["kind"] in EDITABLE_KINDS else None,
            "caption": caption_text(v, uid, captions) if u["kind"] in _FLOAT_KINDS else None,
            "bullets": bullets, "bullets_base": bullets_base(bullets),
            "accepted": v.accepted.get(uid, "no"), "accepted_sha": accepted["sha"] if accepted else None,
            "rendering": v.renderings.get(uid),
            "points_to": points, "pointed_from": _pointed_from(v, u, captions), "cites": _cites(v, captions).get(uid, []),
            "links": links, "flag": v.flag_of.get(uid), "note": (v.notes.get(uid) or "").strip(),
            "note_base": text_hash(v.notes[uid]) if uid in v.notes else None,
            "edit": _edit_info(open_edit(conn, uid)),
            "refused_edit": _edit_info(last if last is not None and last["status"] == "rejected" else None)}


def context_data(conn: sqlite3.Connection, paper: PaperConfig, uid: str) -> dict:
    """Everything needed to rewrite one paragraph or abstract: `unit_data` plus the paragraph before and
    after, the other sentences that cite its keys, and the open findings and todos on it."""
    v = _View(conn, paper)
    unit = unit_data(conn, paper, uid, v)
    if unit["base"] is None:
        raise ValueError(f"{uid} is a {unit['kind']}; only a paragraph or the abstract has a writing context")
    main = v.is_main(unit["file"])
    text = [u for u in v.live if u["kind"] in EDITABLE_KINDS and v.is_main(u["file"]) == main]
    i = next(i for i, u in enumerate(text) if u["id"] == uid)

    def neighbour(j: int) -> dict | None:
        if not 0 <= j < len(text):
            return None
        return {"id": text[j]["id"], "path": _path(v, text[j]["id"]), "raw": v.raw.get(text[j]["id"])}
    where = citations(conn, v)
    node = next(n for n in graph(conn, paper, v)["nodes"] if n["id"] == uid)
    return {"paper": paper.key, "sha": v.sha, **unit, "before": neighbour(i - 1), "after": neighbour(i + 1),
            "cited_elsewhere": {k: [{x: c[x] for x in ("unit", "path", "sentence")} for c in where.get(k, []) if c["unit"] != uid]
                                for k in unit["cites"]},
            "findings": node["findings"], "todos": node["todos"]}


def unit_lines(d: dict) -> list[str]:
    """`unit_data` or `context_data` as text."""
    out = [f"{d['id']} {d['kind']} {d['file']}:{d['line_start']}-{d['line_end']} in {' > '.join(d['path']) or 'no section'}"]
    if d["base"]:
        out.append(f"base {d['base']}")
    if d["rendering"]:
        out.append(_state_line(d["rendering"]))
    if d["labels"]:
        out.append("labels " + ", ".join(d["labels"]))

    def part(title: str, lines: list[str]) -> None:
        if lines:
            out.extend(["", f"{title}:", *lines])

    def beside(name: str) -> None:
        if d.get(name):
            part(f"{name}, {d[name]['id']} in {' > '.join(d[name]['path']) or 'no section'}", [d[name]["raw"] or ""])
    beside("before")
    part("text" if d["raw"] else "caption", [d["raw"] or d["caption"]] if d["raw"] or d["caption"] else [])
    beside("after")
    part(f"bullets (accepted: {d['accepted']}, base {d['bullets_base']})", [d["bullets"]] if d["bullets"] else [])
    part("points to", [x for p in d["points_to"] for x in
                       [f"- {p['target']}={p['id'] or '?'}" + (f" {p['title']}" if p["title"] else "")
                        + (f": {p['caption']}" if p["caption"] else ""), *([p["tex"]] if p["tex"] else [])]])
    part("pointed to by", [f"- {p['id']} {p['kind']} in {p['section'] or 'no section'} ({p['target']}): {p['title']}"
                           for p in d["pointed_from"]])
    if "cited_elsewhere" not in d:
        part("cites", [", ".join(d["cites"])] if d["cites"] else [])
    for k, others in d.get("cited_elsewhere", {}).items():
        part(f"cites {k}, also cited in", [f"- {c['unit']} [{' > '.join(c['path'])}] {c['sentence']}" for c in others]
             or ["(nowhere else)"])
    part("links", [f"- {k['id']} {'->' if k['direction'] == 'out' else '<-'} {k['unit']} {k['title']}: {k['label']}"
                   for k in d["links"]])
    part("flag", [d["flag"]] if d["flag"] else [])
    part("note", [d["note"]] if d["note"] else [])
    part("findings", [f"- {f['severity']} {f['rule']} line {f['line']}: {f['message']}" for f in d.get("findings", [])])
    part("todos", [f"- {t['state']} line {t['line']}: {t['text']}" for t in d.get("todos", [])])
    for e in (d["edit"], d["refused_edit"]):
        if e:
            part(f"{e['status']} edit {e['id']}" + (f" ({e['reason']})" if e["reason"] else ""), [e["new_tex"]])
    return out


# ---------------------------------------------------------------- the pack for a writer

_ITEM = re.compile(r"^[ \t]*(?:[-*+•]|\d+[.)]|\\item(?:\s*\[[^\]]*\])?)[ \t]*", re.M)
_RELATIONS = (("contrast", r"however|but|whereas|while|although|though|in contrast|unlike|instead|despite|yet"),
              ("cause", r"because|since|due to|causes?|caused by|owing to|as a result of|the reason|attributed to|origin\w*"),
              ("consequence", r"therefore|thus|hence|consequently|so that|so|as a result|leads? to|results? in|requires?|implies|follows"),
              ("condition", r"if|only|unless|provided|as long as|up to|below|above|at long times|at short times|when"))
WRITER_KEEPS = ("paper", "sha", "id", "kind", "path", "accepted", "bullets_base", "cites")


def statements(bullets: str) -> list[str]:
    """The bullets one by one, in LaTeX or Markdown, without comments and list commands."""
    text = re.sub(r"(?<!\\)%[^\n]*", "", re.sub(r"\\(?:begin|end)\s*\{(?:itemize|enumerate)\}(?:\[[^\]]*\])?", "", bullets))
    parts = _ITEM.split(text) if _ITEM.search(text) else re.split(r"\n\s*\n", text)
    return [s for s in (" ".join(p.split()) for p in parts) if s]


def relations(bullets: list[str]) -> list[dict]:
    """The relations that a bullet states with a cue word: {bullet, relation, cue}. Nothing is concluded."""
    return [{"bullet": i, "relation": name, "cue": m.group(1).lower()} for i, b in enumerate(bullets, 1)
            for name, rx in _RELATIONS for m in [re.search(rf"\b({rx})\b", re.sub(r"\$[^$]*\$|\\\w+\*?\s*\{{[^{{}}]*\}}", " ", b), re.I)] if m]


def writer_data(conn: sqlite3.Connection, paper: PaperConfig, uid: str, *, corpus: Path | None = None, style: str | None = None,
                papers: set[str] | None = None, part: str | None = None, move: str | None = None, samples: int = 2) -> dict:
    """What a writer gets for one paragraph. The present wording is not in it, only its numbers: a paragraph is made
    from its bullets, never from an earlier rendering. `papers` are those of the corpus that a target and a sample may
    come from, None for all."""
    from papergraph.corpus import find, known_move, move_of, no_plugin, profile_without
    known_move(move)
    corpus, style = style_of(paper, corpus, style)
    v, d = _View(conn, paper), context_data(conn, paper, uid)
    prose = is_prose(d["raw"])
    own = d["bullets"] or ("" if prose else d["raw"])       # a draft whose source text is the bullets
    bullets, part = statements(own), part or unit_part(v, d["id"])
    about = paper_text(own or d["raw"])
    move = move or move_of(about, part)
    after = d["after"]
    if after is not None:
        listed = statements(v.bullets.get(after["id"]) or ("" if is_prose(after["raw"] or "") else after["raw"] or ""))
        after = {"id": after["id"], "path": after["path"], "first": listed[0] if listed else (conn.execute(
            "SELECT text_plain FROM sentences WHERE unit_id=? AND retired_snapshot IS NULL ORDER BY ord", (after["id"],)).fetchone() or [""])[0]}
    profile = None if corpus is None else load_profile(corpus, style) if papers is None else \
        profile_without(corpus, papers, style or load_profile(corpus)["style"])
    target = target_of(profile, part)
    now = unit_profile(v, d["id"], profile) if prose else None
    found = find(corpus, part=target[0] if target[0] != "all" else None, move=move if move != "unknown" else None,
                 like=about if no_plugin() is None else None,
                 papers=papers, n=4 * samples) if corpus is not None and samples else []
    papers_of = [f["paper"] for f in found]                 # one sample per paper first: the build of a style, not of one paper
    found = sorted(found, key=lambda f: papers_of.index(f["paper"]) != found.index(f))[:samples]
    return {**{k: d[k] for k in WRITER_KEEPS}, "part": part, "move": move, "job": v.jobs.get(d["id"], []), "bullets": bullets,
            "bullets_from": "bullets" if d["bullets"] else "source text" if own else None, "relations": relations(bullets),
            "before": {**d["before"], "raw": re.sub(r"(?m)^\s*%.*\n?", "", d["before"]["raw"] or ""), "prose": is_prose(d["before"]["raw"] or "")}
            if d["before"] else None, "after": after,
            "points_to": [{k: p[k] for k in ("target", "title", "caption", "tex")} for p in d["points_to"]],
            "phrases": now, "style": profile["style"] if profile else None,
            "target": {"part": target[0], "paragraphs": target[1]["paragraphs"], "lines": target_lines(target[1])} if target else None,
            "samples": found}


def writer_lines(d: dict) -> list[str]:
    """`writer_data` as one text to put in front of a writer."""
    from papergraph.corpus import found_lines
    out = [f"# Writer pack: {d['id']} in {' > '.join(d['path']) or 'no section'}", "",
           f"Part: {d['part']}. Move: {d['move']} (from cue words). Style: {d['style'] or 'none, no corpus given'}.",
           *(f"Job: {j}" for j in d["job"])]
    part = lambda title, lines: out.extend(["", f"## {title}", "", *lines])
    ready = {"yes": "accepted", "stale": "CHANGED AFTER THE ACCEPTANCE, do not convert"}.get(d["accepted"], "NOT ACCEPTED, do not convert")
    if d["bullets_from"] == "source text":
        ready += ", from the source text"
    part(f"Bullets: the only content ({ready}, base {d['bullets_base']})" if d["bullets"] else "Bullets: none stored, nothing to convert",
         [f"{i}. {b}" for i, b in enumerate(d["bullets"], 1)])
    if d["bullets"]:
        part("Relations that the bullets state (cue words, no others may be written)",
             [f"- bullet {r['bullet']}: {r['relation']} ('{r['cue']}')" for r in d["relations"]] or ["none"])
    if d["before"]:
        part(f"Paragraph before, {d['before']['id']}, for the link only" + ("" if d["before"]["prose"] else " (still bullets)"), [d["before"]["raw"] or ""])
    if d["after"]:
        part(f"Next paragraph, {d['after']['id']}, its first statement", [d["after"]["first"]])
    if d["points_to"]:
        part("Points to", [x for p in d["points_to"] for x in [f"- {p['target']}" + (f", {p['title']}" if p["title"] else "")
                           + (f": {p['caption']}" if p["caption"] else ""), *([p["tex"]] if p["tex"] else [])]])
    if d["cites"]:
        part("Citation keys", [", ".join(d["cites"])])
    if d["phrases"]:
        m = d["phrases"]
        part("Present prose, numbers only", [f"{m['sentences']} sentences, median {m['words_median']:g} words.",
                                            *(f"- {x['text']}" for x in m["deviations"])])
    if d["target"]:
        part(f"Target: {d['style']}, {d['target']['part']} ({d['target']['paragraphs']} paragraphs)", [f"- {x}" for x in d["target"]["lines"]])
    if d["samples"]:
        part("Samples: how such a paragraph is built", [x.replace("## ", "### ", 1) if x.startswith("## ") else x for x in found_lines(d["samples"])])
    return out


def like_text(conn: sqlite3.Connection, like: str) -> str:
    """The words to look for: those of a unit (its bullets, else its text) when `like` is its id, else `like` itself."""
    row = conn.execute("SELECT r.raw, b.body FROM unit_raw r LEFT JOIN bullets b ON b.unit_id = r.unit_id WHERE r.unit_id=?", (like,)).fetchone()
    return paper_text(row["body"] or row["raw"]) if row else like


# ---------------------------------------------------------------- renderings

def state_data(conn: sqlite3.Connection, paper: PaperConfig, uid: str | None = None, *, style: str | None = None,
               style_digest: str | None = None) -> dict:
    """What dependencies.rendering_states says of every paragraph, or of one with all accepted versions of its
    bullets. `style` and `style_digest` ask whether the prose is of this style."""
    states = rendering_states(conn, None if uid is None else [uid], style=style, style_digest=style_digest)
    if uid is not None and uid not in states:
        raise LookupError(f"{uid} is not a live paragraph or abstract of {paper.key}")
    return {"paper": paper.key, "units": list(states.values()),
            **({} if uid is None else {"bullet_versions": bullet_versions(conn, uid)})}


def _state_line(s: dict) -> str:
    return (f"rendering {s['state']}" + (f": {', '.join(s['reasons'])}" if s["reasons"] else "")
            + (f" ({', '.join(s['changed'])})" if s["changed"] else "")
            + (f", style {s['rendering']['style']}" if s["rendering"] else "")
            + f", bullets accepted: {s['accepted']}" + (f" (version {s['bullet_version']})" if s["bullet_version"] else "")
            + f", may be replaced: {'yes' if s['replaceable'] else 'no (' + '; '.join(s['refused']) + ')'}"
            + (f", not tracked: {', '.join(s['untracked'])}" if s["untracked"] else ""))


def state_lines(data: dict) -> list[str]:
    out = [f"{s['unit']} {_state_line(s)}" for s in data["units"]]
    return out + [f"version {v['version']} of the bullets, accepted {v['accepted_at']} by {v['accepted_by']}, digest {v['digest']}"
                  for v in data.get("bullet_versions", [])]


# ---------------------------------------------------------------- edit queue

def edits_data(conn: sqlite3.Connection) -> list[dict]:
    """The pending and conflicting edits and those the last build refused, oldest first."""
    row = conn.execute("SELECT value FROM meta WHERE key=?", (LAST_BUILD_KEY,)).fetchone()
    refused = json.loads(row[0])["refused"] if row else []
    return [dict(r) for r in conn.execute(
        "SELECT id, unit_id, status, origin, reason, base_hash, new_tex FROM edits WHERE status IN ('pending', 'conflict') "
        f"OR id IN ({','.join('?' * len(refused))}) ORDER BY created_seq", refused)]
