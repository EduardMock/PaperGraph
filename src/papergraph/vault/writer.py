"""Vault writer: ingest user edits from tracked notes, write rendered files atomically, commit the vault.

Only paths recorded in `vault_files` are ever compared, rewritten or deleted; every other file in
the vault (user notes, sync-conflict copies, Obsidian settings) is left alone. Hashes are sha256 of
the content after `\\r\\n` -> `\\n` normalisation.

An older vault has its notes at the top instead of below `wiki/`. There is no separate migration step: its
tracked notes are ingested where they are, written at their new path, and the old files are deleted last.
Until then both are tracked and nothing is committed, so an interruption at any point is finished by the next run.

A note is replaced or deleted by `_swap` only: it moves the old file aside, compares it with what was read, and
gives it back when the author saved in between.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from papergraph.commands import AddLink, ProposeEdit, SetBullets, SetNote, _is_unit, bullets_base, execute, raw_hash
from papergraph.dependencies import read_sheet
from papergraph.store import EDITABLE_KINDS, current_snapshot, open_edit, unit_raw
from papergraph.textnorm import same_tex, text_hash
from papergraph.vault.render import (ALLOW_LINE, DAMAGED_KEY, FOLDERS, HOT, INDEX, INDEX_KEY, LITERATURE, NOTES_MARKER, REPORT_NOTES,
                                     SHEETS, WIKI, current_path, note_links, note_owners, owner_of, read_regions,
                                     shown_edit, split_notes)

TMP_PREFIX, OLD_PREFIX = ".pg-tmp-", ".pg-old-"   # a new note before it is in place; an old one moved aside
INDEX_DIR = ".vault-meta"            # runtime files of the search tools: derived, never committed
INDEX_STAMP = "papergraph-indexed"   # in INDEX_DIR: the vault revision, the command and the files of the last good index
GIT_EXCLUDE = (".obsidian/workspace*.json", f"{TMP_PREFIX}*", f"{OLD_PREFIX}*", f"/{INDEX_DIR}/")
_EXCLUDE_MARKS = ("# papergraph: begin", "# papergraph: end")
INDEX_TIMEOUT = 600                  # seconds
WRITES_KEY = "vault_writes"          # meta: path -> [sha256, owner] of the notes that a running write puts in place
_OWN_PATH = re.compile(rf"(?:{WIKI})?(?:{'|'.join(FOLDERS)})/[^/]+\.md|{LITERATURE}[^/]+\.md|{WIKI}(?:index|hot)\.md|0_[^/]+\.md")   # with the older layout
_GENERATED = re.compile(r"---\n(?:(?!---\n).*\n)*?generated: true\n")
_ID = re.compile(r"^id: (\S+)$", re.M)
GIT_IDENTITY = ("-c", "user.name=PaperGraph", "-c", "user.email=papergraph@localhost")


class VaultRefused(RuntimeError):
    """The vault holds something PaperGraph must not write through or over. Nothing was changed."""


@dataclass(frozen=True)
class WriteReport:
    written: list[str]
    deleted: list[str]
    unchanged: int
    skipped: list[str]  # tracked files edited since the last write and not yet ingested; left as they are


def _normalise(content: str) -> str:
    return content.replace("\r\n", "\n")


def _sha(content: str) -> str:
    return hashlib.sha256(_normalise(content).encode("utf-8")).hexdigest()


def _bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _text(raw: bytes | None) -> str | None:
    return None if raw is None else _normalise(raw.decode("utf-8", errors="replace"))


def _read(path: Path) -> str | None:
    return _text(_bytes(path))


def _of(disk: str, owner: str | None) -> bool:
    """Whether the properties of a file say that it is the generated note of `owner`. That alone does not make
    a file PaperGraph's: anyone can copy a note."""
    m = _ID.search(disk.partition("\n---\n")[0])
    return bool(_GENERATED.match(disk)) and (m.group(1) if m else None) == owner


def check_root(vault: Path) -> Path:
    """The absolute path of the vault. Refused when it or a folder above it is a symbolic link: the notes would
    go to another place than the config names."""
    vault = Path(os.path.abspath(vault))
    if links := [str(p) for p in (vault, *vault.parents) if p.is_symlink()]:
        raise VaultRefused(f"symbolic links on the way to the vault: {', '.join(links)}; put the real path into vaults_root")
    return vault


