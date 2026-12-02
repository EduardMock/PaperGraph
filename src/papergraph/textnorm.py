"""Text normalisation: whitespace-insensitive hashing and plain-text rendering."""
from __future__ import annotations

import hashlib
import re

from pylatexenc.latex2text import LatexNodes2Text

_WS = re.compile(r"\s+")
_REFS = re.compile(r"\\(?:cite[a-zA-Z]*|ref|cref|Cref|eqref|autoref|label)\*?(?:\s*\[[^\]]*\])*\s*\{[^{}]*\}")
_CMD_ARG_FALLBACK = re.compile(r"\\[a-zA-Z]+\*?")
_CONTROL_SPACE = re.compile(r"\\\s")


def normalize(tex: str) -> str:
    return _WS.sub(" ", tex).strip()


def text_hash(tex: str) -> str:
    return hashlib.sha256(normalize(tex).encode("utf-8")).hexdigest()


def to_plain(tex: str) -> str:
    stripped = _REFS.sub("", tex).replace("~", " ")
    try:
        out = LatexNodes2Text(math_mode="verbatim").latex_to_text(stripped)
    except Exception:
        out = _CMD_ARG_FALLBACK.sub("", _CONTROL_SPACE.sub(" ", stripped))
        out = out.replace("{", "").replace("}", "")
    return normalize(out)


def count_words(tex: str) -> int:
    return sum(1 for tok in to_plain(tex).split() if any(ch.isalnum() for ch in tok))
