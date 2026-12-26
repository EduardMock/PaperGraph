"""What the vault writer must never do: take over a file of the author, lose a save, leave the vault, or commit
runtime files. The saves are injected at the exact step of a replacement or a deletion."""
import hashlib
import os
import re
import shutil

import pytest

import papergraph.vault.writer as writer_mod
from papergraph.build import build_paper
from papergraph.cli import main
from papergraph.commands import AcceptBullets, DecideEdit, SetBullets, SetFlag, execute
from papergraph.db import exact_digest
from papergraph.sync import run_command, save_own, sync_paper
from papergraph.textnorm import text_hash
from papergraph.vault.render import read_regions
from papergraph.vault.writer import VaultRefused
from roundtrip import CAT, PEP, db, edit, note, propose, uid, update
from test_wiki_vault import NEW, Killed, broken, generated, make_legacy, props, vgit, with_user_edits


def tracked(cfg):
    return {r[0] for r in db(cfg).execute("SELECT path FROM vault_files")}


def run(cfg, sql, *args):
    conn = db(cfg)
    conn.execute(sql, args)
    conn.commit()


def open_edits(cfg):
    return [tuple(r) for r in db(cfg).execute("SELECT unit_id, new_tex, status FROM edits")]


# ---------------------------------------------------------------- 1. who owns a file

def test_a_copied_note_is_not_taken_over(built):
    """`generated: true` proves nothing: a file that is not recorded is replaced only when it already is the note."""
    vault, u = built.vault_path("MINI"), uid(built, PEP)
    path = f"wiki/paragraphs/{u}.md"
    run(built, "DELETE FROM vault_files WHERE path=?", path)
    before = (vault / path).stat().st_mtime_ns
    assert sync_paper(built, "MINI").write.written == [] and path in tracked(built)      # equal content is adopted
    assert (vault / path).stat().st_mtime_ns == before
    run(built, "DELETE FROM vault_files WHERE path=?", path)
    text = (vault / path).read_text() + "written into a copy\n"
    (vault / path).write_text(text)
    for _ in range(2):
        with pytest.raises(VaultRefused, match=f"in the way: {path}"):
            sync_paper(built, "MINI")
    assert (vault / path).read_text() == text


@pytest.mark.parametrize("what", ["note", "folder"])
def test_notes_moved_by_hand_keep_their_edits(built, what):
    """The moved note is read against the owner and the base of its old place."""
    vault, u, w = with_user_edits(built)
    (vault / "wiki").mkdir()
    if what == "folder":
        shutil.move(vault / "paragraphs", vault / "wiki/paragraphs")
    else:
        (vault / "wiki/paragraphs").mkdir()
        shutil.move(vault / f"paragraphs/{u}.md", vault / f"wiki/paragraphs/{u}.md")
    sync_paper(built, "MINI")
    text = note(built, u).read_text()
    assert open_edits(built) == [(u, NEW, "pending")] and NEW in text and "my remark" in text
    assert not (vault / "paragraphs").exists() and broken(built) == [] and sync_paper(built, "MINI").write.written == []


def test_an_edited_index_moved_by_hand_stops_the_move(built):
    vault = make_legacy(built)
    (vault / "wiki").mkdir()
    shutil.move(vault / "0_MINI.md", vault / "wiki/index.md")
    (vault / "wiki/index.md").write_text((vault / "wiki/index.md").read_text() + "my own plan\n")
    before = generated(built)
    with pytest.raises(VaultRefused, match="in the way: wiki/index.md"):
        sync_paper(built, "MINI")
    assert generated(built) == before and vgit(built, "rev-list", "--count", "HEAD") == "1"


