"""Mathematics in words, so that a word search finds it: `$t^{-3/2}$` -> "t to the power minus three halves".

For the search line of a note only. It covers the common patterns and drops what it does not know; the exact
formula stays in the LaTeX of the note.
"""
from __future__ import annotations

import re

_INLINE = re.compile(r"\$([^$]+)\$")
_LAYOUT = re.compile(
    r"\\(?:begin|end)\s*\{[^{}]*\}|\\label\s*\{[^{}]*\}|\\\\(?:\[[^\]]*\])?|\\[,;:!>\s]|[&~]"
    r"|\\(?:left|right|[bB]igg?[lrm]?|q?quad|displaystyle|textstyle|limits|nonumber|notag|langle|rangle)(?![A-Za-z])")
_STYLE = r"math[a-z]+|text[a-z]*|boldsymbol|bm|operatorname|mbox"
_ARG = r"\s*\{([^{}]*)\}"
_WORDS = {"ll": "much less than", "gg": "much greater than", "approx": "approximately", "sim": "about", "simeq": "about",
          "le": "at most", "leq": "at most", "ge": "at least", "geq": "at least", "neq": "not equal to", "ne": "not equal to",
          "to": "to", "rightarrow": "to", "longrightarrow": "to", "propto": "proportional to", "infty": "infinity",
          "int": "integral", "pm": "plus or minus", "cdot": "times", "circ": "degrees", "prime": "'",
          "dots": "...", "ldots": "...", "cdots": "...", "lvert": "|", "rvert": "|"}
_COUNT = dict(enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1))
_PART = {2: "half", 3: "third", 4: "quarter", 5: "fifth", 6: "sixth", 7: "seventh", 8: "eighth", 9: "ninth", 10: "tenth"}


def _fraction(a: str, b: str) -> str:
    """3, 2 -> three halves; anything but small numbers -> a over b."""
    a, b = a.strip(), b.strip()
    n, d = (int(x) if x.isdigit() else 0 for x in (a, b))
    if n not in _COUNT or d not in _PART:
        return f"{a} over {b}"
    part = _PART[d] if n == 1 else "halves" if d == 2 else _PART[d] + "s"
    return f"{_COUNT[n]} {part}"


def _raised(m: re.Match) -> str:
    x = m.group(1).strip()
    if not m.string[:m.start()].strip() or m.string[m.start() - 1] in "([":
        return x                               # a mass number: ^{1}H
    power = {"2": "squared", "3": "cubed"}.get(x) or (f"to the power {x}" if re.search(r"\d", x) else x)
    return f" {power} "


def _lowered(m: re.Match) -> str:
    x = m.group(1).strip()
    return x if x[:1].isdigit() else f"_{x}" if len(x) == 1 else f" {x} "   # R1, D_I, G inter


# Applied to the innermost braces first; every step removes at least one pair.
_STEPS = (
    (re.compile(r"\\(?:" + _STYLE + r")(?![A-Za-z])" + _ARG), r"\1"),
    (re.compile(r"\\[tdc]?frac" + _ARG + _ARG), lambda m: f" {_fraction(m.group(1), m.group(2))} "),
    (re.compile(r"\\sqrt\s*(?:\[[^\]]*\])?" + _ARG), r" square root of \1 "),
    (re.compile(r"\^" + _ARG), _raised),
    (re.compile(r"_" + _ARG), _lowered),
    (re.compile(r"\\(?![tdc]?frac|sqrt)([A-Za-z]+)" + _ARG), r" \1 \2 "),
)
_GROUP = re.compile(r"\{([^{}]*)\}")


def math_words(tex: str) -> str:
    """A formula (without its dollar signs, or a whole display environment) in words."""
    t = _LAYOUT.sub(" ", tex).replace("\\{", "(").replace("\\}", ")").replace("--", "–")
    t = re.sub(r"\\(int|sum|prod)(?![A-Za-z])", lambda m: f" {_WORDS.get(m.group(1), m.group(1))} ", t)   # limits follow
    t = re.sub(r"\\([tdc]?frac)\s*(\d)\s*(\d)", r"\\\1{\2}{\3}", t)                    # \tfrac12
    t = re.sub(r"([\^_])\s*(\\[A-Za-z]+(?!\s*\{)|[^\s{}\\])", r"\1{\2}", t)           # x^2, x_\alpha
    while "{" in t:
        for pattern, new in _STEPS:
            t, n = pattern.subn(new, t)
            if n:
                break
        else:
            t, n = _GROUP.subn(r"\1", t, count=1)
            if not n:
                break                          # unbalanced
    t = re.sub(r"\\([A-Za-z]+)", lambda m: " " + _WORDS.get(m.group(1), m.group(1)), t)
    t = re.sub(r"(?<![\w.])(\d+)\s*/\s*(\d+)(?![\w.])", lambda m: _fraction(*m.groups()) if int(m.group(2)) in _PART
               else m.group(0), t)
    for sign, word in (("-", "minus"), ("−", "minus"), ("<", "less than"), (">", "greater than")):
        t = t.replace(sign, f" {word} ")
    t = " ".join(re.sub(r"[\\{}$^]", " ", t).split())
    return re.sub(r"\s+([,.;:)\]'])", r"\1", re.sub(r"([(\[])\s+", r"\1", t))


def spoken(plain: str | None) -> str:
    """Plain text of a unit (textnorm.to_plain keeps inline math verbatim) with its mathematics in words."""
    text = _INLINE.sub(lambda m: math_words(m.group(1)), plain or "").replace("$", "")
    return " ".join(text.replace("](", "] (").replace("[[", "[ [").split())   # neither is a link here
