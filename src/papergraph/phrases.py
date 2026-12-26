"""How the sentences of a paragraph are built, next to the usual range of a style: length, openers, clause devices,
passive, pointers. It describes the wording. It does not judge the science and it changes no text.

The measures and their patterns are those of a phrase analysis made outside this repository (26 Dec 2026). They are
copied with the same definitions, so that the numbers here and there can be compared. All of them are counts by regular
expression.

A profile (`<corpus>/profiles/<style>.json`, made by papergraph.corpus) holds the range of the style for each part of a
paper. Nothing about a style is fixed in this file.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import statistics as st
import unicodedata
from pathlib import Path

from papergraph.config import PaperConfig
from papergraph.textnorm import EQUATION, REF, to_plain
from papergraph.vault.render import _doc, _report_head, _safe, _table, _View, section_name

PARTS = ("introduction", "theory", "methods", "results", "conclusion")
_PART = (("theory", r"(?<!functional )theor"), ("introduction", r"introduc|background|motivation"),
         ("conclusion", r"conclu|summary|outlook"), ("results", r"result|discussion"),
         ("methods", r"method|experiment|simulation|computation|materials|procedure"))
BACK_MATTER = re.compile(r"acknowledg|author (contributions?|information)|conflicts? of|competing|disclosure|data availab|"
                         r"supporting information|supplementary|associated content|funding|references|literature cited|"
                         r"related resources|notes$", re.I)

# ---------------------------------------------------------------- patterns, copied (see above)

ABBR = r"(Figs?|eqns?|Eqns?|Eqs?|Refs?|refs?|al|i\.e|e\.g|vs|cf|ca|approx|Tab|Sec|resp|Chem|Phys|Lett|Dr|No)\."
CONN = sorted("""however|moreover|furthermore|in addition|additionally|in contrast|by contrast|on the contrary|therefore|thus|hence|consequently|accordingly|as a result|as a consequence|here|finally|also|interestingly|similarly|likewise|nevertheless|nonetheless|on the other hand|on the one hand|in particular|particularly|specifically|notably|overall|first|firstly|second|secondly|then|instead|again|conversely|in general|generally|in fact|indeed|for this purpose|to this end|for example|for instance|in turn|subsequently|next|in summary|in conclusion|remarkably|evidently|apparently|obviously|clearly|importantly|note that|note|please note|recently|phenomenologically|for comparison|at the same time|in this context|in this case|in both cases|rather|still|yet|besides|further|taken together|altogether|currently|typically|usually|surprisingly|unfortunately|alternatively|lastly|now|in this work|in this study|in the present study""".split("|"), key=len, reverse=True)
SUB = "while|although|though|since|because|as|if|when|whereas|once|given that|unlike"
PREP = "to|for|in|at|by|due to|because of|with|from|based on|using|on|according to|considering|under|within|among|after|before|between|combining|compared|despite|owing to|employing|assuming|upon|over|through|without|given|depending|applying|taking|during"
IRR = "shown|given|found|seen|made|known|done|taken|chosen|driven|drawn|written|understood|led|kept|held|built|set|split|fit|put|obtained|described"
NOING = {"including", "during", "according", "corresponding", "being", "nothing", "something", "following", "concerning",
         "regarding", "ring", "spring", "string", "using", "long", "depending"}
HEDGE = re.compile(r"\b(?:may|might|could|can|cannot|would|should|seem\w*|appear\w*|suggest\w*|indicat\w+|likely|probabl\w+|presumabl\w+|speculat\w+|assum\w+|expect\w*|possib\w+|apparent\w*|essentially|nearly|mainly|largely|roughly)\b", re.I)
SIGNAL = re.compile(r"\b(note that|note,|would like to|point out|worth noting|it should be noted|interestingly|please note|remarkable|notably|emphasi[sz]e that|stress)", re.I)
PTR = re.compile(r"(?:Figs?\.?|Figures?|Tables?|eqns?\.?|Eqns?\.?|Eqs?\.?|Equations?|Sections?|Scheme|ESI|SI)\s*\(?[S]?\d")
_PARTICIPLE = re.compile(r"[,)] ?(?:\([^)]*\) ?)?(?:(?:thus|hence|thereby|therefore|clearly|again|likely|often|mainly|ultimately) )?(?:\w+ly )?([a-z]+ing)\b")
_PASSIVE = re.compile(rf"\b(?:is|are|was|were|be|been|being)\b(?:\s+(?:\w+ly|not|also|then|therefore|thus|hence|now|often|only|further|still|again|both|first|best|well|here|however,)){{0,2}}\s+(?:\w+ed|{IRR})\b", re.I)
_INSIDE = re.compile(r", (however|therefore|thus|hence|in contrast|moreover|instead|for example|in turn|consequently),")
_CITE = re.compile(r"""\s?\[\d{1,3}(?:\s*[,-]\s*\d{1,3})*\]
    | (?:(?<=[a-z]{3}) | (?<=[A-Za-z)\]][.,;:]) | (?<=\][+-]) | (?<=[A-Za-z]\])(?=\d\d))
      (?<!Fig\.)(?<!eqn\.)\d{1,3}(?:[,-]\d{1,3})*(?=[\s.,;:)\]'"]|$)""", re.X)