def _check_links(vault: Path, paths: set[str]) -> None:
    places = {vault / q for p in paths for q in (Path(p), *Path(p).parents[:-1])}
    if links := sorted(q.relative_to(vault).as_posix() for q in places if q.is_symlink()):
        raise VaultRefused(f"symbolic links in the vault: {', '.join(links)}; put real files and folders there")


def _tracked(conn: sqlite3.Connection, vault: Path, owners: dict[str, str], planned: Iterable[str]) -> set[str]:
    """The tracked paths, after a check for symbolic links on the way to them and to the planned ones. A row
    alone does not make a file PaperGraph's: one outside the folders of the generated notes is a mistake, and so
    is one whose file is neither what was written, nor the generated note of the owner, nor at the owner's path.
    Such a row is forgotten and the file stays as it is."""
    rows = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT path, sha256, owner_id FROM vault_files")}
    ours = {p for p in rows if _OWN_PATH.fullmatch(p)}
    _check_links(vault, ours | set(planned))

    def proven(path: str) -> bool:
        sha, owner = rows[path]
        if owner is not None and owners.get(current_path(path)) == owner or not (vault / path).is_file():
            return True
        disk = _read(vault / path)
        return _sha(disk) == sha or _of(disk, owner)
    foreign = {p for p in rows if p not in ours or not proven(p)}
    if foreign:
        conn.executemany("DELETE FROM vault_files WHERE path=?", [(p,) for p in foreign])
        conn.commit()
    return ours - foreign


def _check_paths(vault: Path, tracked: set[str], planned: dict[str, str | None]) -> None:
    """Refuse an untracked file where a note has to go. `planned` maps a path to the note that will be written
    there, None as long as it is not rendered. Only a file that already is that note is no obstacle; before the
    rendering, a generated note is left to the later check."""

    def foreign(path: str, content: str | None) -> bool:
        try:
            disk = _read(vault / path)
        except OSError:                        # a folder in place of the note, or a file in place of its folder
            return True
        return disk is not None and (not _GENERATED.match(disk) if content is None else _sha(disk) != _sha(content))
    if taken := sorted(p for p, content in planned.items() if p not in tracked and foreign(p, content)):
        raise VaultRefused(f"files that PaperGraph did not write are in the way: {', '.join(taken)}; move them, "
                           "for example to notes/")


# ---------------------------------------------------------------- replacing files without losing a save

def _temp(folder: Path, data: bytes) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=TMP_PREFIX, dir=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return tmp


def _write_atomic(path: Path, content: str) -> None:
    """For files that only PaperGraph writes; a note goes through _swap."""
    tmp = _temp(path.parent, content.encode("utf-8"))
    try:
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _place(src: str | Path, dst: Path) -> bool:
    """Give a file its final name, never over another file. False when there is one."""
    try:
        os.link(src, dst)
    except FileExistsError:
        return False
    except OSError:                            # a file system without hard links
        if os.path.lexists(dst):
            return False
        os.rename(src, dst)
    Path(src).unlink(missing_ok=True)
    return True


def _set_aside(vault: Path, rel: str, old: Path) -> None:
    """Hand a displaced file that holds something unread to the author, as a new note in notes/."""
    stem, n = Path(rel).stem, 1
    (vault / "notes").mkdir(exist_ok=True)
    _check_links(vault, {"notes"})
    while not _place(old, vault / (new := f"notes/{stem}-recovered{'' if n == 1 else f'-{n}'}.md")):
        n += 1
    print(f"papergraph: {rel} was saved while PaperGraph replaced it; that text is in {new}", file=sys.stderr)