@pytest.mark.parametrize("owner", [None, "u0001", "nobody"])
def test_a_row_is_no_proof_of_ownership(built, owner):
    """A row of the database that names a file of the author inside a generated folder does not delete it."""
    own = built.vault_path("MINI") / "wiki/paragraphs/private.md"
    own.write_text("private\n")
    run(built, "INSERT INTO vault_files VALUES('wiki/paragraphs/private.md', 'x', ?, NULL)", owner)
    assert sync_paper(built, "MINI").write.deleted == [] and own.read_text() == "private\n"
    assert "wiki/paragraphs/private.md" not in tracked(built)


def test_a_text_in_the_place_of_a_report_is_kept(built):
    p = built.vault_path("MINI") / "wiki/reports/check.md"
    p.write_text("# My own list\n")
    with pytest.raises(VaultRefused, match="in the way: wiki/reports/check.md"):
        sync_paper(built, "MINI")
    assert p.read_text() == "# My own list\n"


# ---------------------------------------------------------------- 2. a save in the last step

def once(monkeypatch, module, name, act, when=lambda *a: True, after=False):
    """Run `act` at the first matching call of a function, before or after it."""
    real, done = getattr(module, name), []

    def wrapped(*a, **k):
        if done or not when(*a):
            return real(*a, **k)
        done.append(1)
        if after:
            out = real(*a, **k)
            act()
            return out
        act()
        return real(*a, **k)
    monkeypatch.setattr(module, name, wrapped)
    return done


def before_touch(monkeypatch, path, act):
    """Run `act` right before the writer first replaces, moves or deletes the file, however it does that."""
    done = []

    def hook(module, name, hits):
        real = getattr(module, name)

        def wrapped(*a, **k):
            if not done and hits(*a):
                done.append(1)
                act()
            return real(*a, **k)
        monkeypatch.setattr(module, name, wrapped)
    hook(os, "replace", lambda a, b: str(path) in (str(a), str(b)))
    hook(writer_mod.Path, "unlink", lambda self: self == path)
    return done


def saves(path, old="", new="", more="saved in the last moment\n", in_place=True):
    """The author's editor saves: into the file, or by replacing it."""
    def act():
        text = path.read_text().replace(old, new) + more
        if in_place:
            path.write_text(text)
        else:
            tmp = path.with_name("editor.tmp")
            tmp.write_text(text)
            os.rename(tmp, path)
    return act


@pytest.mark.parametrize("in_place", [True, False])
def test_a_save_just_before_the_replacement_survives(built, monkeypatch, in_place):
    u = uid(built, PEP)
    p = note(built, u)
    execute(db(built), SetFlag(u, "weak"), "author", "cli")                       # this note is written again
    with monkeypatch.context() as m:
        hit = before_touch(m, p, saves(p, PEP, NEW, in_place=in_place))
        r = sync_paper(built, "MINI")
    assert hit and r.write.skipped == [f"wiki/paragraphs/{u}.md"] and "saved in the last moment" in p.read_text()
    sync_paper(built, "MINI")
    assert "saved in the last moment" in p.read_text() and "flag: weak" in p.read_text() and open_edits(built) == [(u, NEW, "pending")]
    assert broken(built) == [] and not list(p.parent.glob(".pg-*"))


def test_a_save_while_the_note_is_aside_survives(built, monkeypatch):
    """Between moving the old file aside and placing the new one: the new one never goes over a file."""
    u = uid(built, PEP)
    p = note(built, u)
    text = p.read_text()
    execute(db(built), SetFlag(u, "weak"), "author", "cli")
    with monkeypatch.context() as m:
        hit = once(m, os, "link", lambda: p.write_text(text + "saved in the last moment\n"), lambda a, b: str(b) == str(p))
        r = sync_paper(built, "MINI")
    assert hit and r.write.skipped and "saved in the last moment" in p.read_text()
    sync_paper(built, "MINI")
    assert "saved in the last moment" in p.read_text() and "flag: weak" in p.read_text()