_CITE_ABBR = re.compile(r"((?:^|\s)\([A-Za-z-]{2,}\))\d{1,3}(?:[,-]\d{1,3})*(?=[\s.,;:]|$)")
_GLYPHS = str.maketrans({**dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2212", "-"), **dict.fromkeys("\u2018\u2019\u201a\u2032`\u00b4", "'"),
                         **dict.fromkeys("\u201c\u201d\u201e", '"'), "\u00ad": ""})


def norm(text: str) -> str:
    """One glyph for equal characters: ligatures, superscripts, dashes, quotes."""
    return unicodedata.normalize("NFKC", text.translate(_GLYPHS)).translate(_GLYPHS).replace("''", '"')


def split(text: str) -> list[str]:
    """The sentences of a plain text, without its citation numbers. A sentence has three words or more."""
    t = _CITE_ABBR.sub(r"\1", _CITE.sub("", norm(text))).replace("%\n", " ")
    t = re.sub(ABBR, lambda m: m.group(0)[:-1] + "\u2024", re.sub(r"\s+", " ", t).strip())
    t = re.sub(r"([.?!][\"')]*) (?=[\"'(\[]?[A-Z\[0-9])|([.!?])\"? (?=[A-Z])", lambda m: (m.group(1) or m.group(2)) + "\n", t)
    t = re.sub(r"(\(\d+\)) (?=(Here|The|This|In|For|With|Thus|We|It|At|From|By|Therefore|An?|Both|Combining)\b)", r"\1\n", t)
    return [s.replace("\u2024", ".").strip() for s in t.split("\n") if len(re.findall(r"[A-Za-z]{2,}", s)) >= 3]


def count_words(s: str) -> int:
    return sum(1 for w in s.split() if re.search(r"[A-Za-z]{2,}|^[aAI]$|^\d", w) and not re.search(r"[∫Σ{}]", w))


def opener(s: str) -> tuple[str, str]:
    """(type, first word or connector) of a sentence."""
    low = s.lower().lstrip("\"'([ ")
    for c in CONN:
        if re.match(rf"{c}\b", low):
            return "connector", c
    first = low.split()[0]
    if re.match(rf"({SUB})\b", low):
        frame = re.match(r"as (shown|illustrated|depicted|can be|expected|discussed|mentioned|outlined|seen)", low)
        return ("fronted phrase" if frame else "subordinate clause"), first
    if re.match(rf"({PREP})\b", low):
        return "fronted phrase", first
    if re.match(r"(this|these|that|those|such|it|they|both|its|their)\b", low):
        return "demonstrative", first
    if re.match(r"(we|our)\b", low):
        return "we", first
    return ("the", "the") if re.match(r"the\b", low) else ("other noun", first)


def _pointers(s: str) -> list[str]:
    out = []
    for m in PTR.finditer(s):
        before = s[:m.start()]
        if before.count("(") > before.count(")") and not re.search(r"\b(eqn|Eqn|eq)s? \($", before):
            out.append("bracket, see" if re.search(r"\(see[^)]*$", before) else "bracket, bare")
        else:
            out.append("woven, first third" if m.start() < 0.34 * len(s) else "woven, later")
    return out


def analyse(text: str) -> list[dict]:
    """One record per sentence of a plain text. Everything else in this file is made from these records."""
    out = []
    for s in split(text):
        kind, word = opener(s)
        ing = [m.group(1) for m in _PARTICIPLE.finditer(s) if m.start() > 15 and m.group(1) not in NOING
               and not re.match(r".*?, (?:and|or)\b", s[m.start():m.start() + 6])]
        out.append({"words": count_words(s), "opener": kind, "opens_with": word, "participles": ing,
                    "which": bool(re.search(r"\bwhich\b", s)), "passive": bool(_PASSIVE.search(s)),
                    "clause": [w.lower() for w in re.findall(r"\b(while|although|though|since|because|whereas)\b", s, re.I)],
                    "first_person": bool(re.search(r"\b(we|our|us)\b", s, re.I)), "inside": _INSIDE.findall(s),
                    "commas": s.count(","), "pointers": _pointers(s), "hedges": len(HEDGE.findall(s)), "signals": len(SIGNAL.findall(s))})
    return out


# ---------------------------------------------------------------- measures of a paragraph

# key -> (does the sentence count, "is ..." for one sentence, "are ..." for several)
SHARES = {
    "short_share": (lambda s: s["words"] < 12, "has under 12 words", "have under 12 words"),
    "long_share": (lambda s: s["words"] > 35, "has over 35 words", "have over 35 words"),
    "participle_share": (lambda s: bool(s["participles"]), "attaches a participle (', suggesting that')", "attach a participle (', suggesting that')"),
    "which_share": (lambda s: s["which"], "has a 'which' clause", "have a 'which' clause"),
    "clause_share": (lambda s: bool(s["clause"]), "joins a clause with 'while', 'since' or 'although'", "join a clause with 'while', 'since' or 'although'"),
    "opener_the_share": (lambda s: s["opener"] == "the", "opens with 'The'", "open with 'The'"),
    "opener_connector_share": (lambda s: s["opener"] == "connector", "opens with a connector ('However,')", "open with a connector ('However,')"),
    "opener_fronted_share": (lambda s: s["opener"] == "fronted phrase", "opens with a fronted phrase ('For the anion,')", "open with a fronted phrase ('For the anion,')"),
    "opener_clause_share": (lambda s: s["opener"] == "subordinate clause", "opens with a clause ('While ...')", "open with a clause ('While ...')"),
    "opener_demonstrative_share": (lambda s: s["opener"] == "demonstrative", "opens with 'this' or 'it'", "open with 'this' or 'it'"),
    "opener_we_share": (lambda s: s["opener"] == "we", "opens with 'We'", "open with 'We'"),
    "passive_share": (lambda s: s["passive"], "is passive", "are passive"),
    "inside_connector_share": (lambda s: bool(s["inside"]), "sets a connector off inside (', however,')", "set a connector off inside (', however,')"),
}
POINTERS = {"pointer_woven_share": (lambda p: p.startswith("woven"), "is woven into the sentence", "are woven into the sentence"),
            "pointer_bare_share": (lambda p: p == "bracket, bare", "stands in a bare bracket", "stand in bare brackets")}
RATES = ("hedges", "signals", "commas")        # per 100 sentences. The bullets set the certainty, so these are never a deviation


def _counted(paragraphs: list[list[dict]], key: str) -> tuple[int, int]:
    """(hits, sentences or pointers) of a share."""
    ss = [s for p in paragraphs for s in p]
    if key in POINTERS:
        ptr = [x for s in ss for x in s["pointers"]]
        return sum(POINTERS[key][0](x) for x in ptr), len(ptr)
    return sum(SHARES[key][0](s) for s in ss), len(ss)


def measures(paragraphs: list[list[dict]]) -> dict:
    """The measures of one paragraph, or of several together. A share without a sentence or pointer is None."""
    ss = [s for p in paragraphs for s in p]
    out: dict = {"sentences": len(ss), "words": sum(s["words"] for s in ss)}
    if not ss:
        return out
    inside = [st.pstdev([s["words"] for s in p]) for p in paragraphs if len(p) > 1]
    out |= {"words_median": st.median(s["words"] for s in ss), "words_spread": round(st.mean(inside), 1) if inside else None}
    for key in (*SHARES, *POINTERS):
        k, n = _counted(paragraphs, key)
        out[key] = round(k / n, 3) if n else None
    out["pointers"] = sum(len(s["pointers"]) for s in ss)
    return out | {f"{k}_per_100": round(100 * sum(s[k] for s in ss) / len(ss)) for k in RATES}


def make_profile(paragraphs: list[list[dict]]) -> dict:
    """The range of a style from its paragraphs. `value` is the share over all sentences, `low` and `high` are the
    quartiles of the paragraphs, `p10` and `p90` hold four paragraphs of five, `n` counts the paragraphs behind them."""
    paragraphs = [p for p in paragraphs if p]
    whole, each = measures(paragraphs), [measures([p]) for p in paragraphs if len(p) > 2]
    out = {}
    for key, value in whole.items():
        have = sorted(m[key] for m in each if m.get(key) is not None)
        if key in ("sentences", "words", "pointers") or value is None:
            continue
        at = lambda q: round(have[round(q * (len(have) - 1))], 3) if have else None
        out[key] = {"value": value, "p10": at(.1), "low": at(.25), "high": at(.75), "p90": at(.9), "n": len(have)}
    return {"paragraphs": len(paragraphs), "sentences": whole["sentences"], "measures": out}


def load_profile(corpus: Path, style: str | None = None) -> dict:
    """The profile of a style. Without a name, the only one of the corpus."""
    found = sorted((Path(corpus) / "profiles").glob("*.json"))
    hit = [p for p in found if style is None or p.stem == style]
    if len(hit) != 1:
        raise LookupError(f"{corpus} has {', '.join(p.stem for p in found) or 'no profile'}; "
                          + (f"not {style}" if style else "name one with --style"))
    return json.loads(hit[0].read_text(encoding="utf-8"))


def style_of(paper: PaperConfig, corpus: Path | None = None, style: str | None = None) -> tuple[Path | None, str | None]:
    """The corpus and the style that a question means: the given ones, else those of the paper. The style of the
    paper names one of its own corpus only."""
    corpus = corpus or paper.style_corpus
    return corpus, style or (paper.style if corpus == paper.style_corpus else None)


def target_of(profile: dict | None, part: str) -> tuple[str, dict] | None:
    """(name, target) for a part of the paper; a part that the corpus does not have uses all paragraphs."""
    if profile is None:
        return None
    return (part, profile["parts"][part]) if part in profile["parts"] else ("all", profile["parts"]["all"])


# ---------------------------------------------------------------- deviations

REPORTED = 0.2       # a share is named when chance alone gives it in less than one paragraph of five
CLEAR = 1.3          # score of a clear deviation: less than one of twenty
_TOP = 3


def _tail(k: int, n: int, p: float) -> tuple[float, bool]:
    """(probability of k or a more extreme count out of n, whether k is on the high side)."""
    p = min(max(p, 0.01), 0.99)
    pmf = lambda i: math.comb(n, i) * p ** i * (1 - p) ** (n - i)
    low, high = sum(map(pmf, range(k + 1))), sum(map(pmf, range(k, n + 1)))
    return (high, True) if high < low else (low, False)


def often(p: float) -> str:
    if p < 0.03:
        return "almost none"
    if p < 0.4:
        return f"about 1 in {round(1 / p)}"
    return "about half" if p < 0.6 else "about 2 in 3" if p < 0.72 else "about 3 in 4" if p < 0.88 else "almost all"


def _say(k: int, n: int, what: str, one: str, many: str) -> str:
    if n == 1:
        return f"the only {what} {one}" if k else f"the only {what} does not count here: none {one}"
    return f"no {what} {one}" if k == 0 else f"{'both' if n == 2 else f'all {n}'} {what}s {many}" if k == n else \
        f"{k} of {n} {what}s {one if k == 1 else many}"


def deviations(paragraphs: list[list[dict]], target: dict, top: int = _TOP) -> list[dict]:
    """The largest differences from the style, in plain words: {measure, score, clear, text}. The score is -log10 of the
    chance of such a count in a text of this style, so a short paragraph has few deviations."""
    out, m = [], measures(paragraphs)
    t = target["measures"]
    for key, (_, one, many) in (*SHARES.items(), *POINTERS.items()):
        k, n = _counted(paragraphs, key)
        if not n or key not in t:
            continue
        chance, _ = _tail(k, n, t[key]["value"])
        if chance <= REPORTED:
            what = "pointer" if key in POINTERS else "sentence"
            out.append({"measure": key, "score": round(-math.log10(max(chance, 1e-12)), 2),
                        "text": f"{_say(k, n, what, one, many)}, the style has {often(t[key]['value'])}"})
    for key, say in (("words_median", "the median sentence has {0:g} words, the style has {1:g} to {2:g}"),
                     ("words_spread", "the sentence length varies by {0:g} words, the style by {1:g} to {2:g}")):
        r, x = t.get(key), m.get(key)
        if r is None or x is None or r["p10"] is None or m["sentences"] < 3 or r["p10"] <= x <= r["p90"]:
            continue
        off = (r["p10"] - x if x < r["p10"] else x - r["p90"]) / max(r["p90"] - r["p10"], 1)
        out.append({"measure": key, "score": round(1 + off, 2), "text": say.format(x, r["low"], r["high"])})
    out.sort(key=lambda d: (-d["score"], d["measure"]))
    if sum(d["measure"] in POINTERS for d in out) > 1:        # two sides of one thing
        out.remove([d for d in out if d["measure"] in POINTERS][1])
    return [{**d, "clear": d["score"] >= CLEAR} for d in out[:top]]


def target_lines(target: dict) -> list[str]:
    """The target of a style for one part of a paper, in five lines."""
    m, pct = target["measures"], lambda k: f"{round(100 * m[k]['value'])} %" if k in m else "none"
    span = lambda k: f"{m[k]['low']:g} to {m[k]['high']:g}" if k in m and m[k]["low"] is not None else "unknown"
    return [f"Length: median {m['words_median']['value']:g} words (paragraphs {span('words_median')}), {pct('long_share')} over 35 words, "
            f"{pct('short_share')} under 12. The length varies by {span('words_spread')} words inside a paragraph.",
            f"Openers: {pct('opener_the_share')} 'The', {pct('opener_connector_share')} connector, {pct('opener_fronted_share')} fronted phrase, "
            f"{pct('opener_demonstrative_share')} 'this' or 'it', {pct('opener_we_share')} 'We', {pct('opener_clause_share')} clause.",
            f"Clauses: {pct('participle_share')} attach a participle, {pct('which_share')} a 'which' clause, {pct('clause_share')} use 'while', "
            f"'since' or 'although', {pct('inside_connector_share')} set a connector off inside.",
            f"Voice: {pct('passive_share')} passive. {m['hedges_per_100']['value']} hedges and modals in 100 sentences.",
            f"Pointers: {pct('pointer_woven_share')} woven into the sentence, {pct('pointer_bare_share')} in a bare bracket."
            if "pointer_woven_share" in m else "Pointers: none in these paragraphs."]


# ---------------------------------------------------------------- a paper

_NAMED = re.compile(r"(?:Figs?|Figures?|Tabs?|Tables?|[Ee]qns?|Eqs?|[Ee]quations?|Sections?|Secs?|Schemes?|Refs?)\.?\s*\(?$|\[ref\][a-z]?\)?\s*(?:,|and|to|-|–)\s*\(?$")
_LIST = re.compile(r"\\begin\s*\{(?:itemize|enumerate|description)\}|^\s*\\item\b", re.M)


def _symbol(m: re.Match) -> str:
    """Inline mathematics as the count sees it in a printed paper: numbers are words, symbols are not."""
    tex = re.sub(r"[_^]\s*(?:\{[^{}]*\}|\\?\w+)", "", m.group(1))
    numbers = re.findall(r"(?<![\w.])\d+(?:\.\d+)?", tex)
    return " ".join((["Q"] if re.search(r"[A-Za-z]", tex) or not numbers else []) + numbers)


def paper_text(raw: str) -> str:
    """The LaTeX of a paragraph as the printed text that the patterns expect: `Fig.~\\ref{x}` -> "Fig. 1", a displayed
    equation -> "(1)", `$R_1$` -> one symbol."""
    t = re.sub(r"\$([^$]+)\$", _symbol, to_plain(raw)).replace(EQUATION, "(1)")
    out, at = "", 0
    for m in re.finditer(re.escape(REF), t):
        out += t[at:m.start()] + ("1" if _NAMED.search(t[:m.start()]) else "Fig. 1")
        at = m.end()
    return " ".join((out + t[at:]).split())


def is_prose(raw: str) -> bool:
    return not _LIST.search(raw) and bool(split(paper_text(raw)))


def part_of(titles: list[str]) -> str:
    """The part of a paper that a section belongs to, from its title and those around it, outermost first."""
    for title in titles:
        for part, rx in _PART:
            if re.search(rx, title, re.I):
                return part
    return "unknown"


def unit_part(v: _View, uid: str) -> str:
    titles, u = [], v.by_id[uid]
    if u["kind"] == "abstract":
        return "abstract"
    while u is not None:
        if u["kind"] == "section":
            titles.insert(0, section_name(u["title"]))
        u = v.by_id.get(u["parent_id"])
    if titles and BACK_MATTER.search(titles[0]):
        return "back matter"
    return part_of([*titles[:1], Path(v.by_id[uid]["file"]).stem, *titles[1:]])   # sections/method.tex: a title that does not say it


def _si_files(v: _View) -> set[str]:
    """The files of the SI, also of an SI that the main file includes: the configured SI file and all behind it."""
    files = list(v.parts)
    start = files.index(v.paper.si) if v.paper.si in files else len(files)
    return {*files[start:], *(f for f in files if not v.is_main(f))}


def _prose_units(v: _View) -> list[sqlite3.Row]:
    """The paragraphs and the abstract of the main part that are prose: no draft bullets, no front or back matter."""
    si = _si_files(v)
    return [u for u in v.live if u["kind"] in ("abstract", "paragraph") and u["file"] not in si and u["id"] in v.raw
            and (u["kind"] == "abstract" or u["parent_id"]) and unit_part(v, u["id"]) != "back matter" and is_prose(v.raw[u["id"]])]


def unit_profile(v: _View, uid: str, profile: dict | None = None) -> dict | None:
    """The phrase profile of one paragraph, None when it has no prose."""
    raw = v.raw.get(uid)
    if raw is None or not is_prose(raw):
        return None
    sentences, part = analyse(paper_text(raw)), unit_part(v, uid)
    target = target_of(profile, part)
    return {"unit": uid, "part": part, "section": v.section_title(v.by_id[uid]["parent_id"]) or "Abstract", **measures([sentences]),
            "openers": [s["opener"] for s in sentences], "target": target[0] if target else None,
            "deviations": deviations([sentences], target[1]) if target else []}


def phrases_data(conn: sqlite3.Connection, paper: PaperConfig, uid: str | None = None, profile: dict | None = None,
                 view: _View | None = None) -> dict:
    """The phrase profile of every prose paragraph, largest deviation first, and of each part as a whole. With `uid`,
    of one paragraph. LookupError when it has no prose."""
    v = view or _View(conn, paper)
    head = {"paper": paper.key, "sha": v.sha, "style": profile["style"] if profile else None}
    if uid is not None:
        u = v.by_id.get(uid)
        if u is None or u["retired_snapshot"] is not None or u["kind"] not in ("abstract", "paragraph"):
            raise LookupError(f"{uid} is not a live paragraph or abstract of {paper.key}")
        one = unit_profile(v, uid, profile)
        if one is None:
            raise LookupError(f"{uid} has no prose: draft bullets have no phrase profile")
        target = target_of(profile, one["part"])
        return {**head, "units": [one], "target": target[1] if target else None}
    units = [unit_profile(v, u["id"], profile) for u in _prose_units(v)]
    parts = {}
    for part in dict.fromkeys(u["part"] for u in units):
        texts, target = [analyse(paper_text(v.raw[u["unit"]])) for u in units if u["part"] == part], target_of(profile, part)
        parts[part] = {"paragraphs": len(texts), **measures(texts), "target": target[0] if target else None,
                       "deviations": deviations(texts, target[1]) if target else []}
    units.sort(key=lambda u: -sum(d["score"] for d in u["deviations"]))     # stable: reading order for equal ones
    return {**head, "parts": parts, "units": units}


def percent(x: float | None) -> str:
    return "" if x is None else f"{round(100 * x)}"


_COLUMNS = ("Sentences", "Median words", "Over 35 %", "Passive %", "'The' %", "Pointers woven %")


def _cells(m: dict) -> list[object]:
    return [m["sentences"], f"{m['words_median']:g}", *(percent(m[k]) for k in ("long_share", "passive_share", "opener_the_share", "pointer_woven_share"))]


def _said(m: dict) -> str:
    return ". ".join(("(clear) " if d["clear"] else "") + d["text"] for d in m["deviations"]) or "none"


def phrases_lines(data: dict) -> list[str]:
    if "parts" not in data:
        return _unit_lines(data)
    if not data["units"]:
        return ["no prose paragraph in the main text"]
    style = f"style {data['style']}" if data["style"] else "no style: name a corpus with --corpus"
    out = [f"# {data['paper']} {data['sha']}, {style}", "", "## Parts, all paragraphs together", ""]
    out += [f"{p}: {m['paragraphs']} paragraphs, {m['sentences']} sentences, median {m['words_median']:g} words\n    "
            + ("\n    ".join(("! " if d["clear"] else "- ") + d["text"] for d in m["deviations"]) or "- no deviation") for p, m in data["parts"].items()]
    out += ["", "## Paragraphs, largest deviation first (! = clear, less than 1 in 20 by chance)", "",
            f"{'unit':7} {'part':13} {'sent':>4} {'med':>4} {'>35%':>4} {'pas%':>4} {'The%':>4}  deviations"]
    for u in data["units"]:
        c, texts = _cells(u), [("! " if d["clear"] else "- ") + d["text"] for d in u["deviations"]] or ["- none"]
        out.append(f"{u['unit']:7} {u['part']:13} {c[0]:>4} {c[1]:>4} {c[2]:>4} {c[3]:>4} {c[4]:>4}  {texts[0]}")
        out += [" " * 47 + x for x in texts[1:]]
    return out


def _unit_lines(data: dict) -> list[str]:
    u, t = data["units"][0], data["target"]
    out = [f"{u['unit']} in {u['section']} ({u['part']}): {u['sentences']} sentences, {u['words']} words"]
    out.append(f"style {data['style']}, target of: {u['target']} ({t['paragraphs']} paragraphs)" if t else "no style: name a corpus with --corpus")
    out += ["", f"{'measure':28} {'here':>6}" + ("  style  half of its paragraphs" if t else "")]
    for key in ("words_median", "words_spread", *SHARES, *POINTERS):
        if u[key] is None:
            continue
        share = key.endswith("_share")
        show = lambda x: "" if x is None else f"{percent(x)} %" if share else f"{x:g}"
        r = t["measures"].get(key) if t else None
        out.append(f"{key:28} {show(u[key]):>6}" + (f"  {show(r['value']):>5}  {show(r['low'])} to {show(r['high'])}" if r else ""))
    out += ["", "openers: " + ", ".join(u["openers"])]
    return out + ["", "largest deviations (! = clear):"] + ([("! " if d["clear"] else "- ") + d["text"] for d in u["deviations"]] or ["none"]) if t else out


# ---------------------------------------------------------------- the vault

PROPERTIES = ("words_median", "long_share", "passive_share", "opener_the_share")     # shares in percent


def phrase_properties(v: _View, uid: str) -> list[tuple[str, object]]:
    """The properties of a paragraph note: whole numbers, shares in percent. A paragraph without prose has none."""
    if v.by_id[uid]["retired_snapshot"] is not None or (m := unit_profile(v, uid)) is None:
        return []
    return [("sentences", m["sentences"]), *((k, round(m[k] * (100 if k.endswith("_share") else 1))) for k in PROPERTIES)]


def paper_profile(paper: PaperConfig) -> tuple[dict | None, str]:
    """(the profile that the config names, why there is none). A sync must not fail because the corpus is away."""
    if paper.style_corpus is None:
        return None, "No style is set (`style_corpus` in the config), so there is no target."
    try:
        return load_profile(paper.style_corpus, paper.style), ""
    except (LookupError, OSError, ValueError) as e:
        return None, f"No target: {e}."


def phrases_note(v: _View, conn: sqlite3.Connection) -> str:
    """`wiki/reports/phrases.md`: the paragraphs by deviation, with links to their notes."""
    profile, why = paper_profile(v.paper)
    data = phrases_data(conn, v.paper, profile=profile, view=v)
    lines = _report_head(v, "Phrases")
    lines += [f"How the sentences are built, next to the style `{data['style']}`." if data["style"] else
              f"How the sentences are built. {_safe(why)}", "",
              "- It counts words and forms. It does not judge the science, and it changes no text.",
              "- A clear deviation comes by chance in less than 1 of 20 texts of the style.", "", "## Parts", ""]
    if not data["units"]:
        return _doc(lines + ["No prose paragraph in the main text."])
    lines += _table(["Part", "Paragraphs", *_COLUMNS, "Deviations"],
                    [[p, m["paragraphs"], *_cells(m), _said(m)] for p, m in data["parts"].items()])
    lines += ["", "## Paragraphs, largest deviation first", ""]
    lines += _table(["Unit", "Section", *_COLUMNS, "Deviations"],
                    [[v.unit_link(v.by_id[u["unit"]]), u["section"], *_cells(u), _said(u)] for u in data["units"]])
    return _doc(lines)
