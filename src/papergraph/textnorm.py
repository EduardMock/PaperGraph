"""Text normalisation: whitespace-insensitive hashing and plain-text rendering."""
from __future__ import annotations

import hashlib
import logging
import re

from pylatexenc.latex2text import LatexNodes2Text

from papergraph.texlex import CITE_NAME

_WS = re.compile(r"\s+")
_REFS = re.compile(r"\\(" + CITE_NAME + r"|ref|cref|Cref|eqref|autoref|pageref|label)\*?(?:\s*\[[^\]]*\])*\s*\{[^{}]*\}")
REF = "[ref]"
_REF_TEXT = {"ref": REF, "cref": REF, "Cref": REF, "eqref": REF, "autoref": REF, "pageref": REF,
             "citeauthor": "[author]", "Citeauthor": "[author]", "citeyear": "[year]", "citeyearpar": "[year]"}
_LOGOS = re.compile(r"\\(LaTeXe|LaTeX|BibTeX|TeX)(?![A-Za-z])(?:\{\})?")
_LOGO_TEXT = {"LaTeXe": "LaTeX2e", "LaTeX": "LaTeX", "BibTeX": "BibTeX", "TeX": "TeX"}
_DIM = r"-?\s*(?:\d+\.?\d*|\.\d+)\s*(?:fil+|[a-z]{2})"
_SPACING = re.compile(
    r"\\[hv]skip\s*" + _DIM + r"(?:\s*(?:plus|minus)\s*" + _DIM + r")*(?:\s*\\relax(?![A-Za-z]))?"
    r"|\\[hv]space\*?\s*\{[^{}]*\}|\\hfill(?![A-Za-z])|\\relax(?![A-Za-z])")
_CMD_ARG_FALLBACK = re.compile(r"\\[a-zA-Z]+\*?")
_CONTROL_SPACE = re.compile(r"\\\s")
_DISPLAY_ENVS = "equation|align|gather|multline|eqnarray|displaymath"
_DISPLAY_MATH = re.compile(
    r"\$\$.*?\$\$|(?<!\\)\\\[.*?\\\]"  # a line break \\[2pt] is not an opener
    r"|\\begin\s*\{(" + _DISPLAY_ENVS + r")(\*?)\}.*?\\end\s*\{\1\2\}", re.S)
_INLINE_MATH = re.compile(r"(\$[^$]+\$)")
_LEFTOVER = re.compile(r"\\\\|\\[A-Za-z@]+\*?|\\.|[&{}]")
# pylatexenc drops the argument of these; they only style or box their text
_TEXT_WRAPPERS = re.compile(r"\\(?:texttt|mbox|hbox|textsf|textrm|textup|textnormal|textmd)\s*(?=\{)")
_SPACE_BEFORE = re.compile(r"\s+([.,;:!?)\]])")
_AMP = "\ue000"  # stands in for an escaped ampersand while alignment marks are removed
EQUATION = "[equation]"
TEXT_VERSION = "6"   # bump when to_plain or the parser changes, so the next sync re-parses the stored commit
_TEXT_MACRO = re.compile(r"\\(?:re)?newcommand\*?\s*\{?\\([A-Za-z]+)\}?\s*\{([^{}\\%\n]*)\}")
_MACRO_USE = re.compile(r"\\([A-Za-z]+)(?![A-Za-z])(?:\{\})?")

logging.getLogger("pylatexenc").setLevel(logging.ERROR)


def normalize(tex: str) -> str:
    return _WS.sub(" ", tex).strip()


def text_hash(tex: str) -> str:
    return hashlib.sha256(normalize(tex).encode("utf-8")).hexdigest()


def lf(text: str) -> str:
    """Text with Unix line ends, as edits are stored and vault files are written."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def same_tex(a: str, b: str) -> bool:
    """Equal raw texts, whatever their line ends and outer white space."""
    return lf(a).strip() == lf(b).strip()


def _clean(text: str) -> str:
    """Remove leftover commands, line breaks, alignment marks and braces outside inline math."""
    parts = _INLINE_MATH.split(text)
    return "".join(p if i % 2 else _LEFTOVER.sub(" ", p) for i, p in enumerate(parts))


def text_macros(source: str) -> dict[str, str]:
    """The author's own text shorthands: zero-argument \\newcommand definitions whose body is plain text,
    such as a tool name. Returned as name -> text."""
    return {m.group(1): m.group(2).strip() for m in _TEXT_MACRO.finditer(source)}


def to_plain(tex: str, macros: dict[str, str] | None = None) -> str:
    """Plain text of a LaTeX fragment: display math becomes [equation], inline $...$ is kept verbatim,
    a cross-reference becomes [ref] (\\citeauthor [author], \\citeyear [year]) and other citations vanish.
    `macros` (see text_macros) are written out, so a name defined as a shorthand does not vanish."""
    if macros:
        tex = _MACRO_USE.sub(lambda m: macros.get(m.group(1), m.group(0)), tex)
    tex = _LOGOS.sub(lambda m: _LOGO_TEXT[m.group(1)], _SPACING.sub(" ", tex))
    stripped = _REFS.sub(lambda m: _REF_TEXT.get(m.group(1), ""), tex).replace("~", " ").replace("\\&", _AMP)
    stripped = _TEXT_WRAPPERS.sub("", _DISPLAY_MATH.sub(f" {EQUATION} ", stripped))
    try:
        out = LatexNodes2Text(math_mode="verbatim").latex_to_text(stripped)
    except Exception:
        out = _CMD_ARG_FALLBACK.sub("", _CONTROL_SPACE.sub(" ", stripped))
    # a removed \cite or \ref leaves its space behind: "frames ." -> "frames."
    return _SPACE_BEFORE.sub(r"\1", normalize(_clean(out).replace(_AMP, "&")))


def count_words(tex: str, macros: dict[str, str] | None = None) -> int:
    return sum(1 for tok in to_plain(tex, macros).split() if any(ch.isalnum() for ch in tok))
