"""`papergraph build`: write the pending edits of the vault into the paper, as one commit on a local branch.

A build works on file contents in memory and passes every gate there. Only then does it touch the work
clone, commit, push to the hub (a repository on this machine) and sync. A failure before the push leaves
the work clone, the hub and the edits as they were; an interruption after the commit is finished by the
next build. Source text is only ever spliced by offset into the file as it is on disk.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import signal
import sqlite3
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from papergraph.commands import DecideEdit, RecordRendering, SetNote, SyncSnapshot, execute, raw_hash
from papergraph.config import Config, PaperConfig
from papergraph.db import connect, exact_digest
from papergraph.dependencies import Evidence, rendering_state
from papergraph.gitmirror import BUILD_TRAILER, CommitInfo, Mirror, WorkClone, build_edits, is_local_url
from papergraph.guards import balance_errors, check_anchors, check_encoding, check_structure, project_macros
from papergraph.lint import bind_units, fingerprint, lint_docs
from papergraph.store import ReassignmentNeeded, bullet_versions, current_snapshot, unit_raw
from papergraph.sync import actor, paper_lock, parse_commit, sync_locked, word_targets, write_projection
from papergraph.texlex import lex
from papergraph.texparse import ParsedDoc
from papergraph.textnorm import count_words, same_tex, text_hash
from papergraph.vault.render import ALLOW_LINE, LAST_BUILD_KEY
from papergraph.vault.writer import apply_user_edits

NOTHING = "nothing to build"
_REVERTS = re.compile(r"^This reverts commit ([0-9a-f]{40})\.", re.M)
_UNDEFINED = re.compile(r"(?:Citation|Reference) [`'].{1,300}?' .{0,80}?undefined")
_PAGES = re.compile(r"Output written on .{1,300}?\((\d+) pages?")


class Refused(Exception):
    """The build cannot start, or a tree gate failed. The message says why and what to do."""


@dataclass(frozen=True)
class BuildReport:
    code: int             # exit code
    sha: str | None       # the commit, if there is one
    lines: list[str]      # gate report, one line per entry


@dataclass
class _Edit:
    id: str
    unit: sqlite3.Row
    old: str              # raw text in the file
    new: str              # new text with the line ends of the file
    allow: bool
    origin: str
    actor: str
    record: dict | None   # commands.ReviewRecord


@dataclass
class _Run:
    cfg: Config
    paper: PaperConfig
    conn: sqlite3.Connection
    clone: WorkClone
    mirror: Mirror
    dry: bool = False
    lines: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)

    def decide(self, edit_id: str, status: str, reason: str | None, sha: str | None = None) -> None:
        if not self.dry:
            execute(self.conn, DecideEdit(edit_id, status, reason, sha), actor(), "build")


def build_paper(cfg: Config, key: str, *, dry_run: bool = False, only: tuple[str, ...] = (),
                message: str = "", undo: bool = False) -> BuildReport:
    paper = cfg.papers[key]
    with paper_lock(cfg, key, wait=20.0):
        conn = connect(cfg.db_path(key))
        try:
            apply_user_edits(conn, cfg.vault_path(key), main=paper.main, actor=actor())
            run = _Run(cfg, paper, conn, WorkClone(paper.work_clone or Path()), Mirror(cfg.mirror_path(key)), dry_run)
            try:
                _check_clone(run)
                report = _undo(run) if undo else _build(run, only, message)
            except (Refused, ReassignmentNeeded) as e:
                report = BuildReport(1, None, [*run.lines, str(e)])
            if not dry_run and report.lines != [NOTHING]:
                conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                             (LAST_BUILD_KEY, json.dumps({"lines": report.lines, "refused": run.refused})))
                conn.commit()
            write_projection(conn, cfg, paper, "build")
        finally:
            conn.close()
    return report


# ---------------------------------------------------------------- preconditions

def _check_clone(run: _Run) -> None:
    """The work clone can be used at all: it exists, its origin is on this machine and is the repository
    the mirror fetches, it is on the branch and it is clean."""
    paper, clone = run.paper, run.clone
    if paper.work_clone is None:
        raise Refused(f"no work_clone is set for {paper.key}; add it to the config")
    if not clone.is_toplevel():
        raise Refused(f"{clone.path} is not a git clone; make one with `git clone <hub> {clone.path}`")
    urls = clone.origin_urls()
    if not urls:
        raise Refused("the work clone has no origin; it must be a clone of a local bare repository")
    if not all(is_local_url(u) for u in urls):
        raise Refused("the origin of the work clone is not a local path; build only pushes to a repository on "
                      "this machine. Clone the paper into a local bare repository and use that as origin")
    hubs = {(clone.path / u).resolve() for u in urls}
    source = WorkClone(paper.source_clone)
    if hubs != {(source.path / u).resolve() for u in source.origin_urls()[:1] if is_local_url(u)}:
        raise Refused("the origin of the work clone is not the repository PaperGraph reads (the origin of "
                      "source_clone); point both at the same local bare repository")
    branch = clone.branch()
    if branch != paper.branch:
        raise Refused(f"the work clone is on {branch}, not on {paper.branch}; run `git checkout {paper.branch}`")
    if clone.status():
        raise Refused("the work clone has uncommitted or untracked files; commit, remove or ignore them")


def _check_in_step(run: _Run) -> str:
    """HEAD, the hub and the store are at the same commit; returns it."""
    head, hub, snap = run.clone.head(), run.clone.hub_head(run.paper.branch), current_snapshot(run.conn)
    if hub is None:
        raise Refused(f"the hub has no branch {run.paper.branch}")
    if head != hub:
        raise Refused(f"the work clone is at {head[:7]} but the hub at {hub[:7]}; run `git pull --ff-only` "
                      "in the work clone (or push your own commits to the hub)")
    if snap is None or snap["sha"] != head:
        raise Refused(f"the store is at {snap['sha'][:7] if snap else 'no commit'} but the work clone at {head[:7]}; "
                      f"run `papergraph sync --paper {run.paper.key}`")
    return head


# ---------------------------------------------------------------- build

def _build(run: _Run, only: tuple[str, ...], message: str) -> BuildReport:
    done = _resume(run)
    if done is not None:
        return done
    base = _check_in_step(run)
    rows = run.conn.execute("SELECT e.*, v.actor FROM edits e JOIN units u ON u.id = e.unit_id "
                            "JOIN events v ON v.seq = e.created_seq WHERE e.status='pending' ORDER BY u.ord").fetchall()
    unknown = set(only) - {r["unit_id"] for r in rows}
    if unknown:
        raise Refused(f"no pending edit for {', '.join(sorted(unknown))}")
    rows = [r for r in rows if not only or r["unit_id"] in only]
    if not rows:
        return BuildReport(0, None, [NOTHING])

    files: dict[str, str | None] = {}   # file -> content in the work clone, None when it is not UTF-8
    loaded = [e for r in rows if (e := _load(run, r, files)) is not None]
    macros = project_macros(run.mirror.read(base, f) for f in run.mirror.ls(base) if f.endswith((".tex", ".sty", ".cls")))
    edits = [e for e in loaded if _edit_gates(run, e, files[e.unit["file"]], macros)]
    if not edits:
        run.lines.append("no edit is left to build")
        return BuildReport(1 if run.refused else 0, None, run.lines)

    new_files, spans = _splice(files, edits)
    if run.dry:
        for f, text in new_files.items():
            run.lines += difflib.unified_diff(files[f].split("\n"), text.split("\n"), f"a/{f}", f"b/{f}", lineterm="")
        return BuildReport(0, None, run.lines)

    docs, after = _parse_gate(run, base, edits, spans, new_files)
    _lint_and_identity_gate(run, base, edits, spans, docs, after)
    latex = _latex_gate(run, base, new_files)
    try:
        _write_tree(run, edits, spans, new_files)
        sha = run.clone.commit(_message(run, edits, message))
        if run.clone.parents(sha) != [base]:
            raise Refused("the commit does not sit on the base commit; is a merge in progress?")
    except BaseException as e:
        run.clone.reset(base)
        if isinstance(e, RuntimeError):   # git failed
            raise Refused(str(e)) from None
        raise
    if latex is not None:
        _store_baseline(run.conn, sha, latex)
    _finish(run, base, sha, [e.id for e in edits])
    run.lines.append(f"committed {sha[:7]} with {len(edits)} units")
    return BuildReport(0, sha, run.lines)


def _load(run: _Run, r: sqlite3.Row, files: dict[str, str | None]) -> _Edit | None:
    """The edit with its text from the work clone, or None after it was marked as conflict or rejected."""
    unit = run.conn.execute("SELECT * FROM units WHERE id=?", (r["unit_id"],)).fetchone()
    raw, file = unit_raw(run.conn, unit["id"]), unit["file"]

    def drop(status: str, reason: str) -> None:
        run.decide(r["id"], status, reason)
        run.lines.append(f"{r['id']} {unit['id']} {status}: {reason}")
        if status != "withdrawn":
            run.refused.append(r["id"])
    if unit["retired_snapshot"] is not None or raw is None:
        return drop("conflict", "the unit left the paper")
    if same_tex(raw, r["new_tex"]):
        return drop("withdrawn", "the paper already has this text")
    if raw_hash(raw) != r["base_hash"]:
        return drop("conflict", "the source changed since this edit")
    if file not in files:
        data = (run.clone.path / file).read_bytes()
        if data != run.clone.blob(file):
            raise Refused(f"{file} differs from its commit (git converts its line ends or filters it, or it is a "
                          "link); turn that off in the work clone")
        try:
            files[file] = data.decode("utf-8")
        except UnicodeDecodeError:
            files[file] = None
    text = files[file]
    if text is None:
        return drop("rejected", f"encoding: {file} is not valid UTF-8")
    if text[unit["start_off"]:unit["end_off"]] != raw:
        return drop("conflict", "the work clone has another text at this place")
    new = r["new_tex"]
    if text.count("\r\n") * 2 > text.count("\n"):
        new = new.replace("\n", "\r\n")
    return _Edit(r["id"], unit, raw, new, bool(r["allow_anchors"]), r["origin"], r["actor"],
                 json.loads(r["record"]) if r["record"] else None)


def _permission(run: _Run, e: _Edit) -> list[str]:
    """Why this edit may not replace the prose. The author's own edit in the vault always may. So may one of a unit
    that has never had bullets: nothing there says what its text has to be made from."""
    state = rendering_state(run.conn, e.unit["id"], edit_id=e.id)
    bullets = run.conn.execute("SELECT 1 FROM bullets WHERE unit_id=? AND body != ''", (e.unit["id"],)).fetchone()
    if e.origin == "vault" or not bullets and state["accepted"] == "no" and state["bullet_version"] is None:
        return []
    refused = list(state["refused"])
    if e.record is not None and state["accepted"] == "yes" and \
            bullet_versions(run.conn, e.unit["id"])[-1]["digest"] != e.record["bullets"]:
        refused.append("written from other bullets than the accepted ones")
    if e.record is None:
        run.lines.append(f"{e.id} {e.unit['id']} has no review record: once built, the text is protected like one of the author")
    return refused


def _edit_gates(run: _Run, e: _Edit, text: str, macros: frozenset[str]) -> bool:
    """Run the edit gates; a failure rejects this edit and leaves the others alone."""
    failed = [f"permission: {x}" for x in _permission(run, e)] + [f"encoding: {x}" for x in check_encoding(e.old, e.new)]
    if not failed:
        structure = check_structure(e.old, e.new, e.unit["kind"])
        if not structure and balance_errors(e.old):   # a group or list that spans units: judge the whole file
            whole = text[:e.unit["start_off"]] + e.new + text[e.unit["end_off"]:]
            if balance_errors(whole) > balance_errors(text):
                structure = ["the old text opens or closes a group or environment of its neighbours"]
        changes, repeats = check_anchors(e.old, e.new, macros)
        failed += [f"structure: {x}" for x in structure] + ([] if e.allow else [f"anchors: {x}" for x in changes])
        if e.allow:
            run.lines += [f"{e.id} {e.unit['id']} anchors allowed: {x}" for x in changes]
        run.lines += [f"{e.id} {e.unit['id']} anchors: {x}" for x in repeats]
    if failed:
        reason = "; ".join(failed)
        run.decide(e.id, "rejected", reason)
        run.lines.append(f"{e.id} {e.unit['id']} refused: {reason}")
        run.refused.append(e.id)
        return False
    run.lines.append(f"{e.id} {e.unit['id']} edit gates: ok")
    return True


def _splice(files: dict[str, str | None], edits: list[_Edit]) -> tuple[dict[str, str], dict[str, tuple[int, int]]]:
    """(new content per edited file, new span per edit id). Offsets are applied from the end of the file."""
    out: dict[str, str] = {}
    spans: dict[str, tuple[int, int]] = {}
    for file in sorted({e.unit["file"] for e in edits}):
        mine = sorted((e for e in edits if e.unit["file"] == file), key=lambda e: e.unit["start_off"])
        if any(a.unit["end_off"] > b.unit["start_off"] for a, b in zip(mine, mine[1:])):
            raise Refused(f"two edits overlap in {file}")
        text, shift = files[file], 0
        for e in mine:
            start = e.unit["start_off"] + shift
            spans[e.id] = (start, start + len(e.new))
            shift += len(e.new) - len(e.old)
        for e in reversed(mine):
            text = text[:e.unit["start_off"]] + e.new + text[e.unit["end_off"]:]
        out[file] = text
    return out, spans


# ---------------------------------------------------------------- tree gates

def _parse_gate(run: _Run, base: str, edits: list[_Edit], spans: dict[str, tuple[int, int]],
                new_files: dict[str, str]) -> tuple[list[ParsedDoc], tuple]:
    before = parse_commit(run.mirror, run.paper, base)[0]
    after = parse_commit(run.mirror, run.paper, base, overlay=new_files)
    docs = after[0]
    if [d.file for d in before] != [d.file for d in docs]:
        raise Refused("re-parse: other files are included than before")
    for a, b in zip(before, docs):
        mine = [e for e in edits if e.unit["file"] == a.file]
        old_spans = {(e.unit["start_off"], e.unit["end_off"]): e for e in mine}
        new_spans = [spans[e.id] for e in mine]
        outside = lambda d, held: {k for k, off in d.labels.items() if not any(lo <= off < hi for lo, hi in held)}
        raw = lambda d, sp: d.lex.source[sp.start:sp.end]
        for what, x, y in (
                ("sections", *([(s.title, s.label, s.level, s.starred, s.parent) for s in d.sections] for d in (a, b))),
                ("floats", *([(f.kind, f.label, f.section, f.caption, raw(d, f.span)) for f in d.floats] for d in (a, b))),
                ("labels", outside(a, old_spans), outside(b, new_spans)),
                ("included files", *([(i.target, i.found) for i in d.includes] for d in (a, b))),
                ("blocks", *([(k.kind, k.section, k.float_index) for k in d.blocks] for d in (a, b)))):
            if x != y:
                raise Refused(f"re-parse: the {what} of {a.file} changed")
        for x, y in zip(a.blocks, b.blocks):
            e = old_spans.get((x.span.start, x.span.end))
            if e is not None and e.unit["kind"] == x.kind:
                if (y.span.start, y.span.end) != spans[e.id]:
                    raise Refused(f"re-parse: the new text of {e.unit['id']} ({e.id}) is not read back as one unit")
                old_spans.pop((x.span.start, x.span.end))
            elif raw(a, x.span) != raw(b, y.span):
                raise Refused(f"re-parse: the text of another unit at {a.file}:{x.line_start} changed")
        if old_spans:
            raise Refused(f"re-parse: {a.file} has no unit where the store has one")
    run.lines.append("re-parse: ok, the same sections, floats, labels and blocks")
    return docs, after


def _lint_and_identity_gate(run: _Run, base: str, edits: list[_Edit], spans: dict[str, tuple[int, int]],
                            docs: list[ParsedDoc], after: tuple) -> None:
    """Store the new tree in a copy of the database first: every unit must keep its id there, and lint
    findings can only be compared through the fingerprints that the ids give."""
    live = "SELECT id FROM units WHERE retired_snapshot IS NULL AND kind != 'equation' ORDER BY ord"

    def equations(conn: sqlite3.Connection, held: list[tuple[str, int, int]]) -> list[str]:
        """Equation units outside the edited texts; one inside can change with `allow_anchors`."""
        return [r["id"] for r in conn.execute("SELECT * FROM units WHERE retired_snapshot IS NULL AND kind='equation' ORDER BY ord")
                if not any(r["file"] == f and lo <= r["start_off"] < hi for f, lo, hi in held)]
    old_held = [(e.unit["file"], e.unit["start_off"], e.unit["end_off"]) for e in edits]
    new_held = [(e.unit["file"], *spans[e.id]) for e in edits]
    trial = sqlite3.connect(":memory:")
    try:
        run.conn.backup(trial)
        trial.row_factory = sqlite3.Row
        _write_hints(trial, [e.id for e in edits])
        execute(trial, SyncSnapshot(CommitInfo("trial", base, "", "", "", ""), tuple(docs), after[1] or frozenset()),
                actor(), "build")
        if [tuple(r) for r in trial.execute(live)] != [tuple(r) for r in run.conn.execute(live)] \
                or equations(trial, new_held) != equations(run.conn, old_held):
            raise Refused("identity: a unit would lose its id; is the new text the same as that of another unit?")
        for e in edits:
            if tuple(trial.execute("SELECT start_off, end_off FROM units WHERE id=?", (e.unit["id"],)).fetchone()) != spans[e.id]:
                raise Refused(f"identity: {e.unit['id']} would not follow its new text")
        findings = bind_units(trial, lint_docs(docs, after[1], word_targets(run.conn, run.paper)))
    finally:
        trial.close()
    known = {r[0] for r in run.conn.execute("SELECT fp FROM findings WHERE status != 'resolved'")}
    new = [f for f in findings if fingerprint(f) not in known]
    if new:
        raise Refused("lint: new findings: " + "; ".join(
            f"{f.rule} at {f.file}:{f.line}" + (f" ({f.unit_id})" if f.unit_id else "") + f", {f.message}" for f in new))
    run.lines += ["identity: ok, every unit keeps its id", "lint: ok, no new finding"]


@dataclass(frozen=True)
class _Latex:
    ok: bool
    undefined: int
    pages: int | None
    note: str


def _latex_gate(run: _Run, base: str, new_files: dict[str, str]) -> _Latex | None:
    if run.paper.build_cmd is None:
        run.lines.append("latex: skipped, no build_cmd is set")
        return None
    new = _run_latex(run, base, new_files)
    if not new.ok:
        raise Refused(f"latex: {new.note}")
    # A baseline of another command cannot be compared; one that failed is tried again.
    cmd = json.dumps(run.paper.build_cmd)
    row = run.conn.execute("SELECT value FROM meta WHERE key='baseline_cmd'").fetchone()
    if row is None or row[0] != cmd:
        run.conn.execute("DELETE FROM build_baselines")
        run.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('baseline_cmd', ?)", (cmd,))
        run.conn.commit()
    old = run.conn.execute("SELECT * FROM build_baselines WHERE sha=? AND ok=1", (base,)).fetchone()
    if old is None:
        _store_baseline(run.conn, base, _run_latex(run, base, {}))
        old = run.conn.execute("SELECT * FROM build_baselines WHERE sha=?", (base,)).fetchone()
    if not old["ok"]:
        run.lines.append(f"latex: ok, {new.undefined} undefined; the base commit itself does not build")
        return new
    if new.undefined > old["undefined"]:
        raise Refused(f"latex: {new.undefined} undefined references and citations, {old['undefined']} before")
    run.lines.append(f"latex: ok, {new.undefined} undefined ({old['undefined']} before), "
                     f"{new.pages if new.pages is not None else 'unknown'} pages "
                     f"({old['pages'] if old['pages'] is not None else 'unknown'} before){new.note}")
    return new


def _run_latex(run: _Run, base: str, new_files: dict[str, str]) -> _Latex:
    """Run build_cmd in a temporary copy of the tree and read its logs."""
    with tempfile.TemporaryDirectory(prefix="papergraph-build-", ignore_cleanup_errors=True) as tmp:
        tree, out = Path(tmp, "tree"), Path(tmp, "output")
        run.mirror.export(base, tree)
        for f, text in new_files.items():
            (tree / f).write_bytes(text.encode("utf-8"))
        for log in tree.rglob("*.log"):   # committed logs would be read as if this run wrote them
            log.unlink()
        try:
            with open(out, "wb") as fh:
                proc = subprocess.Popen(run.paper.build_cmd, cwd=tree, stdin=subprocess.DEVNULL, stdout=fh,
                                        stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as e:
            return _Latex(False, 0, None, f"build_cmd did not start: {e}")
        try:
            code: int | None = proc.wait(run.paper.build_timeout)
        except BaseException as e:
            os.killpg(proc.pid, signal.SIGKILL)   # latexmk and the engine it started
            proc.wait()
            if not isinstance(e, subprocess.TimeoutExpired):
                raise
            code = None
        # TeX wraps its log at 79 characters, also inside words
        logs = [p.read_text(encoding="utf-8", errors="replace").replace("\n", "") for p in sorted(tree.rglob("*.log"))]
        if code != 0:
            output = out.read_text(encoding="utf-8", errors="replace")
            errors = re.findall(r"^! .*(?:\n.*\n?l\.\d+)?", output, re.M)[:3]   # TeX marks its errors with "! "
            tail = " ".join((" ".join(errors) or output[-300:]).split())
            what = f"build_cmd ran longer than {run.paper.build_timeout} s" if code is None else f"build_cmd exited with {code}"
            return _Latex(False, sum(len(_UNDEFINED.findall(t)) for t in logs), None, f"{what}: {tail}")
    pages = [int(m) for t in logs for m in _PAGES.findall(t)]
    return _Latex(True, sum(len(_UNDEFINED.findall(t)) for t in logs), sum(pages) if pages else None,
                  "" if logs else "; no .log file, only the exit code was checked")


def _store_baseline(conn: sqlite3.Connection, sha: str, r: _Latex) -> None:
    conn.execute("INSERT OR REPLACE INTO build_baselines(sha, undefined, pages, ok) VALUES(?,?,?,?)",
                 (sha, r.undefined, r.pages, int(r.ok)))
    conn.commit()


# ---------------------------------------------------------------- commit, push, sync

def _write_tree(run: _Run, edits: list[_Edit], spans: dict[str, tuple[int, int]], new_files: dict[str, str]) -> None:
    """Write and stage the edited files, and check in what git staged that nothing else changed."""
    for f, text in new_files.items():
        (run.clone.path / f).write_bytes(text.encode("utf-8"))
    if sorted(run.clone.stage(sorted(new_files))) != sorted(new_files):
        raise Refused("confined diff: other files than the edited ones changed")

    def outside(rev: str, file: str, held: list[tuple[int, int]]) -> list[str]:
        text, pos, out = run.clone.blob(file, rev).decode("utf-8"), 0, []
        for lo, hi in sorted(held):
            out.append(text[pos:lo])
            pos = hi
        return [*out, text[pos:]]
    for f in new_files:
        mine = [e for e in edits if e.unit["file"] == f]
        if outside("HEAD", f, [(e.unit["start_off"], e.unit["end_off"]) for e in mine]) != \
                outside("", f, [spans[e.id] for e in mine]):
            raise Refused(f"confined diff: {f} changed outside the edited units")
    run.lines.append(f"confined diff: ok, {len(new_files)} files, only the edited units")


def _message(run: _Run, edits: list[_Edit], message: str) -> str:
    out = [f"papergraph build: {len(edits)} units", ""]
    if message.strip():
        out += [message.strip(), ""]
    for e in edits:
        sec = run.conn.execute("SELECT title FROM units WHERE id=?", (e.unit["parent_id"],)).fetchone()
        old, new = (count_words(lex(t).masked) for t in (e.old, e.new))
        out.append(f"{e.unit['id']} {(sec['title'] if sec else None) or e.unit['kind']}: "
                   f"{old} -> {new} words, {e.origin}, {e.actor}")
    return "\n".join([*out, "", "Gates:", *(f"- {x}" for x in run.lines), "",
                      f"{BUILD_TRAILER} {', '.join(e.id for e in edits)}"]) + "\n"


def _drop_hints(conn: sqlite3.Connection, edit_ids: list[str]) -> None:
    """Take back what was announced for the units of these edits, and only that."""
    conn.executemany("DELETE FROM identity_hints WHERE unit_id IN (SELECT unit_id FROM edits WHERE id=?)", [(i,) for i in edit_ids])


def _write_hints(conn: sqlite3.Connection, edit_ids: list[str]) -> None:
    """Announce the new text hash of each edited unit, so the next snapshot gives it the same id."""
    _drop_hints(conn, edit_ids)
    for i in edit_ids:
        r = conn.execute("SELECT e.new_tex, u.id, u.kind FROM edits e JOIN units u ON u.id = e.unit_id WHERE e.id=?",
                         (i,)).fetchone()
        conn.execute("INSERT INTO identity_hints(text_hash, kind, unit_id) VALUES(?,?,?)",
                     (text_hash(lex(r["new_tex"]).masked), r["kind"], r["id"]))
    conn.commit()


def _publish(run: _Run, base: str, sha: str, edit_ids: list[str]) -> None:
    """Push the commit to the hub and sync. A failed push takes the commit back."""
    try:
        run.clone.push(run.paper.branch)
    except RuntimeError as e:
        if run.clone.hub_head(run.paper.branch) != sha:
            run.clone.reset(base)
            _drop_hints(run.conn, edit_ids)
            run.conn.commit()
            raise Refused(f"push to the hub failed, the commit was taken back: {e}") from None
    sync_locked(run.cfg, run.paper, False, True)
    if current_snapshot(run.conn)["sha"] != sha:
        raise Refused(f"{sha[:7]} is in the hub but not the newest commit there; run `papergraph sync`, then look at "
                      "`papergraph changes`")


def _finish(run: _Run, base: str, sha: str, edit_ids: list[str]) -> None:
    """From the commit to applied edits. Safe to run again after an interruption at any point."""
    _write_hints(run.conn, edit_ids)
    _publish(run, base, sha, edit_ids)
    edits = [run.conn.execute("SELECT * FROM edits WHERE id=?", (i,)).fetchone() for i in edit_ids]
    for e in edits:
        unit = run.conn.execute("SELECT text_hash, retired_snapshot FROM units WHERE id=?", (e["unit_id"],)).fetchone()
        if unit["retired_snapshot"] is not None or unit["text_hash"] != text_hash(lex(e["new_tex"]).masked) \
                or not same_tex(unit_raw(run.conn, e["unit_id"]), e["new_tex"]):
            raise Refused(f"{sha[:7]} is committed but {e['unit_id']} does not have the text of {e['id']} there; "
                          "take the build back with `papergraph build --undo`")
    for e in edits:
        _record(run, e, sha)
        run.decide(e["id"], "applied", None, sha)
        note = run.conn.execute("SELECT body FROM notes WHERE owner_id=?", (e["unit_id"],)).fetchone()
        if e["allow_anchors"] and note is not None and ALLOW_LINE.search(note[0]):   # the permission is used up
            execute(run.conn, SetNote(e["unit_id"], ALLOW_LINE.sub("", note[0]).strip(), text_hash(note[0])),
                    actor(), "build")


def _record(run: _Run, e: sqlite3.Row, sha: str) -> None:
    """Record what the prose of an applied edit was made from, once. An edit of the author, and one without a review
    record, leaves none: that text is protected like one the author wrote."""
    if not e["record"] or run.conn.execute("SELECT 1 FROM renderings WHERE edit_id=?", (e["id"],)).fetchone():
        return
    record = json.loads(e["record"])
    made_from = record.pop("bullets")
    synced = run.conn.execute("SELECT synced_seq FROM snapshots WHERE sha=?", (sha,)).fetchone()[0]
    version = next((v for v in reversed(bullet_versions(run.conn, e["unit_id"]))
                    if v["digest"] == made_from and v["seq"] < synced), None)   # not one accepted after an interrupted build
    if version is None:
        return
    r = execute(run.conn, RecordRendering(
        e["unit_id"], version["version"], e["base_hash"], Evidence(run.conn).dependencies(e["unit_id"], e["new_tex"], version["body"]),
        candidate_digest=exact_digest(e["new_tex"]), edit_id=e["id"], commit_sha=sha, **record), actor(), "build")
    run.lines.append(f"{e['id']} {e['unit_id']} " + ("review recorded" if r.status == "applied" else f"review not recorded: {r.reason}"))


def _states(run: _Run, edit_ids: list[str]) -> set[str]:
    """Statuses of the edits; empty when one of them is unknown, so the commit is not of this store."""
    rows = [run.conn.execute("SELECT status FROM edits WHERE id=?", (i,)).fetchone() for i in edit_ids]
    return set() if None in rows else {r[0] for r in rows}


def _resume(run: _Run) -> BuildReport | None:
    """Finish a build or an undo that was interrupted after its commit; None when there is none."""
    head, snap = run.clone.head(), current_snapshot(run.conn)
    parents = run.clone.parents(head)
    if snap is None or len(parents) != 1 or run.clone.hub_head(run.paper.branch) not in (parents[0], head) \
            or snap["sha"] not in (parents[0], head):
        return None
    message, before = run.clone.message(head), run.clone.message(parents[0])
    behind = snap["sha"] != head or run.clone.hub_head(run.paper.branch) != head
    ids, m = build_edits(message), _REVERTS.search(message)
    if ids and (states := _states(run, ids)) and ("pending" in states or behind and states & {"withdrawn", "conflict"}):
        what, step = "build", _finish
    elif m and m.group(1) == parents[0] and (ids := build_edits(before)) and _states(run, ids) - {"reverted"}:
        what, step = "undo", _finish_undo
    else:
        return None
    if run.dry:
        raise Refused(f"an interrupted {what} waits at {head[:7]}; run `papergraph build` to finish it")
    step(run, parents[0], head, ids)
    return BuildReport(0, head, [*run.lines, f"finished the interrupted {what} {head[:7]}"])


def _undo(run: _Run) -> BuildReport:
    head, snap = run.clone.head(), current_snapshot(run.conn)
    ids = build_edits(run.clone.message(head))
    if not ids or snap is None or snap["sha"] != head:   # else: a finished build, or one whose check failed
        done = _resume(run)
        if done is not None and _REVERTS.search(run.clone.message(done.sha)):
            return done
    base = _check_in_step(run)
    if not ids:
        raise Refused(f"{base[:7]} is not a build commit; only the newest commit can be undone")
    if run.dry:
        return BuildReport(0, None, [f"would revert {base[:7]} ({', '.join(ids)})"])
    try:
        sha = run.clone.revert_head()
    except RuntimeError as e:
        run.clone.reset(base)
        raise Refused(str(e)) from None
    _finish_undo(run, base, sha, ids)
    return BuildReport(0, sha, [f"reverted {base[:7]} with {sha[:7]}"])


def _finish_undo(run: _Run, base: str, sha: str, edit_ids: list[str]) -> None:
    _publish(run, base, sha, edit_ids)
    for i in edit_ids:
        run.decide(i, "reverted", f"undone by {sha[:7]}")
