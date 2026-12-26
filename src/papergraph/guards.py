"""Edit gates: what the new text of one unit may not do to the paper. Pure functions over raw LaTeX.

Structure is read from the masked text (texlex), so comments and verbatim material never count.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

from papergraph.texlex import Span, brace_errors, lex
from papergraph.texparse import EQUATION_ENVS, FLOAT_ENVS

_OPT = r"\s*(?:\[[^\]]*\]\s*)*"
_CITE = re.compile(r"\\[A-Za-z]*[Cc]ite[A-Za-z]*\*?" + _OPT + r"\{([^{}]*)\}")
_REF = re.compile(r"\\(?!hyperref)[A-Za-z]*ref\*?" + _OPT + r"\{([^{}]*)\}")
_REF_RANGE = re.compile(r"\\[A-Za-z]*refrange\*?\s*\{([^{}]*)\}\s*\{([^{}]*)\}")
_HYPERREF = re.compile(r"\\hyperref\s*\[([^\]]*)\]")
_LABEL = re.compile(r"\\label\s*\{([^{}]*)\}")
_GRAPHICS = re.compile(r"\\includegraphics\*?" + _OPT + r"\{([^{}]*)\}")
_INCLUDE = re.compile(r"\\(?:input|include|subfile|import|subimport)(?![A-Za-z])\*?\s*(\{[^{}]*\}(?:\s*\{[^{}]*\})?|\S+)")
_KEY_NOISE = re.compile(r"\[[^\]]*\]|\*")
_DISPLAY_MATH = re.compile(r"\\begin\s*\{(" + "|".join(re.escape(e) for e in EQUATION_ENVS) + r")\}.*?\\end\s*\{\1\}"
                           r"|\\\[.*?\\\]|(?<!\\)\$\$.*?\$\$", re.S)
_CONTROL = re.compile(r"\\([A-Za-z]+|[^A-Za-z\s])")
_DEFINITION = re.compile(r"\\(?:(?:new|renew|provide)command|DeclareRobustCommand)\s*\*?\s*\{?\s*"
                         r"\\([A-Za-z@]+|[^A-Za-z@\s])|\\def\s*\\([A-Za-z@]+|[^A-Za-z@\s])")
_HEADING = re.compile(r"\\(?:part|chapter|(?:sub){0,2}section|(?:sub)?paragraph)(?![A-Za-z])")
_FLOAT = re.compile(r"\\begin\s*\{(?:" + "|".join(FLOAT_ENVS) + r")\*?\}")
_INCLUDE_CMD = re.compile(r"\\(?:input|include|subfile|import|subimport|includeonly|InputIfFileExists)(?![A-Za-z])")
_DOCUMENT = re.compile(r"\\(?:begin|end)\s*\{document\}|\\endinput(?![A-Za-z])")
_ENV = re.compile(r"\\(begin|end)\s*\{([^{}]*)\}")
PARAGRAPH_MARKER = re.compile(r"\s*-{2,}\s*paragraph\s*-{2,}\s*")   # the comment that starts a paragraph of a draft (prepare.py)
_LIST = re.compile(r"\\begin\s*\{(itemize|enumerate|description)\}(.*?)\\end\s*\{\1\}", re.S)
_LINE_BREAK = "\x00\x00"   # stands for `\\`, so that `\\[2pt]` does not read as `\[`

ANCHOR_KINDS = ("citation", "reference", "label", "display equation", "graphic", "included file", "project macro")


def _masked(tex: str) -> str:
    return lex(tex).masked.replace("\\\\", _LINE_BREAK)


def project_macros(sources: Iterable[str]) -> frozenset[str]:
    """Names of the control sequences that the project's own files define."""
    return frozenset(m.group(1) or m.group(2) for s in sources for m in _DEFINITION.finditer(_masked(s)))