def _swap(vault: Path, rel: str, seen: bytes | None, new: bytes | None, allowed: re.Pattern = _OWN_PATH) -> bool:
    """Put `new` (None: nothing) in the place of a file that held `seen` when it was read (None: no file).

    The old file is moved aside first, so exactly what leaves is compared with `seen`, and `new` never goes over a
    file that appeared meanwhile. False when the author saved in between: that file then is where it was. The file
    moved aside is removed only while it still holds `seen`; a program that wrote into it late gets it back in notes/.
    """
    if not allowed.fullmatch(rel):
        raise VaultRefused(f"{rel} is not in a folder that PaperGraph writes")
    check_root(vault)
    _check_links(vault, {rel})
    path, old = vault / rel, vault / Path(rel).with_name(OLD_PREFIX + Path(rel).name)
    if os.path.lexists(old):                   # of an interrupted run; the next sync looks at it first
        return False
    tmp = None if new is None else _temp(path.parent, new)
    try:
        if seen is not None:
            try:
                os.replace(path, old)
            except FileNotFoundError:          # deleted meanwhile
                return new is None
            if _bytes(old) != seen:
                if not _place(old, path):
                    _set_aside(vault, rel, old)
                return False
        done = _place(tmp, path) if tmp is not None else True
        if seen is not None:
            if _bytes(old) == seen:
                old.unlink()
            else:
                _set_aside(vault, rel, old)
        return done and (new is not None or not os.path.lexists(path))
    finally:
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)


def _track(conn: sqlite3.Connection, path: str, sha: str, owner: str | None, snapshot_id: int | None) -> None:
    conn.execute("INSERT INTO vault_files(path, sha256, owner_id, snapshot_id) VALUES(?,?,?,?) "
                 "ON CONFLICT(path) DO UPDATE SET sha256=excluded.sha256, owner_id=excluded.owner_id, "
                 "snapshot_id=excluded.snapshot_id", (path, sha, owner, snapshot_id))


def _recover(conn: sqlite3.Connection, vault: Path) -> None:
    """Finish what an interrupted write left behind. A file moved aside goes back to its place when that is
    empty, and to notes/ when it holds something that was not read. A note that is in place but not recorded gets
    the record that the write announced, so that what the author wrote into it since counts as an edit."""
    rows = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT path, sha256, owner_id FROM vault_files")}
    for folder, dirs, names in os.walk(vault):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in names:
            old = Path(folder, name)
            if not name.startswith(OLD_PREFIX) or old.is_symlink():
                continue
            path = old.with_name(name.removeprefix(OLD_PREFIX))
            rel = path.relative_to(vault).as_posix()
            if _place(old, path):
                continue
            if rel in rows and _sha(_read(old)) == rows[rel][0]:
                old.unlink()
            else:
                _set_aside(vault, rel, old)
    row = conn.execute("SELECT value FROM meta WHERE key=?", (WRITES_KEY,)).fetchone()
    snapshot = current_snapshot(conn)
    for path, (sha, owner) in json.loads(row[0]).items() if row else ():
        disk = _read(vault / path) if (vault / path).is_file() else None
        if disk is not None and (_sha(disk) == sha or (path not in rows or rows[path][1] != owner) and _of(disk, owner)):
            _track(conn, path, sha, owner, snapshot["id"] if snapshot is not None else None)
    conn.execute("DELETE FROM meta WHERE key=?", (WRITES_KEY,))
    conn.commit()


def _prepare_move(conn: sqlite3.Connection, vault: Path, units: set[str]) -> None:
    """Look at the notes of an older layout before anything moves. Refused while one of them is damaged: a move
    is whole or does not start. A note that the author moved below wiki/ by hand keeps its record there, so its
    changes are read as edits."""
    rows = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT path, sha256, owner_id FROM vault_files")}
    damaged, moved = [], []
    for path, (sha, owner) in sorted(rows.items()):
        place = current_path(path)
        if place == path:
            continue
        here, disk = path, _read(vault / path)
        if disk is None and place not in rows and (vault / place).is_file():
            here, disk = place, _read(vault / place)
            if _sha(disk) == sha or owner is not None and _of(disk, owner):
                moved.append((place, path))
        if disk is not None and owner in units and (names := read_regions(disk)[1]):
            damaged.append(f"{here} ({', '.join(names)})")
    if damaged:
        raise VaultRefused(f"the notes cannot move below {WIKI} while markers are damaged: {', '.join(damaged)}; repair the "
                           "markers, or delete the file to get it back without its unread changes. Nothing was moved")
    conn.executemany("UPDATE vault_files SET path=? WHERE path=?", moved)
    conn.commit()


