"""The vault as the viewer shows it: its Markdown files, the links between them, and the user's
own notes under `notes/`. Generated notes are changed only through commands; this module writes
nothing but files in `notes/`."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath

from papergraph.vault.render import current_path
from papergraph.vault.writer import _swap, check_root

_WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
_HEADING = re.compile(r"^#\s+(.+)$", re.M)
OWN_DIR = "notes"           # the only folder the viewer writes files into
MAX_NOTE = 400_000


def _sha(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def safe_path(vault: Path, rel: str) -> Path | None:
    """The file for a vault-relative Markdown path, or None when the path leaves the vault, names a
    hidden entry, is not `.md`, or passes through a symlink."""
    p = PurePosixPath(rel)
    if p.is_absolute() or p.suffix != ".md" or any(part in ("", ".", "..") or part.startswith(".") for part in p.parts):
        return None
    root = Path(vault).resolve()
    target = root.joinpath(*p.parts)
    try:
        if target.resolve().relative_to(root) != Path(*p.parts):
            return None       # a symlink somewhere on the way
    except ValueError:
        return None
    return target


def _title(text: str, path: str) -> str:
    body = text.split("\n---", 1)[1] if text.startswith("---") and "\n---" in text[3:] else text
    m = _HEADING.search(body)
    return m.group(1).strip() if m else PurePosixPath(path).stem


def list_vault(vault: Path, owners: dict[str, str | None]) -> dict:
    """Every Markdown file with its title, owner unit (for generated notes) and outgoing links."""
    root, files = Path(vault), []
    if root.is_dir():
        for f in sorted(root.rglob("*.md")):
            rel = f.relative_to(root).as_posix()
            if any(part.startswith(".") for part in PurePosixPath(rel).parts) or f.is_symlink():
                continue
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            links = sorted({t.strip().rstrip("\\") + ".md" for t in _WIKILINK.findall(text)} - {rel})   # \\| in a table
            files.append({"path": rel, "title": _title(text, rel), "generated": rel in owners,
                          "owner": owners.get(rel), "own": rel.startswith(OWN_DIR + "/"), "links": links})
    known = {f["path"] for f in files}
    for f in files:   # a link in the older layout, [[sections/intro]], still finds wiki/sections/intro.md
        now = {t if t in known else current_path(t) for t in f["links"]}
        f["links"] = sorted(now & known - {f["path"]})
    return {"files": files, "own_dir": OWN_DIR}


def read_note(vault: Path, rel: str) -> dict | None:
    target = safe_path(vault, rel)
    if target is None or not target.is_file():
        return None
    text = target.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
    return {"path": rel, "content": text, "sha": _sha(text)}


def save_own_note(vault: Path, rel: str, content: str, base_sha: str | None) -> tuple[str, str | None]:
    """Create or replace one of the user's own notes under `notes/`. `base_sha` is the sha of the
    content the editor loaded (None for a new note); a mismatch means the file changed meanwhile
    and nothing is written."""
    if not rel.startswith(OWN_DIR + "/"):
        raise ValueError(f"only notes under {OWN_DIR}/ can be written here")
    if len(content) > MAX_NOTE:
        raise ValueError("note too large")
    target = safe_path(vault, rel)
    if target is None:
        raise ValueError("not a valid note path (use letters, digits, spaces, - and _ and end in .md)")
    vault, seen = check_root(vault), None
    content = content.replace("\r\n", "\n")
    if not content.endswith("\n"):
        content += "\n"
    if target.exists():
        seen = target.read_bytes()
        current = _sha(seen.decode("utf-8", errors="replace"))
        if base_sha is None:
            return "rejected", "a note with this name already exists"
        if current != base_sha:
            return "rejected", "the note changed on disk since you opened it; reload it first"
        if current == _sha(content):
            return "noop", None
    elif base_sha is not None:
        return "rejected", "the note no longer exists"
    if not _swap(vault, target.relative_to(vault).as_posix(), seen, content.encode("utf-8"), re.compile(rf"{OWN_DIR}/.+\.md")):
        return "rejected", "the note changed on disk since you opened it; reload it first"
    return "applied", None