def anchors(tex: str, macros: frozenset[str]) -> dict[str, Counter[str]]:
    """How often the text uses each citation key, reference target, label, ... per ANCHOR_KINDS."""
    m = _masked(tex)

    def keys(*groups: str) -> list[str]:
        out = ("".join(_KEY_NOISE.sub("", k).split()) for g in groups for k in g.split(","))
        return [k for k in out if k]
    squeeze = lambda s: "".join(s.split())
    return dict(zip(ANCHOR_KINDS, (
        Counter(k for c in _CITE.finditer(m) for k in keys(c.group(1))),
        Counter([k for c in _REF.finditer(m) for k in keys(c.group(1))]
                + [k for c in _REF_RANGE.finditer(m) for k in keys(*c.groups())]
                + [k for c in _HYPERREF.finditer(m) for k in keys(c.group(1))]),
        Counter(squeeze(c) for c in _LABEL.findall(m)),
        Counter(squeeze(c.group(0)) for c in _DISPLAY_MATH.finditer(m)),
        Counter(squeeze(c) for c in _GRAPHICS.findall(m)),
        Counter(squeeze(c) for c in _INCLUDE.findall(m)),
        Counter("\\" + c for c in _CONTROL.findall(m) if c in macros))))


def check_anchors(old: str, new: str, macros: frozenset[str]) -> tuple[list[str], list[str]]:
    """(changes of the anchor sets, changes of how often an anchor repeats)."""
    a, b = anchors(old, macros), anchors(new, macros)
    changes, repeats = [], []
    for kind in ANCHOR_KINDS:
        # an equation is paper text and stays out of the report
        name = (lambda k: "") if kind == "display equation" else (lambda k: " " + k)
        changes += [f"dropped {kind}{name(k)}" for k in a[kind] if k not in b[kind]]
        changes += [f"added {kind}{name(k)}" for k in b[kind] if k not in a[kind]]
        repeats += [f"{kind}{name(k)} used {a[kind][k]} -> {b[kind][k]} times" for k in a[kind]
                    if k in b[kind] and a[kind][k] != b[kind][k]]
    if not changes and list(a["display equation"]) != list(b["display equation"]):   # a Counter keeps the order of first use
        changes.append("changed the order of the display equations")
    return changes, repeats


def _nesting_errors(masked: str) -> int:
    stack: list[str] = []
    errors = 0
    for what, env in _ENV.findall(masked):
        if what == "begin":
            stack.append(env)
        elif stack and stack[-1] == env:
            stack.pop()
        else:
            errors += 1
    return errors + len(stack)


def balance_errors(tex: str) -> int:
    """Number of unbalanced braces and of environments that do not pair up."""
    m = _masked(tex)
    return len(brace_errors(m, Span(0, len(m)))) + _nesting_errors(m)


def check_structure(old: str, new: str, kind: str) -> list[str]:
    """Reasons why the new text would not stay one block of the same kind."""
    m = _masked(new)
    if not m.strip():
        return ["the text is empty; removing a unit is not supported"]
    out = []
    if m[0].isspace() or m[-1].isspace():
        out.append("the text starts or ends with a comment, \\verb or white space")
    cut = lambda tex: (len(tex) - len(tex.rstrip("\\"))) % 2   # it would escape whatever follows the unit
    if cut(new) and not cut(old):
        out.append("the text ends with a single backslash")
    if brace_errors(m, Span(0, len(m))):
        out.append("unbalanced braces")
    if _nesting_errors(m):
        out.append("\\begin and \\end do not pair up")
    for pattern, what in ((_HEADING, "a heading command"), (_FLOAT, "a float environment"),
                          (_INCLUDE_CMD, "an include command"), (_DOCUMENT, "a command that ends the document")):
        if pattern.search(m):
            out.append(f"contains {what}")
    empty_list = lambda tex: any("\\item" not in body for _, body in _LIST.findall(_masked(tex)))
    if empty_list(new) and not empty_list(old):
        out.append("contains a list without \\item")
    markers = lambda tex: sum(1 for c in lex(tex).comments if PARAGRAPH_MARKER.fullmatch(c.text))
    if markers(new) != markers(old):
        out.append("adds or drops a paragraph marker (`% --- paragraph ---`)")
    blank = lambda tex: any(not line.strip() for line in tex.strip().split("\n"))
    # Only an abstract can hold blank lines and stay one unit; it keeps them if it already has some.
    if blank(new) and not (kind == "abstract" and blank(old)):
        out.append("contains a blank line, which would split the unit")
    return out


def check_encoding(old: str, new: str) -> list[str]:
    try:
        new.encode("utf-8")
    except UnicodeEncodeError:
        return ["not valid UTF-8"]
    bad = {c for c in new if c == "\ufffd" or (ord(c) < 32 and c not in "\t\r\n")} - set(old)
    return ["not valid UTF-8 text (a replacement or control character)"] if bad else []
