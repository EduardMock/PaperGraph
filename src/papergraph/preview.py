"""Previews for the viewer: figure images from the mirror and tables parsed from their LaTeX."""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from papergraph.textnorm import to_plain

_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf", ".eps", ".ps")
_CTYPE = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
          ".svg": "image/svg+xml", ".pdf": "application/pdf", ".eps": "application/postscript",
          ".ps": "application/postscript"}
# Vector formats a browser cannot show: tool, its command line (input, output stem) and the PNG it writes.
# An EPS need not end its page, so gs is given a closing showpage; the first page is the figure.
_GS = ["gs", "-q", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=png16m", "-r130"]
_RASTERISE = {
    ".pdf": ("pdftocairo", lambda src, out: ["pdftocairo", "-png", "-singlefile", "-r", "130", src, out], "out.png"),
    ".eps": ("gs", lambda src, out: [*_GS, "-dEPSCrop", f"-sOutputFile={out}%d.png", src, "-c", "showpage"], "out1.png"),
    ".ps": ("gs", lambda src, out: [*_GS, f"-sOutputFile={out}%d.png", src, "-c", "showpage"], "out1.png"),
}
_TABULAR = re.compile(r"\\begin\{(tabular[x*]?|longtable)\}(.*?)\\end\{\1\}", re.S)
_RULES = re.compile(r"\\(?:hline|toprule|midrule|bottomrule|endhead|endfirsthead|endfoot|endlastfoot)\b"
                    r"|\\(?:cmidrule|cline)(?:\([^)]*\))?\{[^{}]*\}")
_MULTI = re.compile(r"\\multi(?:column|row)\{[^{}]*\}\{[^{}]*\}")
_ROW = re.compile(r"\\\\(?:\[[^\]]*\])?")
_CELL = re.compile(r"(?<!\\)&")


def resolve_graphic(name: str, tree: list[str]) -> str | None:
    """Tree path of an \\includegraphics argument: exact path, else the same stem with a known
    extension anywhere in the tree (\\graphicspath), raster formats first."""
    if name in tree:
        return name
    want = PurePosixPath(name)
    for ext in _EXTS:
        target = want.name if want.suffix else want.name + ext
        hits = sorted(p for p in tree if PurePosixPath(p).name == target)
        exact = [p for p in hits if p.endswith(str(want) if want.suffix else str(want) + ext)]
        if exact or hits:
            return (exact or hits)[0]
        if want.suffix:
            break
    return None


def image(data: bytes, path: str, cache_dir: Path | None) -> tuple[bytes, str]:
    """Browser-ready bytes and content type. PDFs (with pdftocairo) and EPS/PS files (with
    ghostscript) become a PNG of their first page, cached by content hash; without the tool the
    file itself is returned."""
    ext = PurePosixPath(path).suffix.lower()
    tool = _RASTERISE.get(ext)
    if tool is None or shutil.which(tool[0]) is None:
        return data, _CTYPE.get(ext, "application/octet-stream")
    cached = cache_dir / (hashlib.sha256(data).hexdigest()[:32] + ".png") if cache_dir else None
    if cached is not None and cached.is_file():
        return cached.read_bytes(), "image/png"
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / ("in" + ext)
        src.write_bytes(data)
        r = subprocess.run(tool[1](str(src), str(Path(tmp) / "out")), capture_output=True)
        out = Path(tmp) / tool[2]
        if r.returncode != 0 or not out.is_file():
            return data, _CTYPE[ext]
        png = out.read_bytes()
    if cached is not None:
        cached.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = cached.with_suffix(".tmp")
        tmp_path.write_bytes(png)
        tmp_path.replace(cached)
    return png, "image/png"


def _args(body: str, n: int) -> str:
    """Skip `n` leading brace groups (the column spec) of a tabular body."""
    i = 0
    for _ in range(n):
        while i < len(body) and body[i].isspace():
            i += 1
        if i < len(body) and body[i] == "[":           # optional position argument
            i = body.find("]", i) + 1
            while i < len(body) and body[i].isspace():
                i += 1
        if i >= len(body) or body[i] != "{":
            return body[i:]
        depth = 0
        for j in range(i, len(body)):
            depth += body[j] == "{"
            depth -= body[j] == "}"
            if depth == 0:
                i = j + 1
                break
        else:
            return ""
    return body[i:]


def table_rows(tex: str) -> list[list[str]]:
    """Plain-text cells of the first tabular in `tex` (comment-free LaTeX); [] when there is none."""
    m = _TABULAR.search(tex)
    if m is None:
        return []
    body = _args(m.group(2), 2 if m.group(1) in ("tabularx", "tabular*") else 1)
    body = _MULTI.sub("", _RULES.sub("", body))
    rows = []
    for raw in _ROW.split(body):
        cells = [to_plain(c).strip() for c in _CELL.split(raw)]
        if any(cells):
            rows.append(cells)
    return rows