def is_moving(conn: sqlite3.Connection) -> bool:
    """Whether a note of an older layout is still at its old path. Such a vault is not committed."""
    return any(current_path(r[0]) != r[0] for r in conn.execute("SELECT path FROM vault_files"))


# ---------------------------------------------------------------- reading the author's edits

def apply_user_edits(conn: sqlite3.Connection, vault: Path, *, main: str, actor: str) -> int:
    """Execute what the tracked notes changed on disk say: a SetNote when the user body differs from the stored note,
    a ProposeEdit or SetBullets per changed region, an AddLink per new `link::` line. An edit belongs to the owner
    recorded in vault_files. When the present owner of the path is another one (an interrupted write may have left our
    own render for it on disk), a body that is empty or equals its note is not an edit. Clearing a note is accepted
    only with the marker intact and no owner change.

    The disk content is then recorded as seen in vault_files. After this, a file that still differs from the stored note differs because
    the note changed elsewhere (page, CLI, a stale-base merge), so write_vault may replace it; only
    content saved after this call counts as an edit that is not ingested yet. Notes with a damaged
    region are listed in meta for the report; write_vault leaves them alone. The digests of the author's section
    sheets are stored too. Returns the number of edits."""
    vault, units = check_root(vault), _editable(conn)
    owners = note_owners(conn, main)
    planned = dict.fromkeys([INDEX, HOT, *REPORT_NOTES, *owners])
    _tracked(conn, vault, owners, planned)
    _recover(conn, vault)
    _prepare_move(conn, vault, units)
    _check_paths(vault, {r[0] for r in conn.execute("SELECT path FROM vault_files")}, planned)
    rows = conn.execute("SELECT path, sha256, owner_id FROM vault_files WHERE owner_id IS NOT NULL ORDER BY path").fetchall()
    count, damaged, noted = 0, {}, set()
    for path, sha, owner in rows:
        disk = _read(vault / path)
        if disk is None:
            continue
        if owner in units and (names := read_regions(disk)[1]):
            damaged[path] = names
        if _sha(disk) == sha:
            continue
        for cmd in _user_edits(conn, path, disk, owner, _notes(conn), main):
            if isinstance(cmd, SetNote):
                if owner in noted:             # edited at the old and at the new path: SetNote keeps both texts
                    cmd = SetNote(owner, cmd.body, "")
                noted.add(owner)
            execute(conn, cmd, actor, "vault")
            count += 1
        conn.execute("UPDATE vault_files SET sha256 = ? WHERE path = ?", (_sha(disk), path))
        conn.commit()
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (DAMAGED_KEY, json.dumps(damaged)))
    conn.commit()
    _read_sheets(conn, vault)
    return count


def _read_sheets(conn: sqlite3.Connection, vault: Path) -> None:
    """Store what the author's section sheets hold now, with the day each one was seen to change."""
    old = {r[0]: json.loads(r[1]) for r in conn.execute("SELECT name, value FROM evidence_values WHERE kind='sheet'")}
    new = {f.stem: read_sheet(_read(f)) for f in sorted((vault / SHEETS).glob("*.md")) if f.is_file()}
    today = datetime.now(timezone.utc).date().isoformat()
    for name, sheet in new.items():
        seen = old.get(name)
        sheet["changed"] = seen["changed"] if seen and seen["digest"] == sheet["digest"] else today
    if new != old:
        conn.execute("DELETE FROM evidence_values WHERE kind='sheet'")
        conn.executemany("INSERT INTO evidence_values(kind, name, value) VALUES('sheet', ?, ?)",
                         [(name, json.dumps(sheet, sort_keys=True)) for name, sheet in new.items()])
        conn.commit()


def _editable(conn: sqlite3.Connection) -> set[str]:
    """Units whose note has editable regions."""
    return {r[0] for r in conn.execute(f"SELECT id FROM units WHERE kind IN ({','.join('?' * len(EDITABLE_KINDS))})",
                                       EDITABLE_KINDS)}


def _notes(conn: sqlite3.Connection) -> dict[str, str]:
    return {r[0]: r[1] for r in conn.execute("SELECT owner_id, body FROM notes")}


