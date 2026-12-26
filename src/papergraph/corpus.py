"""The style corpus: the paragraphs of a style's reference papers as a second vault, one note each, with how it is built.

`build` reads the PDFs (program `pdftotext`) or plain texts, and writes the notes, the profile of the style and the
search index of the claude-obsidian plugin. `find` gives the paragraphs that fit a part and a move of a paper. No model
and no network. The corpus holds published text, so it never goes into a git repository.
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import statistics as st
import subprocess
import sys
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path

from papergraph.phrases import (BACK_MATTER, PARTS, POINTERS, SHARES, analyse, deviations, make_profile, measures, norm,
                                part_of)
from papergraph.vault.render import _cell, _Date, _frontmatter, _link, _table

PLUGIN = Path(os.environ["CLAUDE_OBSIDIAN"]) if os.environ.get("CLAUDE_OBSIDIAN") else None     # it makes the search index
SKIPPED = re.compile(r"erratum|corrigend|correction|(^|[_\W])(corr|cover)([_\W]|$)", re.I)
MANIFEST = "corpus.json"
MIN_WORDS = 25                       # a shorter piece is no paragraph to learn from
SHOWN_TEXT = "style sample, do not reuse its wording: eight shared words in a row with a sample is refused"


# ---------------------------------------------------------------- text of a PDF

_LINE = re.compile(r'<line xMin="([\d.-]+)" yMin="([\d.-]+)" xMax="([\d.-]+)" yMax="([\d.-]+)">(.*?)</line>', re.S)
_WORD = re.compile(r'<word xMin="([\d.-]+)" yMin="([\d.-]+)" xMax="([\d.-]+)" yMax="([\d.-]+)">(.*?)</word>')
_CAPTION = re.compile(r"(fig(ure|\.)|table|scheme|chart)\s*S?\d", re.I)
_CAPTION_ONLY = re.compile(r"(fig(ure|\.)|table|scheme)\s*S?\d+\s*(\.|\||:|$)", re.I)         # "Figure 1 shows ..." is text
_NUMBERED = re.compile(r"((?:1?\d)(?:\.\d+)*\.?|[IVX]+\.|[A-H]\.)\s+(?:\|\s*)?(?=[A-Z])")
_MAIN = re.compile(r"[\W\dIVX]*(introduction|theory|methods?\b|materials|experimental|computational|results|conclusions?|summary|acknowledg|references)", re.I)
_EQUATION_NUMBER = re.compile(r"(?:^|\s)\(\d+[a-z]?\)$|^\d{1,2}\.$")
_CITATION = re.compile(r"\d{1,3}(?:[,–−-]\d{1,3})*")
_ENDED = re.compile(r"[.?!:][\"'”’)\]]*(?:\s?\[[\d,–−-]+\])?$")


# Symbol fonts of the RSC journals come out of pdftotext as control characters.
_CONTROL = {2: "-", 3: "·", 4: "±", 5: "×"}
_SYMBOLS = {c: _CONTROL.get(c) for c in (*range(9), 11, 12, *range(14, 32), 127)}


def _line_text(words: list[tuple[float, float, float, float, str]]) -> str:
    """The words of a line. Pieces without a gap belong together (`NTf` `2` `]`), and a raised number after a word is a
    citation, written as [1,2]."""
    size = st.median(w[3] - w[1] for w in words)
    out, end = "", None
    for i, (x0, y0, x1, y1, w) in enumerate(words):
        gap = end is None or x0 - end > 0.09 * size
        after = i + 1 == len(words) or words[i + 1][0] - x1 > 0.09 * size
        raised = y1 - y0 < 0.85 * size and (y0 + y1) / 2 < st.median((a[1] + a[3]) / 2 for a in words) - 0.05 * size
        if raised and after and _CITATION.fullmatch(w) and re.search(r"[A-Za-z)\]][.,;:]$|\)$|(?<![A-Za-z])(?!(?:[cnmk]m|[pnfm]s)$)[a-z]{2,}$", out):
            out += f" [{w}]"
        else:
            out += (" " if gap and out else "") + w
        end = x1
    out = re.sub("[\ufb00-\ufb06]", lambda m: unicodedata.normalize("NFKC", m[0]), out)     # one glyph for ff: nobody searches for it
    return out.replace("-\u00ad", "-").replace("\u00ad", "").translate(_SYMBOLS)


def _pdf_lines(pdf: Path) -> list[dict]:
    """The lines of a PDF in reading order (page, column, height): {page, width, x0, x1, y, size, text}."""
    r = subprocess.run(["pdftotext", "-bbox-layout", str(pdf), "-"], capture_output=True, timeout=300)
    if r.returncode:
        raise ValueError(f"{pdf.name}: pdftotext failed: {r.stderr.decode(errors='replace').strip()[-200:]}")
    out = []
    for n, page in enumerate(r.stdout.decode("utf-8", "replace").split("<page ")[1:]):
        width = float(re.search(r'width="([\d.]+)"', page).group(1))
        rows: list[dict] = []
        for x0, y0, x1, y1, body in _LINE.findall(page):
            words = [(*map(float, w[:4]), html.unescape(w[4])) for w in _WORD.findall(body)]
            if not words:
                continue
            row = {"page": n, "width": width, "x0": float(x0), "x1": float(x1), "y": float(y0), "words": words,
                   "size": st.median(w[3] - w[1] for w in words)}
            row["column"] = int(row["x0"] > 0.48 * width)
            # a line that the layout analysis cut into pieces
            same = next((o for o in rows if o["column"] == row["column"] and abs(o["y"] - row["y"]) < 2.5 and
                         abs(o["size"] - row["size"]) < 0.6 and -8 < row["x0"] - o["x1"] < 12), None)
            if same is not None:
                same["words"] += [(a, y0_ + same["y"] - row["y"], b, y1_ + same["y"] - row["y"], w) for a, y0_, b, y1_, w in words]
                same["x1"] = max(same["x1"], row["x1"])
            else:
                rows.append(row)
        rows.sort(key=lambda o: (o["column"], o["y"], o["x0"]))
        out += rows
    for o in out:
        o["text"] = _line_text(o.pop("words"))
    return out


def _mend(text: str, vocabulary: Counter) -> str:
    """A word cut at the end of a line is joined as the rest of the paper writes it."""
    def word(m: re.Match) -> str:
        a, b = m.group(1), m.group(2)
        whole, hyphen = vocabulary[(a + b).lower()], vocabulary[f"{a}-{b}".lower()]
        return f"{a}-{b}" if hyphen > whole or (not whole and (a.isupper() or not b[:1].islower())) else a + b
    return re.sub(r"([\w]+)- (?!and\b|or\b|to\b)([A-Za-z]+)", word, text)


def pdf_paragraphs(pdf: Path) -> list[tuple[str, int, str]]:
    """[(heading, its level, "") or ("", 0, paragraph)] of a paper, from its first heading to its references."""
    lines = _pdf_lines(pdf)
    bare = lambda o: re.sub(r"[\d\W]+", "", o["text"])
    pages: dict[str, set[int]] = {}
    for o in lines:
        pages.setdefault(bare(o), set()).add(o["page"])
    lines = [o for o in lines if len(pages[bare(o)]) < 3 or len(bare(o)) < 5]     # running heads and feet
    sizes: Counter = Counter()
    for o in lines:
        sizes[round(o["size"], 1)] += len(o["text"])
    body = sizes.most_common(1)[0][0]
    edges: dict[tuple[int, int], tuple[float, float]] = {}  # (page, column) -> its left and right edge
    for key in {(o["page"], o["column"]) for o in lines}:
        mine = [o for o in lines if (o["page"], o["column"]) == key and len(o["text"]) > 25 and o["size"] > 0.85 * body]
        if mine:
            xs = Counter(round(o["x0"]) for o in mine)
            edges[key] = (min(x for x, k in xs.items() if k >= max(min(2, max(xs.values())), 0.2 * max(xs.values()))),
                          st.median(o["x1"] for o in mine))
    vocabulary = Counter(w.lower() for o in lines for w in re.findall(r"\w[\w-]*\w", o["text"]))
    top = max((o["size"] for o in lines if _larger(o, body) and _MAIN.match(o["text"])), default=body)      # the size of a main heading
    roman = any(re.match(r"[IVX]+\.\s+[A-Z]{4}", o["text"]) for o in lines)          # then 1. and 2. are subheadings
    out: list[tuple[str, int, str]] = []
    text: list[str] = []
    part, started, equation, caption, last = "unknown", False, False, False, None

    def flush() -> None:
        if text:
            out.append(("", 0, _mend(" ".join(" ".join(text).split()), vocabulary)))
            text.clear()
    for i, o in enumerate(lines):
        t = o["text"]
        if (o["page"], o["column"]) not in edges or o["x0"] < 0.055 * o["width"] or re.fullmatch(r"[\d\s|]+", t):
            continue
        left, right = edges[o["page"], o["column"]]
        near = last is not None and (last["page"], last["column"]) == (o["page"], o["column"])
        gap = o["y"] - last["y"] if near else None
        if _CAPTION.match(t) and (o["size"] < 0.97 * body or _CAPTION_ONLY.match(t)) \
                and not (text and near and gap < 1.6 * body and o["size"] > 0.97 * body):
            caption, last = True, o
            continue
        if caption and near and gap < 1.9 * o["size"] and o["size"] < 0.97 * body:
            last = o
            continue
        caption = False
        # the next line of a heading: same size, same letters, no more space than between two lines
        follows = near and last.get("heading") and abs(last["size"] - o["size"]) < 0.3 and gap < 1.45 * o["size"] and \
            last["text"].isupper() == t.isupper() and not _NUMBERED.match(t) and (_larger(o, body) or t.isupper() or len(t) < 60
            and i + 1 < len(lines) and lines[i + 1]["y"] - o["y"] > 1.3 * body)
        done = not text or bool(_ENDED.search(text[-1]))
        if follows:
            name, level, _ = out.pop()
            out.append((f"{name} {t}", level, ""))
            part = part_of([out[-1][0]]) if level == 1 else part
            o["heading"], last = True, o
            continue
        if started or _MAIN.match(t):
            level = _heading(o, body, left, right, done, gap, top, roman, lines[i + 1] if i + 1 < len(lines) else None)
        else:
            level = 0
        if level:
            flush()
            name = _NUMBERED.sub("", t, count=1).strip(" |■")
            if re.match(r"references|literature cited", name, re.I):
                break
            if level == 1:
                part = part_of([name])
                started = not BACK_MATTER.search(name) and (started or part != "unknown")
            out.append((name, level, ""))
            o["heading"], last, equation = True, o, False
            continue
        size_ok = abs(o["size"] - body) < 0.05 * body or part == "methods" and 0.85 * body < o["size"] < body
        indent = o["x0"] - left
        if not started or not size_ok or not -3 < indent < 2.6 * body or \
                len(re.findall(r"[A-Za-z]{2,}", t)) < (1 if indent < 3 and text else 3):
            equation = equation or bool(started and text and _EQUATION_NUMBER.search(t))
            continue
        new = indent > 0.55 * body and done
        if done and near and not equation and gap > 1.7 * body and re.match(r"[A-Z\[]", t):
            new = True                                       # paragraphs set apart by space
        if new or last is not None and last.get("heading"):
            flush()
        elif equation and text:
            text.append("[equation]")
        text.append(t)
        last, equation = o, False
    flush()
    return out


def _larger(o: dict, body: float) -> bool:
    return 1.03 * body < o["size"] < 2 * body and len(o["text"]) < 90 and bool(re.search(r"[A-Za-z]{4}", o["text"]))


def _heading(o: dict, body: float, left: float, right: float, done: bool, gap: float | None, top: float, roman: bool,
             after: dict | None) -> int:
    """1 for a main heading, 2 for one below it, 0 for text."""
    t, m = o["text"], _NUMBERED.match(o["text"])
    if len(t) > 90 or t.endswith(("-", ";")) or o["x0"] - left > 2.5 * body or not re.search(r"[A-Za-z]{4}", t) or not re.match(r"[\dA-Z■(]", t):
        return 0
    known = part_of([t]) != "unknown" or bool(BACK_MATTER.search(t))
    apart = gap is None or gap > 1.25 * body
    if _larger(o, body):
        if BACK_MATTER.search(t):
            return 1
        if m:
            return 1 if m.group(1).rstrip(".").isdigit() or re.match(r"[IVX]+\.", t) else 2
        return 1 if o["size"] >= 0.98 * top and (known or t.isupper() or not _title_case(t)) else 2
    if o["size"] < 0.94 * body or not done or not apart:
        return 0
    if t.isupper() and known:
        return 1
    if m and not t.endswith("."):
        return 1 if re.match(r"[IVX]+\.", t) or m.group(1).rstrip(".").isdigit() and not roman else 2
    # the first line of a paragraph fills its column, a heading in the size of the text does not
    short = o["x1"] < right - 1.5 * body and not re.search(r"[.,:;?!]$", t) and len(t.split()) > 1
    return 2 if short and after is not None and 0 < after["y"] - o["y"] < 3 * body and re.match(r"[A-Z\[]", after["text"]) else 0


def _title_case(t: str) -> bool:
    """A heading in Title Case Like This, which a paper with headings in capitals uses for its second level."""
    long = [w for w in re.findall(r"[A-Za-z]+", t) if len(w) > 4]
    return len(long) > 1 and all(w[0].isupper() and not w.isupper() for w in long)


def text_paragraphs(path: Path) -> list[tuple[str, int, str]]:
    """The same from a plain text: `# Heading`, `## Subheading`, paragraphs with a blank line between them."""
    out = []
    for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8")):
        m = re.match(r"(#+)\s+(.*)", block.strip())
        if m:
            out.append((m.group(2).strip(), min(len(m.group(1)), 2), ""))
        elif block.strip() and not _CAPTION_ONLY.match(block.strip()):
            out.append(("", 0, " ".join(block.split())))
    return out


def paper_paragraphs(path: Path) -> list[dict]:
    """The prose paragraphs of a reference paper: {part, section, text}. A piece without an end is left out."""
    out, part, section, back = [], "unknown", "", False
    for heading, level, text in (pdf_paragraphs if path.suffix.lower() == ".pdf" else text_paragraphs)(path):
        if heading:
            section, back = heading, bool(BACK_MATTER.search(heading)) or back and level > 1
            part = part_of([heading]) if level == 1 else part
        elif not back and section and len(text.split()) >= MIN_WORDS and _ENDED.search(text):
            out.append({"part": part, "section": section, "text": text})
    return out


# ---------------------------------------------------------------- the move of a paragraph

_SIM = r"simulat|\bMD\b|comput|calculat|predict|model"
_EXP = r"experiment|measure|\bNMR data|spectr"
_CUES = {   # move -> (weight, pattern). A sentence with the pattern gives the weight once
    "gap": (3, r"\b(however|but|yet|although|unfortunately)\b.*\b(limit\w*|difficult\w*|challeng\w*|lack\w*|unclear|unknown|scarce|rarely|poorly|not (yet|well)|impossible)\b|\bremains? (a challenge|unclear|open|difficult|unresolved)|little is known|poses? a|no longer possible|significant difficulties"),
    "aim": (4, r"\bin (this|the present|our) (work|study|paper|contribution|review|investigation)\b|\b(our|the) (aim|goal|objective)\b|\bwe aim\b|\bhere,? we (propose|present|report|show|introduce|investigate|study)\b|\bwe (direct our attention|focus on|address this)\b"),
    "definition": (2, r"\b(is|are) (defined|given) (as|by)\b|\bdenot(es?|ing)\b|\bwhere\b.{0,80}\b(is|are|represents?|specif\w+|indicates?)\b|\brepresents? the\b|\bis called\b|\breferred to as\b"),
    "derivation": (2.5, r"\bby (combining|inserting|substituting|integrating|using eq\w*)\b|\bwe (obtain|arrive at)\b|\bcan be (written|expressed|rewritten|derived|approximated|represented|computed from)\b|\bfollows (from|directly)\b|\b(leads|leading|arriving) (to|at) (the )?(expression|equation|eq)|\[equation\]"),
    "setup": (2.5, r"\b(simulations?|measurements?|experiments?|spectra|samples?|systems?|temperature|pressure|trajector\w+|box\w*|interactions|parameters|configurations?|constraints|bond lengths) (of [^.]{0,60} )?(was|were|have been) (\w+ly )?(performed|carried out|conducted|recorded|measured|acquired|deconvoluted|fitted|developed|calculated|prepared|purchased|dried|generated|computed|controlled|equilibrated|treated|kept|set|chosen|stored|employed|used|synthesized|obtained)|\b(force field|time step|thermostat|barostat|cut-?off|GROMACS|Ewald|LINCS|spectrometer|relaxometer|purchased|integration)\b"),
    "observation": (1, r"\b(figs?\.?|figures?|tables?)\s*S?\d|\bwe (observed?|find|found)\b|\b(increases?|decreases?|shifts?|decays?|drops?|slows?|exhibits?|rises?)\b|\bis (observed|found)\b|\bcan be (seen|observed)\b"),
    "comparison with experiment": (3, rf"(?=.*\b({_EXP}))(?=.*({_SIM}))(?=.*\b(agree\w*|compar\w*|deviat\w*|discrepan\w*|reproduc\w*|under-?estimat\w*|over-?estimat\w*|consistent|match\w*|in line with|coincid\w*))"),
    "comparison with literature": (3, r"(?=.*(\bet al\b|\bprevious(ly)?\b|\bliterature\b|\breported\b|\bearlier\b))(?=.*\b(agree\w*|compar\w*|consistent|in line with|similar to|in contrast to|deviat\w*|confirm\w*|resembl\w*))"),
    "explanation": (2, r"\b(attributed to|due to|because|caused by|is explained|can be explained|explanation|the reason|originat\w+|arises? from|stems? from|as a result of|can be rationali[sz]ed|suggest(s|ing)? that|is related to|owing to)\b"),
    "limitation": (2.5, r"\b(limitations?|shortcomings?|uncertaint\w+|artifacts?|should be noted|caution|neglect\w*|not (included|considered|captured|accounted)|cannot be|does not (capture|account|include)|inaccura\w+|imperfect\w*)\b"),
    "outlook": (3.5, r"\b(future (work|stud\w+|investigations?|research)|further (stud\w+|work|investigations?|research)|outlook|will (allow|enable|help|provide|be extended)|could be extended|promising|paves? the way|open question)\b"),
    "summary": (3, r"\b(this|our) (work|study|review) \w+s\b|\bin this (work|study|review)\b|\b(we|these findings|the results) (show|demonstrate|elucidate|showed|demonstrated)\b|\bwe have (shown|demonstrated|computed|presented|introduced|developed|investigated|studied|used|employed|calculated|determined|applied|proposed)\b|\b(in summary|in conclusion|to summari[sz]e|taken together|altogether|overall)\b"),
    "background": (1.5, r"\b(have (attracted|gained|received|been (widely|extensively|recently))|(is|are) (widely|commonly|often|generally|well) (used|known|established|employed)|has been (shown|studied|demonstrated)|it is (well )?known|plays? an? \w+ role|(is|are) characteri[sz]ed by|applications?|in recent (years|decades)|powerful (method|tool))\b|\[\d[\d,–−-]*\]"),
}
MOVES = tuple(_CUES)


def known_move(move: str | None) -> None:
    if move is not None and move not in (*MOVES, "unknown"):
        raise ValueError(f"unknown move {move!r}, one of: {', '.join(MOVES)}")


_LIKELY = {"introduction": ("background", "gap", "aim"), "theory": ("definition", "derivation"), "methods": ("setup",),
           "results": ("observation",), "conclusion": ("summary", "outlook")}
_CUES = {k: (w, re.compile(rx, re.I)) for k, (w, rx) in _CUES.items()}


def move_of(text: str, part: str) -> str:
    """What a paragraph does, by cue words. "unknown" when they say too little: it is a label to search with, no more."""
    ss = [s for s in re.split(r"(?<=[.?!])\s+(?=[A-Z\[])", re.sub(r"\b(Figs?|Eqs?|eqns?|Refs?|al)\.", r"\1", norm(text))) if s]
    score = {k: w * sum(bool(rx.search(s)) for s in ss) / max(len(ss), 1) ** 0.5 for k, (w, rx) in _CUES.items()}
    if part not in ("introduction", "unknown"):
        score["background"] *= 0.4
    if part != "conclusion":
        score["summary"] *= 0.3
    if part != "introduction":                  # "in this work" opens many paragraphs that state no aim
        score["aim"] *= 0.4
    for k in _LIKELY.get(part, ()):
        score[k] *= 1.4
    best = max(score, key=score.get)            # the first of equals, in the order of the list
    return best if score[best] >= 0.7 else "unknown"


# ---------------------------------------------------------------- notes

def built_lines(sentences: list[dict]) -> list[str]:
    """How a paragraph is built, sentence by sentence: opener, length and clause devices, without its content."""
    out = []
    for i, s in enumerate(sentences, 1):
        first = f"opens with {'The' if s['opener'] == 'the' else 'a noun or name' if s['opener'] == 'other noun' else ''}" if s["opener"] in ("the", "other noun") \
            else f"opens with a {s['opener']} ({s['opens_with'].rstrip(',.')})" if s["opener"] != "we" else f"opens with {s['opens_with']}"
        more = [f"{s['words']} words", *(["passive"] if s["passive"] else []),
                *([f"participle attached ({', '.join(s['participles'])})"] if s["participles"] else []),
                *(["which clause"] if s["which"] else []), *([f"clause with {', '.join(dict.fromkeys(s['clause']))}"] if s["clause"] else []),
                *([f"{', '.join(s['inside'])} set off inside"] if s["inside"] else []),
                *(f"pointer {p}" for p in s["pointers"])]
        out.append(f"{i}. {first}, {', '.join(more)}.")
    return out


def _safe_text(text: str) -> str:
    """Published text that is only text: no link, no tag, no formatting that a chemical name makes by chance."""
    return re.sub(r"([\[\]<>*_`#|$^~\\])", r"\\\1", text)


def _plain_text(text: str) -> str:
    return re.sub(r"\\([\[\]<>*_`#|$^~\\])", r"\1", text)


def _head(kind: str, title: str, day: str, items: list[tuple[str, object]] = ()) -> list[str]:
    return _frontmatter([("type", f"style-{kind}"), ("title", title.replace('"', "'")), ("status", "active"), ("created", _Date(day)),
                         ("updated", _Date(day)), *items, ("tags", [f"style/{kind}"]), ("generated", True)])


def _words_of(text: str, n: int = 8) -> str:
    return re.sub(r"[\[\]\\\"|#`$^*_<>]", "", " ".join(text.split()[:n]))


def _slug(name: str) -> str:
    return re.sub(r"[^\w.-]+", "-", name).strip("-")


def _note(r: dict) -> str:
    m = measures([r["sentences"]])
    share = lambda k: None if m[k] is None else round(100 * m[k])
    lines = _head("paragraph", r["title"], r["day"], [
        ("address", r["address"]), ("paper", r["paper"]), ("part", r["part"]), ("move", r["move"]), ("section", _words_of(r["section"], 20)),
        ("words", m["words"]), ("sentences", m["sentences"]), ("words_median", round(m["words_median"])),
        *((k, share(k)) for k in (*SHARES, *POINTERS)),
        ("connectors", [s["opens_with"] for s in r["sentences"] if s["opener"] == "connector"]),
        ("pointers", [p for s in r["sentences"] for p in s["pointers"]])])
    beside = " · ".join(f"{what}: {_link(p, name)}" for what, p, name in r["beside"])
    return "\n".join([*lines, "", f"# {r['title']}", "", "## Text", "", _safe_text(r["text"]), "", "## How it is built", "",
                      *built_lines(r["sentences"]), "", "## Place", "",
                      f"Paper: {_link(_paper_path(r['paper']), r['paper'])} · Part: {_link(_part_path(r['part']), r['part'])}", *([beside] if beside else []), ""])


def _paper_path(paper: str) -> str:
    return f"wiki/papers/{_slug(paper)}.md"


def _part_path(part: str) -> str:
    return f"wiki/parts/{part}.md"


def _refuse_repository(out: Path) -> None:
    for d in (out, *out.parents):
        if (d / ".git").exists() or (d / "HEAD").is_file() and (d / "objects").is_dir():
            raise ValueError(f"{out} is inside the git repository {d}. The corpus holds published text and stays out of git")


def build(papers: Path, out: Path, style: str) -> dict:
    """Write the corpus. Returns the counts and what was left out. The files of the last build are replaced, no others."""
    papers, out = Path(papers).resolve(), Path(out).resolve()
    if not re.fullmatch(r"[\w.-]+", style):
        raise ValueError(f"{style!r} is no name for a style")
    _refuse_repository(out)
    old = json.loads((out / MANIFEST).read_text(encoding="utf-8")) if (out / MANIFEST).is_file() else None
    if old is None and out.is_dir() and any(out.iterdir()):
        raise ValueError(f"{out} is not empty and not a corpus")
    sources = [p for p in sorted(papers.iterdir()) if p.suffix.lower() in (".pdf", ".txt")] if papers.is_dir() else []
    skipped = [p.stem for p in sources if SKIPPED.search(p.stem)]
    sources = [p for p in sources if p.stem not in skipped]
    if any(p.suffix.lower() == ".pdf" for p in sources) and shutil.which("pdftotext") is None:
        raise ValueError("the program pdftotext is needed for a PDF (package poppler-utils)")
    records: list[dict] = []
    for p in sources:
        day, mine = date.fromtimestamp(p.stat().st_mtime).isoformat(), []
        for q in paper_paragraphs(p):
            sentences = analyse(q["text"].replace("[equation]", "(1)"))
            if sentences:
                mine.append({**q, "paper": p.stem, "day": day, "sentences": sentences, "move": move_of(q["text"], q["part"])})
        for i, r in enumerate(mine, 1):
            r["path"] = f"wiki/paragraphs/{_slug(p.stem)}/{_slug(p.stem)}-{i:03d}.md"
            r["title"] = f"{r['paper']} {i}, {r['part']}: {_words_of(r['text'])}"
        for i, r in enumerate(mine):
            r["beside"] = [(what, mine[j]["path"], f"paragraph {j + 1}") for what, j in (("Previous", i - 1), ("Next", i + 1)) if 0 <= j < len(mine)]
        records += mine
    if not records:
        raise ValueError(f"no paragraph found in {papers}")
    for i, r in enumerate(records, 1):
        r["address"] = f"c-{i:06d}"
    profile = _profile(style, records)
    files = {r["path"]: _note(r) for r in records} | _index_notes(style, records) | {
        f"profiles/{style}.json": json.dumps(profile, indent=1, ensure_ascii=False) + "\n", "README.md": _readme(style, papers, records, skipped)}
    if old is not None:
        for name in old["files"]:
            if name not in files and re.match(r"wiki/|profiles/|README\.md$", name) and ".." not in name:
                (out / name).unlink(missing_ok=True)
    for name, content in files.items():
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_text(content, encoding="utf-8")
    (out / MANIFEST).write_text(json.dumps({"style": style, "papers": sorted({r["paper"] for r in records}), "files": sorted(files)}, indent=1) + "\n")
    return {"style": style, "out": str(out), "paragraphs": len(records), "skipped": skipped, "index": index(out),
            "empty": [p.stem for p in sources if p.stem not in {r["paper"] for r in records}],
            "counts": {p: dict(Counter(r["part"] for r in records if r["paper"] == p)) for p in dict.fromkeys(r["paper"] for r in records)},
            "moves": dict(Counter(r["move"] for r in records).most_common())}


def _profile(style: str, records: list[dict]) -> dict:
    parts = {p: [r["sentences"] for r in records if r["part"] == p] for p in PARTS}
    return {"style": style, "papers": sorted({r["paper"] for r in records}),
            "parts": {**{p: make_profile(x) for p, x in parts.items() if x}, "all": make_profile([r["sentences"] for r in records])}}


def _index_notes(style: str, records: list[dict]) -> dict[str, str]:
    day = max(r["day"] for r in records)
    papers, parts = (list(dict.fromkeys(r[k] for r in records)) for k in ("paper", "part"))
    out = {}
    for kind, names, path in (("paper", papers, _paper_path), ("part", parts, _part_path)):
        for name in names:
            mine = [r for r in records if r[kind] == name]
            other = "part" if kind == "paper" else "paper"
            out[path(name)] = "\n".join([
                *_head(kind, f"{style}: {kind} {name}", day), "", f"# {name}", "", f"{len(mine)} paragraphs. All: [[wiki/index|Index]].", "",
                *_table(["Paragraph", other.capitalize(), "Move", "Words"],
                        [[_link(r["path"], r["title"].partition(": ")[2] or r["path"]), r[other], r["move"], sum(s["words"] for s in r["sentences"])] for r in mine]), ""])
    lines = [*_head("index", f"{style}: index of the style corpus", day), "", f"# Style corpus {style}", "",
             f"{len(records)} paragraphs of {len(papers)} papers. Start with [[wiki/hot|Hot]]: how to use them.", "", "## Papers", "",
             *(f"- {_link(_paper_path(p), p)}: {sum(r['paper'] == p for r in records)} paragraphs" for p in papers), "", "## Parts", "",
             *(f"- {_link(_part_path(p), p)}: {sum(r['part'] == p for r in records)} paragraphs" for p in parts), "", "## Moves", "",
             *_table(["Move", *parts], [[m, *(sum(r["move"] == m and r["part"] == p for r in records) for p in parts)]
                                        for m in (*MOVES, "unknown") if any(r["move"] == m for r in records)]), ""]
    out["wiki/index.md"] = "\n".join(lines)
    out["wiki/hot.md"] = "\n".join([
        *_head("hot", f"{style}: how to use this corpus", day), "", f"# Hot: {style}", "", "Published paragraphs that show how the sentences of this "
        "style are built. All of them: [[wiki/index|Index]].", "", "## Use", "", "- Learn the build: opener, length, clause devices, place of a pointer.",
        "- Take no content and no wording. Eight shared words in a row with a sample are refused.",
        "- Never use a paragraph of the paper that is being written.", "- `papergraph corpus find` filters by part, move, paper and split.", ""])
    return out


def _readme(style: str, papers: Path, records: list[dict], skipped: list[str]) -> str:
    n = Counter(r["paper"] for r in records)
    return "\n".join([
        f"# Style corpus: {style}", "", "**Published text. It stays on this machine: no git repository, no upload, no copy into a paper.**", "",
        "- One note per paragraph of the reference papers below `wiki/paragraphs/`, with its measures and how it is built.",
        f"- `profiles/{style}.json`: the usual range of the style for each part of a paper.",
        "- `.vault-meta/`: search index of the claude-obsidian plugin.",
        "- Everything here is generated. A new build replaces its files, so keep own notes elsewhere.", "", "Built with:", "", "```bash",
        f"papergraph corpus build --style {style} --papers {papers} --out <this folder>", "```", "",
        *_table(["Paper", "Paragraphs"], [[_cell(p), k] for p, k in n.items()]), "",
        *([f"Left out by name (erratum, cover, correction): {', '.join(skipped)}.", ""] if skipped else []),
        "The part comes from the headings and the move from cue words, so both can be wrong or `unknown`. Paragraph borders come from "
        "the layout of the PDF. Formulas in the text are damaged: this is a source for wording, not for equations.", ""])


# ---------------------------------------------------------------- search

def _plugin(script: str, *args: str) -> str:
    r = subprocess.run([sys.executable, "-B", str(PLUGIN / "scripts" / script), *args], capture_output=True, text=True, timeout=300,
                       env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    if r.returncode:
        raise ValueError(f"{script} ended with {r.returncode}: {r.stderr.strip()[-300:]}")
    return r.stdout


def no_plugin() -> str | None:
    """Why there is no search by words, None when the plugin is there."""
    if PLUGIN is None:
        return "$CLAUDE_OBSIDIAN does not name the folder of the claude-obsidian plugin"
    return None if (PLUGIN / "scripts/bm25-index.py").is_file() else f"no claude-obsidian plugin in {PLUGIN} ($CLAUDE_OBSIDIAN)"


def index(corpus: Path) -> str | None:
    """Refresh the search index. Returns why there is none, else None."""
    if (why := no_plugin()) is not None:
        return why
    _plugin("contextual-prefix.py", "--vault", str(corpus), "--all", "--no-llm")
    _plugin("bm25-index.py", "--vault", str(corpus), "build")
    return None


def _property(head: str, key: str) -> str:
    m = re.search(rf"^{key}: (.*)$", head, re.M)
    return m.group(1).strip().strip('"') if m else ""


def read_notes(corpus: Path) -> list[dict]:
    """The paragraphs of a corpus: {path, title, paper, part, move, text, built}."""
    if not (Path(corpus) / MANIFEST).is_file():
        raise LookupError(f"{corpus} is not a style corpus; make it with `papergraph corpus build`")
    out = []
    for p in sorted((Path(corpus) / "wiki/paragraphs").glob("*/*.md")):
        head, _, body = p.read_text(encoding="utf-8").partition("\n---\n")
        text, _, rest = body.partition("## Text\n")[2].partition("## How it is built\n")
        out.append({"path": p.relative_to(corpus).as_posix(), **{k: _property(head, k) for k in ("title", "paper", "part", "move")},
                    "text": _plain_text(text.strip()), "built": rest.partition("## Place\n")[0].strip().split("\n")})
    return out


def allowed_papers(corpus: Path | None, exclude: list[str] = (), split_plan: Path | None = None, allow: list[str] = ()) -> set[str] | None:
    """The papers an exemplar may come from, None (all) without a condition. A name that the corpus does not know is an error: a typing mistake must not
    open the paper that was meant. With a split plan, only papers of the allowed splits, and none that is also in another."""
    if not (exclude or split_plan or allow):
        return None
    if corpus is None:
        raise LookupError("an exclusion needs a corpus (--corpus, or style_corpus of the paper)")
    papers = set(json.loads((Path(corpus) / MANIFEST).read_text(encoding="utf-8"))["papers"]) if (Path(corpus) / MANIFEST).is_file() else set()
    if not papers:
        raise LookupError(f"{corpus} is not a style corpus; make it with `papergraph corpus build`")
    if unknown := set(exclude) - papers:
        raise LookupError(f"not in the corpus: {', '.join(sorted(unknown))} (it has {', '.join(sorted(papers))})")
    if (split_plan is None) != (not allow):
        raise ValueError("--split-plan and --allow belong together")
    if split_plan is not None:
        plan = json.loads(Path(split_plan).read_text(encoding="utf-8"))
        splits = {k: set(v) for k, v in plan.items() if isinstance(v, list) and all(isinstance(x, str) for x in v)}
        if missing := set(allow) - set(splits):
            raise LookupError(f"{split_plan} has no split {', '.join(sorted(missing))} (it has {', '.join(splits) or 'none'})")
        papers &= set().union(*(splits[k] for k in allow)) - set().union(*(v for k, v in splits.items() if k not in allow))
    return papers - set(exclude)


def profile_without(corpus: Path, papers: set[str], style: str) -> dict:
    """The profile of the style from these papers only, so that a target does not hold the paper that is written."""
    records = [{**n, "sentences": analyse(n["text"].replace("[equation]", "(1)"))} for n in read_notes(corpus) if n["paper"] in papers]
    if not records:
        raise LookupError("no paper of the corpus is left after the exclusions")
    return _profile(style, records)


def find(corpus: Path, *, part: str | None = None, move: str | None = None, like: str | None = None, papers: set[str] | None = None,
         n: int = 2) -> list[dict]:
    """The paragraphs that fit best: first part and move, then the same part with another move (`fits` says which). They
    are ordered by the search index for `like`, and without it by how usual they are for the style."""
    known_move(move)
    notes = [x for x in read_notes(corpus) if (papers is None or x["paper"] in papers) and (part is None or x["part"] == part)]
    if like and like.strip():
        rank = _ranking(Path(corpus), like)
        key = lambda x: rank.get(x["path"], len(rank))
    else:
        made = {x["path"]: analyse(x["text"].replace("[equation]", "(1)")) for x in notes}
        whole = make_profile(list(made.values())) if notes else {}
        key = lambda x: sum(d["score"] for d in deviations([made[x["path"]]], whole))
    notes.sort(key=lambda x: (move is not None and x["move"] != move, key(x), x["path"]))
    return [{**x, "fits": "part and move" if move is None or x["move"] == move else "part only"} for x in notes[:n]]


def _ranking(corpus: Path, like: str) -> dict[str, int]:
    """Note path -> place in the answer of the plugin's word index."""
    if (why := no_plugin()) is not None:
        raise LookupError(f"the order by a text needs the search index: {why}")
    words = " ".join(norm(like).split()[:400])
    hits = json.loads(_plugin("bm25-index.py", "--vault", str(corpus), "query", "--top", "100", "--", words))
    rank: dict[str, int] = {}
    for h in hits:
        rank.setdefault(json.loads((corpus / h["path"]).read_text(encoding="utf-8"))["page_path"], len(rank))
    return rank


def found_lines(found: list[dict]) -> list[str]:
    if not found:
        return ["nothing fits: no paragraph of an allowed paper in this part"]
    out = []
    for x in found:
        out += [f"## {x['paper']} · {x['part']} · {x['move']} ({x['fits']}) · {x['path']}", f"({SHOWN_TEXT})", "", x["text"], "",
                "How it is built:", *x["built"], ""]
    return out[:-1]