@pytest.mark.parametrize("in_place", [True, False])
def test_a_save_just_before_the_deletion_survives(built, monkeypatch, in_place):
    """The old note of a move: the save is read at the old path by the next sync, and only then the move is committed."""
    vault, u = make_legacy(built), uid(built, PEP)
    p = vault / f"paragraphs/{u}.md"
    with monkeypatch.context() as m:
        hit = before_touch(m, p, saves(p, PEP, NEW, in_place=in_place))
        r = sync_paper(built, "MINI")
    assert hit and r.write.skipped == [f"paragraphs/{u}.md"] and "saved in the last moment" in p.read_text()
    assert vgit(built, "log", "--format=%s").splitlines() == ["old layout"]                  # no half move
    sync_paper(built, "MINI")
    assert not p.exists() and "saved in the last moment" in note(built, u).read_text()
    assert open_edits(built) == [(u, NEW, "pending")]
    assert vgit(built, "log", "--format=%s").splitlines() == ["papergraph: move the notes below wiki/", "old layout"]


def test_a_new_file_at_the_place_of_a_deleted_note_survives(built, monkeypatch):
    vault, u = make_legacy(built), uid(built, PEP)
    p = vault / f"paragraphs/{u}.md"
    text = p.read_text()
    with monkeypatch.context() as m:
        hit = once(m, writer_mod.Path, "unlink", lambda: p.write_text(text + "saved in the last moment\n"),
                   lambda self, **k: self.name == f".pg-old-{u}.md" and self.parent == p.parent)
        assert sync_paper(built, "MINI").write.skipped == [f"paragraphs/{u}.md"]
    assert hit and "saved in the last moment" in p.read_text()
    sync_paper(built, "MINI")
    assert "saved in the last moment" in note(built, u).read_text() and not p.exists()


def test_a_write_through_an_open_file_is_recovered(built, monkeypatch, capsys):
    """A program that has the old file open writes into it after the last comparison but one."""
    u = uid(built, PEP)
    p = note(built, u)
    execute(db(built), SetFlag(u, "weak"), "author", "cli")
    with open(p, "a") as handle, monkeypatch.context() as m:
        def late():
            handle.write("written late\n")
            handle.flush()
        hit = once(m, os, "link", late, lambda a, b: str(b) == str(p))
        sync_paper(built, "MINI")
    kept = built.vault_path("MINI") / f"notes/{u}-recovered.md"
    assert hit and "flag: weak" in p.read_text() and kept.read_text().endswith("written late\n")
    assert f"that text is in notes/{u}-recovered.md" in capsys.readouterr().err
    assert vgit(built, "status", "--porcelain") == "" and sync_paper(built, "MINI").write.written == []


@pytest.mark.parametrize("change", ["none", "remark", "text"])
@pytest.mark.parametrize("layout", ["present", "older"])
def test_killed_between_the_file_and_its_record(built, monkeypatch, layout, change):
    """The new file is in place, the database does not know it yet. What the author writes into it is an edit."""
    u = uid(built, PEP)
    if layout == "older":
        make_legacy(built)
    else:
        execute(db(built), SetFlag(u, "weak"), "author", "cli")
    path = f"wiki/paragraphs/{u}.md"
    p = built.vault_path("MINI") / path

    def die():
        raise Killed
    with monkeypatch.context() as m:
        once(m, writer_mod, "_swap", die, lambda vault, rel, *a: rel == path, after=True)
        with pytest.raises(Killed):
            sync_paper(built, "MINI")
    assert p.exists() and (path in tracked(built)) == (layout == "present")
    if change == "remark":
        p.write_text(p.read_text() + "written before the next sync\n")
    elif change == "text":
        p.write_text(p.read_text().replace(PEP, NEW))
    sync_paper(built, "MINI")
    text = p.read_text()
    assert ("written before the next sync" in text) == (change == "remark")
    assert open_edits(built) == ([(u, NEW, "pending")] if change == "text" else [])
    assert broken(built) == [] and vgit(built, "status", "--porcelain") == "" and sync_paper(built, "MINI").write.written == []