def _user_edits(conn: sqlite3.Connection, path: str, disk: str, owner: str | None, notes: dict[str, str],
                main: str) -> list:
    """Every command that `disk` (a tracked file changed since its last write) carries for `owner`."""
    note = _user_edit(conn, path, disk, owner, notes, main)
    out: list = [note] if note is not None else []
    if owner is None or owner_of(path, conn, main) != owner or not _is_unit(conn, owner):   # a reviewed paper takes notes only
        return out
    body = split_notes(disk)[1] if NOTES_MARKER in disk else disk
    owners = {r[0]: r[1] for r in conn.execute("SELECT path, owner_id FROM vault_files WHERE owner_id IN (SELECT id FROM units)")}
    for dst, reason in note_links(body, owners)[0]:
        label = " ".join(reason.split())[:200]   # as AddLink stores it
        link = AddLink(owner, dst, label)
        if dst != owner and link not in out and not conn.execute(
                "SELECT 1 FROM user_links WHERE src=? AND dst=? AND label=?", (owner, dst, label)).fetchone():
            out.append(link)
    raw = unit_raw(conn, owner)
    regions = read_regions(disk)[0]
    # The bases in a note from before the exact digest ignored line breaks and comments, so they do not prove that the
    # store still has the text the note showed. An edited text becomes a conflict.
    old = "\nrendering:" not in disk.partition("\n---\n")[0]
    if raw is not None:
        edit = _text_edit(conn, owner, raw, regions.get("text"), shown_edit(disk), bool(ALLOW_LINE.search(body)), old)
        out += [edit] if edit is not None else []
    if "bullets" in regions:
        base, bullets = regions["bullets"][0], regions["bullets"][1].strip()
        row = conn.execute("SELECT body FROM bullets WHERE unit_id=?", (owner,)).fetchone()
        stored = row[0] if row else ""
        if old and base != bullets_base(None):
            base = _exact_base(conn, owner, stored, base)
        same = base == bullets_base(bullets)   # written before the bullets changed elsewhere
        if bullets != stored and (base == bullets_base(stored) or not same):
            out.append(SetBullets(owner, bullets, base))
    return out


def _exact_base(conn: sqlite3.Connection, uid: str, stored: str, base: str) -> str:
    """The exact base for one that ignored line breaks and comments. It is known only when the stored bullets fit it
    and were the only ones ever set. Else a value that no text has, so that both texts are kept."""
    count = conn.execute("SELECT count(*) FROM events WHERE command='SetBullets' AND result='applied' "
                         "AND json_extract(payload, '$.unit_id')=?", (uid,)).fetchone()[0]
    return bullets_base(stored) if count == 1 and text_hash(stored) == base else f"old {base}"


def _text_edit(conn: sqlite3.Connection, uid: str, raw: str, region: tuple[str, str] | None, shown_id: str | None,
               allow: bool, old: bool) -> ProposeEdit | None:
    """The edit a text region carries. The region is compared with what the note showed when it was
    written: the edit named in its status line, else the source at its base."""
    pending = open_edit(conn, uid)
    if region is not None:
        base, text = region
        shown = conn.execute("SELECT new_tex FROM edits WHERE id=? AND unit_id=?", (shown_id, uid)).fetchone()
        if shown is not None:
            touched = not same_tex(text, shown[0])
        elif base == raw_hash(raw):
            touched = not same_tex(text, raw)
        else:
            touched = old or raw_hash(text) != base
        if same_tex(text, raw):   # the source text put back withdraws the edit the note showed, no other
            touched = touched and pending is not None and pending["id"] == shown_id
        if touched and not (pending is not None and same_tex(text, pending["new_tex"])):
            return ProposeEdit(uid, text, base, "vault", allow)
    # The text stands; the `allow::` line may have come or gone since the edit was proposed.
    if pending is not None and pending["status"] == "pending" and bool(pending["allow_anchors"]) != allow \
            and (allow or pending["origin"] == "vault"):
        return ProposeEdit(uid, pending["new_tex"], pending["base_hash"], pending["origin"], allow)
    return None