def test_a_foreign_file_after_an_interrupted_write_is_refused(built, monkeypatch):
    """The announcement of a write is no licence for another file that turns up in its place."""
    make_legacy(built)
    with monkeypatch.context() as m:
        m.setattr(writer_mod, "_swap", lambda *a: (_ for _ in ()).throw(Killed()))
        with pytest.raises(Killed):
            sync_paper(built, "MINI")
    taken = built.vault_path("MINI") / "wiki/index.md"
    taken.parent.mkdir(exist_ok=True)
    taken.write_text("# Mine\n")
    with pytest.raises(VaultRefused, match="in the way: wiki/index.md"):
        sync_paper(built, "MINI")
    assert taken.read_text() == "# Mine\n"


@pytest.mark.parametrize("edited", [False, True])
def test_killed_while_the_old_file_is_aside(built, monkeypatch, edited):
    u = uid(built, PEP)
    p = note(built, u)
    execute(db(built), SetFlag(u, "weak"), "author", "cli")

    def die():
        raise Killed
    with monkeypatch.context() as m:
        once(m, os, "link", die, lambda a, b: str(b) == str(p))
        with pytest.raises(Killed):
            sync_paper(built, "MINI")
    aside = p.with_name(f".pg-old-{u}.md")
    assert aside.exists() and not p.exists()
    if edited:
        aside.write_text(aside.read_text() + "written late\n")
    sync_paper(built, "MINI")
    assert not aside.exists() and "flag: weak" in p.read_text() and ("written late" in p.read_text()) == edited


def test_the_note_of_the_viewer_is_saved_the_same_way(built, monkeypatch):
    assert save_own(built, "MINI", "notes/plan.md", "one", None) == ("applied", None)
    p = built.vault_path("MINI") / "notes/plan.md"
    base = hashlib.sha256(p.read_bytes()).hexdigest()
    with monkeypatch.context() as m:
        assert before_touch(m, p, lambda: p.write_text("saved in Obsidian\n")) == []
        assert save_own(built, "MINI", "notes/plan.md", "two", base)[0] == "rejected"
    assert p.read_text() == "saved in Obsidian\n"


# ---------------------------------------------------------------- 3. the folder of the vault