def _user_edit(conn: sqlite3.Connection, path: str, disk: str, owner: str | None, notes: dict[str, str],
               main: str) -> SetNote | None:
    """The note edit that `disk` (a tracked file changed since its last write) carries for `owner`, if any."""
    if owner is None:
        return None
    generated, body = split_notes(disk)
    has_marker = NOTES_MARKER in generated
    if not has_marker:
        body = disk.strip()
    current = owner_of(path, conn, main)
    if current != owner and (not body or body == (notes.get(current) or "").strip()):
        return None
    stored = notes.get(owner)
    if body == (stored or "").strip():
        return None
    if not body and not (has_marker and current == owner):
        return None
    return SetNote(owner, body, text_hash(stored) if stored is not None else None)


def write_vault(conn: sqlite3.Connection, vault: Path, files: dict[str, str], *, main: str) -> WriteReport:
    """Write rendered files whose content differs from disk, track them in vault_files, delete
    tracked files no longer rendered. `main` is the paper's main file (for note owners).

    A tracked file whose disk content changed since its last write and still carries an edit
    that is not stored (saved after ingest ran, up to the moment of its replacement) is neither replaced nor
    deleted; the next sync ingests it. A unit note with a damaged region is left alone too: its text could not be read, so
    replacing it could lose words. Other edits to the generated part are overwritten, as on every regeneration.
    """
    vault, owners = check_root(vault), note_owners(conn, main)
    _check_paths(vault, _tracked(conn, vault, owners, files), files)
    snapshot = current_snapshot(conn)
    snapshot_id = snapshot["id"] if snapshot is not None else None
    tracked = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT path, sha256, owner_id FROM vault_files")}
    notes, units = _notes(conn), _editable(conn)

    def unsaved_edit(path: str, disk: str | None) -> bool:
        if disk is None or path not in tracked:
            return False
        sha, owner = tracked[path]
        if owner in units and read_regions(disk)[1]:
            return True
        if owner is None:                      # an index or a report: only a text of the author's own in its place counts
            return _sha(disk) != sha and not _of(disk, None)
        return _sha(disk) != sha and bool(_user_edits(conn, path, disk, owner, notes, main))

    written, skipped, unchanged = [], [], 0
    for path in sorted(files):
        content = _normalise(files[path])
        sha, raw = _sha(content), _bytes(vault / path)
        disk = _text(raw)
        if disk is not None and _sha(disk) == sha:
            unchanged += 1
        elif unsaved_edit(path, disk):
            skipped.append(path)
            continue
        else:
            if not written:   # say what is coming, so that _recover knows a note that an interruption left unrecorded
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (WRITES_KEY, json.dumps(
                    {p: (_sha(files[p]), owners.get(p)) for p in files})))
                conn.commit()
            if not _swap(vault, path, raw, content.encode("utf-8")):
                skipped.append(path)
                continue
            written.append(path)
        # Commit per file so a crash leaves at most one file out of step with vault_files.
        _track(conn, path, sha, owners.get(path), snapshot_id)
        conn.commit()
    deleted = []
    for path in sorted(p for p in tracked if p not in files):
        raw = _bytes(vault / path)
        if raw is not None and (unsaved_edit(path, _text(raw)) or not _swap(vault, path, raw, None)):
            skipped.append(path)
            continue
        conn.execute("DELETE FROM vault_files WHERE path=?", (path,))
        conn.commit()
        deleted.append(path)
    conn.execute("DELETE FROM meta WHERE key=?", (WRITES_KEY,))
    conn.commit()
    for folder in FOLDERS if deleted else ():  # folders of the older layout; one with a file of the author stays
        try:
            (vault / folder).rmdir()
        except OSError:
            pass
    return WriteReport(written, deleted, unchanged, skipped)


def _run(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(args, check=check, capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})


def _git(git_dir: Path, vault: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return _run(["git", "-C", str(vault), *GIT_IDENTITY, f"--git-dir={git_dir}", f"--work-tree={vault}", *args], check)


# Colours of Obsidian's graph view, written once so a freshly opened vault reads like the app:
# the user's flags first (the first matching group wins), then the kinds of note.
_GRAPH_GROUPS = (("tag:#flag/key", 0xB98300), ("tag:#flag/weak", 0xD2452E), ("tag:#flag/unclear", 0xC2681B),
                 ("tag:#flag/cite", 0x7A52C7), ("tag:#flag/cut", 0x7D7B76), ("tag:#flag/move", 0x2F6FD0),
                 ("tag:#flag/done", 0x2A8F66), ("path:notes", 0xE4572E), ("path:figures", 0x1C8566),
                 ("path:sections", 0x8C877B), ("path:reports", 0x4A4A4A))


def ensure_obsidian_config(vault: Path) -> bool:
    """Create `.obsidian/graph.json` when the vault has no `.obsidian` folder yet. After that the
    folder belongs to Obsidian and the user: it is never read or written again. True when created."""
    conf = Path(vault) / ".obsidian"
    if os.path.lexists(conf):
        return False
    conf.mkdir(parents=True)
    graph = {"colorGroups": [{"query": q, "color": {"a": 1, "rgb": rgb}} for q, rgb in _GRAPH_GROUPS],
             "showTags": False, "showAttachments": False, "hideUnresolved": True, "showOrphans": True}
    (conf / "graph.json").write_text(json.dumps(graph, indent=2) + "\n", encoding="utf-8")
    return True


def _exclude(git_dir: Path) -> None:
    """Keep the exclusions of PaperGraph in a section of their own at the end of info/exclude. Other lines stay."""
    path, (begin, end) = git_dir / "info" / "exclude", _EXCLUDE_MARKS
    old = _read(path) or ""
    rest = re.sub(rf"^{begin}\n(?:.*\n)*?{end}\n?", "", old, flags=re.M)
    lines = [x for x in rest.splitlines() if x not in GIT_EXCLUDE]   # an earlier version wrote them without a section
    new = "\n".join([*lines, begin, *GIT_EXCLUDE, end]) + "\n"
    if new != old:
        _write_atomic(path, new)


def commit_vault(vault: Path, git_dir: Path, message: str) -> str | None:
    """Commit the vault into a git dir kept outside it; returns the new sha, or None when nothing changed. The
    runtime files of the search tools are left out by name, also when they were staged or committed before."""
    vault, git_dir = check_root(vault), Path(git_dir).resolve()
    if not (git_dir / "HEAD").exists():
        git_dir.parent.mkdir(parents=True, exist_ok=True)
        _run(["git", "init", "--bare", str(git_dir)])
        _run(["git", f"--git-dir={git_dir}", "config", "core.bare", "false"])
    _exclude(git_dir)
    _git(git_dir, vault, "add", "-A")
    # The exclusion does not hold for what was staged or committed before. The files stay on disk.
    _git(git_dir, vault, "rm", "-r", "-q", "-f", "--cached", "--ignore-unmatch", "--", INDEX_DIR)
    if staged := _git(git_dir, vault, "ls-files", "--", INDEX_DIR).stdout.split():
        raise VaultRefused(f"runtime files are staged in {git_dir}: {', '.join(staged[:3])}; nothing was committed")
    diff = _git(git_dir, vault, "diff", "--cached", "--quiet", check=False)
    if diff.returncode == 0:
        return None
    if diff.returncode != 1:
        raise subprocess.CalledProcessError(diff.returncode, diff.args, diff.stdout, diff.stderr)
    if _is_move(git_dir, vault):
        message = f"papergraph: move the notes below {WIKI}\n\n{message}"
    _git(git_dir, vault, "commit", "-q", "-m", message)
    return _head(git_dir, vault)


def _head(git_dir: Path, vault: Path) -> str:
    return _git(git_dir, vault, "rev-parse", "-q", "--verify", "HEAD", check=False).stdout.strip()   # "" before the first commit


def _is_move(git_dir: Path, vault: Path) -> bool:
    """Whether the staged tree is the first one with the notes below wiki/, after one with the older layout."""
    old = _git(git_dir, vault, "ls-tree", "--name-only", "HEAD", check=False).stdout.split("\n")
    return WIKI.rstrip("/") not in old and bool(set(FOLDERS) & set(old)) and (vault / INDEX).is_file()


def _note_index(conn: sqlite3.Connection, head: str, reason: str | None, first: dict | None = None) -> None:
    """Record why the index is not the one of revision `head`, or that it is. `first` is the failure since which
    it is out of date; the notes show that one, so that a repeated failure does not change them."""
    if reason is None:
        conn.execute("DELETE FROM meta WHERE key=?", (INDEX_KEY,))
    else:
        now = {"revision": head, "reason": reason, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                     (INDEX_KEY, json.dumps({**now, "first": first or now})))
    conn.commit()


def index_problem(conn: sqlite3.Connection) -> dict | None:
    """The last failed refresh of the search index: {revision, reason, at, first}. None after a success."""
    row = conn.execute("SELECT value FROM meta WHERE key=?", (INDEX_KEY,)).fetchone()
    return json.loads(row[0]) if row else None


def _index_files(vault: Path) -> list[str]:
    """What the index consists of: the files that index_cmd left in INDEX_DIR."""
    root = vault / INDEX_DIR
    return sorted(f.relative_to(root).as_posix() for f in root.rglob("*")
                  if f.is_file() and f.name != INDEX_STAMP and f.suffix != ".lock" and not f.name.startswith(TMP_PREFIX))


def refresh_index(conn: sqlite3.Connection, vault: Path, git_dir: Path, index_cmd: tuple[str, ...] | None,
                  report: WriteReport) -> str | None:
    """Run `index_cmd` when the committed vault is another one than it last ran on. Returns what went wrong,
    or None. The revision is recorded only after a success, beside the index, so a failed run is repeated by
    the next call, and so is one whose index was deleted. A failure is recorded in the database (index_problem)."""
    if index_cmd is None:
        _note_index(conn, "", None)
        return None
    vault, git_dir, before = check_root(vault), Path(git_dir).resolve(), index_problem(conn)
    first = before["first"] if before else None
    head = _head(git_dir, vault)
    row = conn.execute("SELECT value FROM meta WHERE key=?", (DAMAGED_KEY,)).fetchone()
    late = set(report.skipped) - set(json.loads(row[0]) if row else {})   # a damaged note stays as it is, and is indexed so

    def changed() -> bool:
        return _head(git_dir, vault) != head or bool(_git(git_dir, vault, "status", "--porcelain").stdout.strip())

    def run() -> str | None:
        stamp, key = vault / INDEX_DIR / INDEX_STAMP, [head, list(index_cmd)]
        if links := [p.relative_to(vault).as_posix() for p in (stamp.parent, stamp) if p.is_symlink()]:
            return f"{links[0]} is a symbolic link"
        try:
            *known, files = json.loads(_read(stamp) or "")
        except (ValueError, TypeError):        # no stamp, or one of an earlier version
            known, files = None, []
        if known == key and files and all((stamp.parent / f).is_file() for f in files):
            return None
        if late or changed():
            return "notes were edited meanwhile. The next sync builds it"
        stamp.unlink(missing_ok=True)          # from here on the index is not the one of any revision
        _note_index(conn, head, "the refresh was interrupted", first)
        if (problem := _run_index(vault, index_cmd)) is not None:
            return problem
        if changed():
            return "notes were edited while it was built. The next sync builds it again"
        if not (files := _index_files(vault)):
            return f"index_cmd left no file in {INDEX_DIR}"
        _write_atomic(stamp, json.dumps([*key, files]))
        return None
    try:
        problem = run()
    except (OSError, subprocess.CalledProcessError) as e:
        problem = f"{type(e).__name__}: {e}"
    _note_index(conn, head, problem, first)
    return f"the search index was not built: {problem}" if problem else None


def _run_index(vault: Path, index_cmd: tuple[str, ...]) -> str | None:
    with tempfile.TemporaryFile() as out:
        try:
            proc = subprocess.Popen([a.replace("{vault}", str(vault)) for a in index_cmd], cwd=vault,
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as e:
            return f"index_cmd did not start: {e}"
        try:
            code = proc.wait(INDEX_TIMEOUT)
        except BaseException as e:
            os.killpg(proc.pid, signal.SIGKILL)   # a shell and what it started
            proc.wait()
            if not isinstance(e, subprocess.TimeoutExpired):
                raise
            return f"index_cmd ran longer than {INDEX_TIMEOUT} s"
        if code != 0:
            out.seek(0)
            tail = " ".join(out.read().decode("utf-8", errors="replace")[-300:].split())
            return f"index_cmd exited with {code}: {tail}"
    return None