@pytest.mark.parametrize("where", ["vault", "parent"])
def test_a_linked_vault_is_refused(built, tmp_path, where):
    vault, u = built.vault_path("MINI"), uid(built, PEP)
    real = vault if where == "vault" else vault.parent
    outside = real.rename(tmp_path / "outside")
    real.symlink_to(outside, target_is_directory=True)
    (vault / "wiki/index.md").unlink()
    (vault / "wiki/reports/private.md").write_text("private")
    run(built, "INSERT INTO vault_files VALUES('wiki/reports/private.md', 'x', NULL, NULL)")
    before = {p: p.read_bytes() for p in outside.rglob("*") if p.is_file()}
    for call in (lambda: sync_paper(built, "MINI"), lambda: save_own(built, "MINI", "notes/plan.md", "x", None),
                 lambda: run_command(built, "MINI", lambda conn: SetFlag(u, "weak"), "web"),
                 lambda: writer_mod.commit_vault(vault, built.vault_git_path("MINI"), "x")):
        with pytest.raises(VaultRefused, match="on the way to the vault"):
            call()
    assert {p: p.read_bytes() for p in outside.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("where", ["", "wiki/paragraphs"])
@pytest.mark.parametrize("step", ["replace", "delete"])
def test_a_folder_that_becomes_a_link_during_the_sync(built, tmp_path, monkeypatch, where, step):
    """The way is checked again right before each file is touched."""
    vault = make_legacy(built) if step == "delete" else built.vault_path("MINI")
    where = where if step == "replace" or not where else "paragraphs"
    u, outside = uid(built, PEP), tmp_path / "outside"
    execute(db(built), SetFlag(u, "weak"), "author", "cli")

    def redirect():
        real = (vault / where).rename(outside)
        (vault / where).symlink_to(real, target_is_directory=True)
        redirect.before = {p: p.read_bytes() for p in outside.rglob("*") if p.is_file()}
    rel = f"paragraphs/{u}.md" if step == "delete" else f"wiki/paragraphs/{u}.md"
    once(monkeypatch, writer_mod, "_swap", redirect, lambda v, r, *a: r == rel)
    with pytest.raises(VaultRefused, match="symbolic links"):
        sync_paper(built, "MINI")
    assert {p: p.read_bytes() for p in outside.rglob("*") if p.is_file()} == redirect.before


@pytest.mark.parametrize("rel", ["notes/plan.md", "wiki/sheets/sec-r.md", "wiki/../own.md", "own.md", "/etc/hostname", ".obsidian/graph.json"])
def test_the_last_step_touches_generated_folders_only(built, rel):
    vault = built.vault_path("MINI")
    p = vault / rel
    if not rel.startswith("/"):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("mine")
    data = p.read_bytes()
    for new in (None, b"new"):
        with pytest.raises(VaultRefused, match="not in a folder that PaperGraph writes"):
            writer_mod._swap(vault, rel, data, new)
    assert p.read_bytes() == data


# ---------------------------------------------------------------- 4. runtime files and the vault git

@pytest.mark.parametrize("how", ["committed before", "staged by hand", "negated"])
def test_runtime_files_leave_the_vault_git(built, how):
    vault = built.vault_path("MINI")
    (vault / ".vault-meta/chunks").mkdir(parents=True)
    f = vault / ".vault-meta/chunks/a b.json"
    f.write_text("{}")
    exclude = built.vault_git_path("MINI") / "info/exclude"
    if how == "negated":
        exclude.write_text("!/.vault-meta/\n!/.vault-meta/**\n")
    else:
        vgit(built, "add", "-f", "--", ".vault-meta")
        if how == "committed before":
            vgit(built, "-c", "user.name=x", "-c", "user.email=x@example.org", "commit", "-qm", "with the index")
    f.write_text('{"newer": 1}')
    execute(db(built), SetFlag(uid(built, PEP), "weak"), "author", "cli")
    sync_paper(built, "MINI")
    assert vgit(built, "ls-tree", "-r", "--name-only", "HEAD", "--", ".vault-meta") == vgit(built, "ls-files", "--", ".vault-meta") == ""
    assert f.read_text() == '{"newer": 1}'


def test_a_staged_runtime_file_stops_the_commit(built, monkeypatch):
    """The staged tree is checked itself, not only the command that cleans it."""
    vault, real = built.vault_path("MINI"), writer_mod._git
    (vault / ".vault-meta").mkdir()
    (vault / ".vault-meta/x.json").write_text("{}")
    vgit(built, "add", "-f", "--", ".vault-meta")
    head = vgit(built, "rev-parse", "HEAD")
    monkeypatch.setattr(writer_mod, "_git", lambda g, v, *a, **k: real(g, v, "version") if a[0] == "rm" else real(g, v, *a, **k))
    with pytest.raises(VaultRefused, match="runtime files are staged"):
        writer_mod.commit_vault(vault, built.vault_git_path("MINI"), "x")
    assert vgit(built, "rev-parse", "HEAD") == head


def test_other_exclusions_stay(built):
    path = built.vault_git_path("MINI") / "info/exclude"
    ours = path.read_text()
    path.write_text("# mine\n/private/\n" + "\n".join(writer_mod.GIT_EXCLUDE) + "\n*.bak\n")       # and lines of an earlier version
    vault = built.vault_path("MINI")
    (vault / "x.bak").write_text("x")
    for _ in range(2):
        execute(db(built), SetFlag(uid(built, PEP), "weak"), "author", "cli")
        sync_paper(built, "MINI")
        text = path.read_text()
        assert text.startswith("# mine\n/private/\n*.bak\n") and text.count("papergraph: begin") == 1
        assert text.count("/.vault-meta/") == 1 and text.endswith(ours[ours.index("# papergraph: begin"):])
        path.write_text(text + "# after\n")
    assert "x.bak" not in vgit(built, "ls-files")


# ---------------------------------------------------------------- 6. the job of a paragraph

JOB = "say % that $R^{-3}$ falls [[off]] <!-- papergraph:text:end -->"
DOC = "\\begin{document}\n\\section{S}\\label{sec:s}\n\n%s\nThe tail falls slowly.\n\nNo job here.\n\\end{document}\n"


def stored(cfg):
    conn = db(cfg)
    return {t: [tuple(r) for r in conn.execute(q)] for t, q in {
        "units": "SELECT kind, text_hash, text_plain, words, extra FROM units WHERE retired_snapshot IS NULL ORDER BY ord",
        "raw": "SELECT raw FROM unit_raw ORDER BY raw", "sentences": "SELECT text_hash, text_plain FROM sentences "
        "WHERE retired_snapshot IS NULL ORDER BY text_plain", "bullets": "SELECT * FROM bullets", "edits": "SELECT * FROM edits",
        "fts": "SELECT text FROM fts ORDER BY text"}.items()}


def test_the_job_line_is_shown_and_changes_nothing(built, repos):
    update(built, repos, "main.tex", (DOC.replace("%s", "% --- paragraph ---")).encode())
    u = uid(built, "The tail")
    before, region = stored(built), read_regions(note(built, u).read_text())[0]["text"]
    assert "\nJob: " not in note(built, u).read_text()
    update(built, repos, "main.tex", (DOC.replace("%s", "% --- paragraph ---\n% job: " + JOB)).encode())
    text = note(built, u).read_text()
    head = text.split("<!-- papergraph:")[0]
    assert "\nJob: say % that R to the power minus 3 falls [ [off]] papergraph:text:end -->\n" in head
    assert stored(built) == before and read_regions(text) == ({"text": region, "bullets": ("none", "")}, [])
    assert sum("\nJob: " in t for t in generated(built).values()) == 1 and broken(built) == []
    propose(built, u, "The tail falls very slowly.")                            # a build leaves the line where it is
    assert build_paper(built, "MINI").code == 0
    assert (built.papers["MINI"].work_clone / "main.tex").read_text() == (
        DOC.replace("%s", "% --- paragraph ---\n% job: " + JOB)).replace("falls slowly", "falls very slowly")
    assert "\nJob: say" in note(built, u).read_text()


@pytest.mark.parametrize("before, jobs", [
    ("% --- paragraph ---\n\n% job: too far", 0), ("% job: no marker", 0), ("% --- paragraph ---\n% other\n% job: too far", 0),
    ("% --- paragraph ---\n%job:near", 1)])
def test_only_the_line_after_a_marker_is_a_job(built, repos, before, jobs):
    update(built, repos, "main.tex", DOC.replace("%s", before).encode())
    assert note(built, uid(built, "The tail")).read_text().count("\nJob: ") == jobs


def test_several_jobs_in_one_unprepared_list(built, repos):
    update(built, repos, "main.tex", DOC.replace("%s", "\\begin{itemize}\n% --- paragraph ---\n% job: one\n\\item A\n"
                                                 "% --- paragraph ---\n% job: two\n\\item B\n\\end{itemize}\n").encode())
    assert "\nJob: one\nJob: two\n" in note(built, uid(built, "\\item A")).read_text()


def test_a_store_without_jobs_reads_them_at_the_next_sync(built, repos):
    update(built, repos, "main.tex", DOC.replace("%s", "% --- paragraph ---\n% job: first").encode())
    run(built, "DELETE FROM meta WHERE key='jobs'")
    sync_paper(built, "MINI")
    assert "\nJob: first\n" in note(built, uid(built, "The tail")).read_text()
    assert not sync_paper(built, "MINI").changed


# ---------------------------------------------------------------- open edits, and what rendering leaves alone

@pytest.mark.parametrize("status", ["pending", "conflict"])
def test_open_edits_go_through_the_move(built, status):
    u = uid(built, PEP)
    execute(db(built), SetBullets(u, "- old point", None), "author", "cli")
    e = propose(built, u, NEW)
    if status == "conflict":
        execute(db(built), DecideEdit(e, "conflict", "the source changed"), "author", "system")
    sync_paper(built, "MINI")
    vault = make_legacy(built)
    p = vault / f"paragraphs/{u}.md"
    p.write_text(p.read_text().replace("- old point", "- new point") + "my remark\n")
    sync_paper(built, "MINI")
    text = note(built, u).read_text()
    assert edit(built, e)["status"] == status and open_edits(built) == [(u, NEW, status)]
    assert f"{'pending edit' if status == 'pending' else 'conflict'} {e}" in text and read_regions(text)[0]["text"][1] == NEW
    assert db(built).execute("SELECT body FROM bullets").fetchall()[0][0] == "- new point" and "my remark" in text and not p.exists()


def test_rendering_and_reading_change_no_stored_value(built):
    """Hashes, word counts, bodies and the build input are the same before and after two rounds through the vault."""
    u = uid(built, PEP)
    execute(db(built), SetBullets(u, "- a  point $x^2$\n  % src: F1b", None), "author", "cli")
    propose(built, uid(built, CAT), "The catalyst gives $t^{-3/2}$ \\TODO{add DOI}.")
    before = stored(built)
    for _ in range(2):
        for p in built.vault_path("MINI").rglob("*.md"):                        # every note counts as changed on disk
            p.write_text(p.read_text().replace("\n## Notes\n", "\n## Notes \n"))
        sync_paper(built, "MINI")
        assert stored(built) == before
    regions = read_regions(note(built, u).read_text())[0]
    assert regions["text"][1] == PEP
    assert regions["bullets"] == (exact_digest("- a  point $x^2$\n  % src: F1b"), "- a  point $x^2$\n  % src: F1b\n")


# ---------------------------------------------------------------- review R3a

def old_note(cfg, u, bullets):
    """The note of a unit as the version before the exact digests wrote it."""
    p = note(cfg, u)
    text = re.sub(r"^(rendering|style):.*\n", "", p.read_text(), flags=re.M).replace(exact_digest(bullets), text_hash(bullets))
    p.write_text(text)
    run(cfg, "UPDATE vault_files SET sha256=? WHERE path=?", writer_mod._sha(text), f"wiki/paragraphs/{u}.md")
    return p


def test_a_line_break_edit_of_an_old_note_is_not_lost(built):
    """The old base cannot tell whether the author touched the bullets, so both texts are kept."""
    u, body = uid(built, PEP), "- x % note\n- y"
    execute(db(built), SetBullets(u, body, None), "author", "cli")
    sync_paper(built, "MINI")
    p = old_note(built, u, body)
    p.write_text(p.read_text().replace(body, "- x % note - y"))
    execute(db(built), SetBullets(u, "- another change", None), "author", "cli")
    sync_paper(built, "MINI")
    now = db(built).execute("SELECT body FROM bullets").fetchone()[0]
    assert "- x % note - y" in now and "- another change" in now and "- x % note - y" in p.read_text()


def test_an_edit_of_an_old_note_beside_a_new_line_break(built):
    """Only the line breaks of the store changed: the old base looks right and still proves nothing."""
    u, body = uid(built, PEP), "- x % note\n- y"
    execute(db(built), SetBullets(u, body, None), "author", "cli")
    sync_paper(built, "MINI")
    p = old_note(built, u, body)
    p.write_text(p.read_text().replace(body, "- x % note\n- z"))
    execute(db(built), SetBullets(u, "- x % note\n\n- y", None), "author", "cli")
    sync_paper(built, "MINI")
    now = db(built).execute("SELECT body FROM bullets").fetchone()[0]
    assert "- x % note\n- z" in now and "- x % note\n\n- y" in now


@pytest.mark.parametrize("edited", ["line break", "words", "remark only"])
@pytest.mark.parametrize("source", ["same", "newer"])
def test_the_text_of_an_old_note(built, repos, source, edited):
    """The same for the text region: its old base ignored line breaks as well."""
    raw = "The tail falls % slowly\nand smoothly."
    update(built, repos, "main.tex", DOC.replace("%s", raw + "\n").encode())
    u = uid(built, "The tail falls % slowly")
    p, path = note(built, u), f"wiki/paragraphs/{u}.md"
    text = re.sub(r"^(rendering|style):.*\n", "", p.read_text(), flags=re.M)
    text = re.sub(r"(text:begin base=)[0-9a-f]+", lambda m: m.group(1) + text_hash(raw), text)
    run(built, "UPDATE vault_files SET sha256=? WHERE path=?", writer_mod._sha(text), path)
    new = {"line break": raw.replace("\n", " "), "words": raw.replace("smoothly", "evenly"), "remark only": raw}[edited]
    p.write_text(text.replace(raw, new) + "a remark\n")
    if source == "newer":                      # the store moved on, the vault was not written since
        run(built, "UPDATE unit_raw SET raw='Another text.' WHERE unit_id=?", u)
    conn = db(built)
    writer_mod.apply_user_edits(conn, built.vault_path("MINI"), main="main.tex", actor="author")
    # The old base cannot tell which source the author saw, so an edit is a conflict in each case.
    kept = edited != "remark only" or source == "newer"
    assert open_edits(built) == ([(u, new, "conflict")] if kept else [])


@pytest.mark.parametrize("how", ["rejected", "raised"])
def test_the_note_is_in_step_after_a_failed_command(built, how):
    u = uid(built, PEP)
    execute(db(built), SetBullets(u, "- old", None), "author", "cli")
    execute(db(built), AcceptBullets(u, exact_digest("- old")), "author", "cli")
    sync_paper(built, "MINI")
    p = note(built, u)
    assert props(p.read_text())["bullets"] == "accepted"
    p.write_text(p.read_text().replace("- old", "- new"))
    if how == "rejected":
        assert main(["--config", str(built.root / "config.toml"), "bullets", "MINI", u, "--accept", "--base", exact_digest("- old")]) == 1
    else:
        def make(conn):
            raise ValueError("the text is empty")
        with pytest.raises(ValueError, match="the text is empty"):
            run_command(built, "MINI", make, "web")
    text = p.read_text()
    assert props(text)["bullets"] == "draft" and "accepted=stale" in text and "- new" in text
    assert vgit(built, "status", "--porcelain") == "" and sync_paper(built, "MINI").write.written == []


def test_a_failed_command_without_edits_writes_nothing(built):
    head = vgit(built, "rev-parse", "HEAD")
    assert run_command(built, "MINI", lambda conn: AcceptBullets(uid(built, PEP), "x"), "web")[0] == "rejected"
    assert vgit(built, "rev-parse", "HEAD") == head


@pytest.mark.parametrize("itself", [True, False])
def test_the_note_says_why_accepted_bullets_do_not_count(built, itself):
    u, other = uid(built, PEP), uid(built, CAT)
    execute(db(built), SetBullets(u, "- point", None), "author", "cli")
    execute(db(built), AcceptBullets(u, exact_digest("- point")), "author", "cli")
    run(built, "INSERT INTO splits(unit_id, origin_id, origin_hash, seq) VALUES(?,?,'',99999)", u, u if itself else other)
    sync_paper(built, "MINI")
    text = note(built, u).read_text()
    assert ("several paragraphs have the same text" in text) == itself
    assert ("accepted for a longer text" in text) != itself
    row = next(x for x in (built.vault_path("MINI") / "wiki/reports/renderings.md").read_text().splitlines() if u in x)
    assert "no (split" in row
