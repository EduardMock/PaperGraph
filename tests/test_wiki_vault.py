"""The vault below `wiki/`: properties and links of the notes, the move of an older vault, the search index."""
import dataclasses
import hashlib
import json
import re
import shutil
import subprocess

import pytest

import papergraph.sync as sync_mod
import papergraph.vault.writer as writer_mod
from papergraph.build import build_paper
from papergraph.cli import main
from papergraph.commands import AcceptBullets, DecideEdit, SetBullets, SetFlag, SetNote, execute
from papergraph.config import load_config
from papergraph.gitmirror import Mirror
from papergraph.invariants import check_invariants
from papergraph.sync import run_command, sync_paper
from papergraph.textnorm import text_hash
from papergraph.vault.render import FOLDERS, NOTES_HINT, NOTES_MARKER, current_path, note_links
from papergraph.vault.spoken import math_words, spoken
from papergraph.vault.writer import VaultRefused
from papergraph.vaultview import list_vault, read_note
from gitutil import commit_file
from roundtrip import CAT, PEP, db, edit, note, propose, report, uid

NEW = "Peptides form \\TODO{cite data} clean clusters."
REQUIRED = ("title", "type", "status", "created", "updated", "tags")      # default policy of the vault lint
WIKILINK = re.compile(r"\[\[([^\]|#]+)")


def vgit(cfg, *args):
    vault = cfg.vault_path("MINI")
    return subprocess.run(["git", f"--git-dir={cfg.vault_git_path('MINI')}", f"--work-tree={vault}", *args], cwd=vault,
                          check=True, capture_output=True, text=True).stdout.strip()


def props(text):
    return dict(line.split(": ", 1) if ": " in line else (line.rstrip(":"), "")
                for line in text.split("---\n")[1].splitlines())


def generated(cfg):
    vault = cfg.vault_path("MINI")
    return {f.relative_to(vault).as_posix(): f.read_text() for f in sorted(vault.rglob("*.md"))}


def dead_links(files):
    names = {p.removesuffix(".md") for p in files}
    links = [(p, t.rstrip("\\")) for p, text in files.items() for t in WIKILINK.findall(text)]     # \\| in a table
    return [(p, t) for p, t in links if t not in names]


def broken(cfg):
    return check_invariants(db(cfg), cfg.vault_path("MINI"), Mirror(cfg.mirror_path("MINI")), cfg.papers["MINI"],
                            cfg.state_dir)


# ---------------------------------------------------------------- mathematics in words

@pytest.mark.parametrize("tex, words", [
    (r"t^{-3/2}", "t to the power minus three halves"),
    (r"\frac{4}{9}\,\frac{d^{2}}{D'}", "four ninths d squared over D'"),
    (r"\sqrt{\omega}", "square root of omega"),
    (r"R_1", "R1"),
    (r"^{1}\mathrm{H}", "1 H"),
    (r"a \ll b", "a much less than b"),
    (r"\int_0^\infty x\,dx", "integral 0 infinity x dx"),
])
def test_math_in_words(tex, words):
    assert re.sub(r"(?<=\d) (?=H)", " ", math_words(tex)).replace("1H", "1 H") == words


def test_spoken_text_makes_no_links_and_ends():
    assert spoken("The tail $t^{-3/2}$ is long.") == "The tail t to the power minus three halves is long."
    assert "[[" not in spoken("a [[b]] c") and "](" not in spoken("[a](b)")
    for bad in ("${$", "$}{$", "$\\frac{a}$", "$^$", "", None):
        assert isinstance(spoken(bad), str)


# ---------------------------------------------------------------- the notes

def test_layout_properties_and_links(built):
    files = generated(built)
    assert {p.split("/")[0] for p in files} == {"wiki"} and {"wiki/index.md", "wiki/hot.md"} <= set(files)
    for path, text in files.items():
        p = props(text)
        assert all(p.get(k) for k in REQUIRED), (path, p)
        assert re.fullmatch(r"\d{4}-\d\d-\d\d", p["created"]) and p["created"] <= p["updated"] and "address" not in p
    assert dead_links(files) == []
    heads = {r[0]: files[f"wiki/paragraphs/{r[0]}.md"].split("<!-- papergraph:")[0] for r in db(built).execute(
        "SELECT id FROM units WHERE kind='paragraph' AND retired_snapshot IS NULL")}
    assert heads and all(head.count("\nSearch text: ") == 1 and "is a search aid" in head for head in heads.values())
    assert all(NOTES_HINT in text for path, text in files.items() if "/paragraphs/" in path)


def test_previous_and_next_paragraph(built):
    files = {p: t for p, t in generated(built).items() if "/paragraphs/" in p}
    link = lambda text, word: (re.findall(word + r": \[\[([^|]+)", text) or [None])[0]
    after = {p: link(t, "Next") for p, t in files.items()}
    assert sum(v is not None for v in after.values()) >= 3
    for path, target in after.items():
        if target:
            assert link(files[target + ".md"], "Previous") == path.removesuffix(".md")


def test_text_that_is_not_current_is_marked(built, repos, mini_dir):
    u, w = uid(built, PEP), uid(built, CAT)
    assert "Not current" not in note(built, u).read_text()
    propose(built, u, NEW)
    sync_paper(built, "MINI")
    text = note(built, u).read_text()
    assert "Not current" in text and "Peptides cluster cleanly" in text.split("<!-- papergraph:")[0]   # the paper's text
    conn = db(built)
    execute(conn, DecideEdit(edit(built, "e0001")["id"], "rejected", "the check failed"), "author", "build")
    sync_paper(built, "MINI")
    assert "refused" in note(built, u).read_text() and "refused" in (built.vault_path("MINI") / "wiki/hot.md").read_text().lower()
    execute(conn, SetNote(w, "keep me", None), "author", "cli")
    commit_file(repos, "main.tex", (mini_dir / "main.tex").read_text().replace(CAT, ""))
    sync_paper(built, "MINI")
    assert "Not current: this is no longer in the paper" in note(built, w).read_text()
    assert dead_links(generated(built)) == []


def test_bullets_state(built):
    u, p = uid(built, PEP), lambda: props(note(built, uid(built, PEP)).read_text())["bullets"]
    assert p() == "none"
    execute(db(built), SetBullets(u, "- a point", None), "author", "cli")
    sync_paper(built, "MINI")
    assert p() == "draft"
    execute(db(built), AcceptBullets(u, text_hash("- a point")), "author", "cli")
    sync_paper(built, "MINI")
    assert p() == "accepted"


def test_hot_note_stays_short(built):
    conn = db(built)
    units = [r[0] for r in conn.execute("SELECT id FROM units WHERE kind='paragraph' AND retired_snapshot IS NULL")]
    for u in units:
        execute(conn, SetFlag(u, "weak"), "author", "cli")
        execute(conn, SetBullets(u, "- a point", None), "author", "cli")
        propose(built, u, "A new text for this paragraph.", allow=True)
    sync_paper(built, "MINI")
    hot = (built.vault_path("MINI") / "wiki/hot.md").read_text()
    assert len(hot.split()) < 500 and f": {len(units)}" in hot
    assert "A new text" not in hot and "Peptides cluster cleanly" not in hot          # states only, no claims


def test_dates_come_from_the_history(built, repos, mini_dir):
    u, w = uid(built, PEP), uid(built, CAT)
    conn = db(built)
    conn.execute("UPDATE snapshots SET committed_at='2026-01-02T10:00:00+01:00'")
    conn.commit()
    sync_paper(built, "MINI")
    first = {x: props(note(built, x).read_text()) for x in (u, w)}
    commit_file(repos, "main.tex", (mini_dir / "main.tex").read_text().replace("Peptides cluster cleanly", "Peptides cluster neatly"))
    sync_paper(built, "MINI")
    second = {x: props(note(built, x).read_text()) for x in (u, w)}
    assert second[w]["updated"] == first[w]["updated"] and second[w]["created"] == first[w]["created"]
    assert second[u]["created"] == first[u]["created"] and second[u]["updated"] > first[u]["updated"]


# ---------------------------------------------------------------- a vault of the older layout

def make_legacy(cfg):
    """Rewrite the synced vault as an older version left it: note folders at the top, 0_MINI.md, no wiki/."""
    vault, conn = cfg.vault_path("MINI"), db(cfg)
    rows = conn.execute("SELECT path, owner_id, snapshot_id FROM vault_files").fetchall()
    conn.execute("DELETE FROM vault_files")
    for path, owner, snapshot in rows:
        if path == "wiki/hot.md":
            continue
        old = "0_MINI.md" if path == "wiki/index.md" else path.removeprefix("wiki/")
        text = (vault / path).read_text().replace("[[wiki/index|", "[[0_MINI|").replace("[[wiki/", "[[")
        text = re.sub(r"^(title|status|created|updated|bullets): .*\n", "", text, flags=re.M)
        (vault / old).parent.mkdir(exist_ok=True)
        (vault / old).write_text(text)
        conn.execute("INSERT INTO vault_files VALUES(?,?,?,?)", (old, hashlib.sha256(text.encode()).hexdigest(), owner, snapshot))
    conn.commit()
    shutil.rmtree(vault / "wiki")
    shutil.rmtree(cfg.vault_git_path("MINI"))
    writer_mod.commit_vault(vault, cfg.vault_git_path("MINI"), "old layout")
    return vault


def with_user_edits(cfg):
    """A legacy vault with a pending edit, a link line, a remark and an own note, none of them ingested yet."""
    vault = make_legacy(cfg)
    u, w = uid(cfg, PEP), uid(cfg, CAT)
    p = vault / f"paragraphs/{u}.md"
    p.write_text(p.read_text().replace(PEP, NEW) + f"my remark\nlink:: [[paragraphs/{w}]] same data\n")
    (vault / "notes").mkdir(exist_ok=True)
    (vault / "notes/plan.md").write_text(f"# Plan\n\nSee [[paragraphs/{u}]].\n")
    return vault, u, w


def assert_moved(cfg, vault, u, w):
    assert not any((vault / f).exists() for f in (*FOLDERS, "0_MINI.md"))
    text = note(cfg, u).read_text()
    assert NEW in text and "my remark" in text and f"link:: [[paragraphs/{w}]] same data" in text
    assert [tuple(r) for r in db(cfg).execute("SELECT src, dst, label FROM user_links")] == [(u, w, "same data")]
    assert [tuple(r) for r in db(cfg).execute("SELECT unit_id, new_tex, status FROM edits")] == [(u, NEW, "pending")]
    assert (vault / "notes/plan.md").read_text() == f"# Plan\n\nSee [[paragraphs/{u}]].\n"
    assert vgit(cfg, "status", "--porcelain") == "" and broken(cfg) == []
    assert vgit(cfg, "log", "--format=%s").splitlines().count("papergraph: move the notes below wiki/") == 1
    assert sync_paper(cfg, "MINI").write.written == []


def test_move_of_an_older_vault(built):
    vault, u, w = with_user_edits(built)
    sync_paper(built, "MINI")
    assert_moved(built, vault, u, w)
    assert vgit(built, "log", "--format=%s").splitlines() == ["papergraph: move the notes below wiki/", "old layout"]


class Killed(BaseException):
    pass


def stops_at_the_first_delete(swap):
    def wrapped(vault, rel, seen, new, *more):
        if new is None:
            raise Killed
        return swap(vault, rel, seen, new, *more)
    return wrapped


@pytest.mark.parametrize("at", ["first write", "in the writes", "first delete", "before commit", "in the commit"])
def test_interrupted_move_is_finished_by_the_next_sync(built, monkeypatch, at):
    vault, u, w = with_user_edits(built)
    calls = {"n": 0}

    def dies(fn, when):
        def wrapped(*a, **k):
            calls["n"] += 1
            if calls["n"] == when:
                raise Killed
            return fn(*a, **k)
        return wrapped
    with monkeypatch.context() as m:
        if at == "first write":
            m.setattr(writer_mod, "_swap", dies(writer_mod._swap, 1))
        elif at == "in the writes":
            m.setattr(writer_mod, "_swap", dies(writer_mod._swap, 8))
        elif at == "first delete":
            m.setattr(writer_mod, "_swap", stops_at_the_first_delete(writer_mod._swap))
        elif at == "before commit":
            m.setattr(sync_mod, "commit_vault", dies(sync_mod.commit_vault, 1))
        else:                                  # staged, not committed
            m.setattr(writer_mod, "_is_move", dies(writer_mod._is_move, 1))
        with pytest.raises(Killed):
            sync_paper(built, "MINI")
    sync_paper(built, "MINI")
    assert_moved(built, vault, u, w)


def test_edits_at_the_old_and_the_new_path_are_both_kept(built, monkeypatch):
    vault, u, w = with_user_edits(built)
    with monkeypatch.context() as m:           # both files exist: written, nothing deleted yet
        m.setattr(writer_mod, "_swap", stops_at_the_first_delete(writer_mod._swap))
        with pytest.raises(Killed):
            sync_paper(built, "MINI")
    old, new = vault / f"paragraphs/{u}.md", note(built, u)
    assert old.exists() and new.exists()
    old.write_text(old.read_text() + "written at the old path\n")
    new.write_text(new.read_text() + "written at the new path\n")
    sync_paper(built, "MINI")
    text = new.read_text()
    assert "written at the old path" in text and "written at the new path" in text and not old.exists()


@pytest.mark.parametrize("where", ["old path", "moved by hand"])
def test_damaged_note_stops_the_whole_move(built, where):
    """The move is whole or does not start: the damaged note is found before anything is read, written or committed."""
    vault, u, w = with_user_edits(built)
    p = vault / f"paragraphs/{u}.md"
    good = p.read_text()
    if where == "moved by hand":
        (vault / "wiki/paragraphs").mkdir(parents=True)
        p = p.rename(vault / f"wiki/paragraphs/{u}.md")
    p.write_text(good.replace("<!-- papergraph:text:end -->\n", ""))
    before = generated(built)
    for _ in range(2):
        with pytest.raises(VaultRefused, match=rf"damaged: (wiki/)?paragraphs/{u}\.md \(text\)"):
            sync_paper(built, "MINI")
    assert generated(built) == before and vgit(built, "log", "--format=%s").splitlines() == ["old layout"]
    p.write_text(good)
    sync_paper(built, "MINI")
    assert_moved(built, vault, u, w)


def test_links_in_the_older_layout(built):
    u = uid(built, PEP)
    owners = {f"wiki/paragraphs/{u}.md": u}
    assert note_links(f"link:: [[paragraphs/{u}]] a\nlink:: [[wiki/paragraphs/{u}|x]] b\nlink:: [[{u}]] c\n", owners) == (
        [(u, "a"), (u, "b"), (u, "c")], [])
    assert current_path("sections/x.md") == "wiki/sections/x.md"
    assert [current_path(p) for p in ("notes/x.md", "wiki/index.md", "x.md")] == ["notes/x.md", "wiki/index.md", "x.md"]
    assert current_path("0_MINI.md") == "wiki/index.md"                                     # the index of the older layout
    vault = built.vault_path("MINI")
    (vault / "notes").mkdir(exist_ok=True)
    (vault / "notes/old.md").write_text(f"[[paragraphs/{u}]] and [[nowhere]] and [[0_MINI|start]]\n")
    files = {f["path"]: f for f in list_vault(vault, owners)["files"]}
    assert files["notes/old.md"]["links"] == ["wiki/index.md", f"wiki/paragraphs/{u}.md"]
    assert "wiki/sections/introduction.md" in files["wiki/index.md"]["links"]              # from a table
    assert read_note(vault, "wiki/index.md")["content"].startswith("---\n")


@pytest.mark.parametrize("where", ["wiki", "wiki/paragraphs", "note"])
def test_symbolic_links_are_refused(built, tmp_path, where):
    vault = make_legacy(built)
    outside = tmp_path / "outside"
    outside.mkdir()
    if where == "note":
        target = vault / f"paragraphs/{uid(built, PEP)}.md"
        shutil.move(target, outside / "n.md")
        target.symlink_to(outside / "n.md")
    else:
        (vault / where).parent.mkdir(exist_ok=True)
        (vault / where).symlink_to(outside)
    before = {p: t for p, t in generated(built).items()}
    with pytest.raises(VaultRefused, match="symbolic links in the vault: "):
        sync_paper(built, "MINI")
    assert generated(built) == before and len(list(outside.iterdir())) == (where == "note")
    assert vgit(built, "rev-list", "--count", "HEAD") == "1"


@pytest.mark.parametrize("content", ["# My own index\n", None])
def test_a_file_in_the_way_is_refused(built, content):
    vault = make_legacy(built)
    taken = vault / "wiki/index.md"
    if content is None:
        taken.mkdir(parents=True)
    else:
        taken.parent.mkdir()
        taken.write_text(content)
    with pytest.raises(VaultRefused, match="in the way: wiki/index.md"):
        sync_paper(built, "MINI")
    assert (vault / "0_MINI.md").exists() and not (vault / "wiki/hot.md").exists()
    assert content is None or taken.read_text() == content
    shutil.rmtree(vault / "wiki")
    sync_paper(built, "MINI")
    assert taken.is_file() and broken(built) == []


def test_own_files_below_wiki_are_left_alone(built):
    own = built.vault_path("MINI") / "wiki/paragraphs/my-idea.md"
    own.write_text("# Idea\n")
    sync_paper(built, "MINI")
    assert own.read_text() == "# Idea\n"


def test_a_deleted_note_comes_back(built):
    u = uid(built, PEP)
    p = note(built, u)
    p.write_text(p.read_text() + "a remark\n")
    sync_paper(built, "MINI")
    p.unlink()
    (built.vault_path("MINI") / "wiki/hot.md").unlink()
    sync_paper(built, "MINI")
    assert "a remark" in p.read_text() and (built.vault_path("MINI") / "wiki/hot.md").is_file()
    p.write_text(p.read_text().split(NOTES_MARKER)[0] + NOTES_MARKER + "\n")   # the user clears the note
    sync_paper(built, "MINI")
    assert "a remark" not in p.read_text()


# ---------------------------------------------------------------- the search index

LOG = 'echo run >> "$0/../index.log"; mkdir -p "$0/.vault-meta"; echo x > "$0/.vault-meta/index"'


def indexed(cfg, script=LOG, **more):
    return dataclasses.replace(cfg, papers={"MINI": dataclasses.replace(cfg.papers["MINI"], index_cmd=("sh", "-c", script, "{vault}"), **more)})


def runs(cfg):
    log = cfg.vault_path("MINI").parent / "index.log"
    return len(log.read_text().splitlines()) if log.exists() else 0


def test_index_runs_after_a_changed_projection_only(built, capsys):
    cfg, u = indexed(built), uid(built, PEP)
    sync_paper(cfg, "MINI")
    sync_paper(cfg, "MINI")
    assert runs(cfg) == 1
    note(cfg, u).write_text(note(cfg, u).read_text() + "a remark\n")
    sync_paper(cfg, "MINI")
    assert runs(cfg) == 2
    run_command(cfg, "MINI", lambda conn: SetFlag(u, "weak"), "web")           # the page does not wait for the index
    assert runs(cfg) == 2
    sync_paper(cfg, "MINI")                                                    # the next sync does the work
    assert runs(cfg) == 3
    shutil.rmtree(cfg.vault_path("MINI") / ".vault-meta")                      # a deleted index is built again
    sync_paper(cfg, "MINI")
    assert runs(cfg) == 4 and capsys.readouterr().err == ""
    assert (cfg.vault_path("MINI") / ".vault-meta/index").is_file()


def test_runtime_files_are_never_committed(built):
    cfg = indexed(built)
    (cfg.vault_path("MINI") / ".vault-meta").mkdir()                           # there before the first index run
    (cfg.vault_path("MINI") / ".vault-meta/early.json").write_text("{}")
    sync_paper(cfg, "MINI")
    note(cfg, uid(cfg, PEP)).write_text(note(cfg, uid(cfg, PEP)).read_text() + "a remark\n")
    sync_paper(cfg, "MINI")
    assert vgit(cfg, "log", "--all", "--format=%H", "--", ".vault-meta") == "" and vgit(cfg, "status", "--porcelain") == ""
    assert "/.vault-meta/" in (cfg.vault_git_path("MINI") / "info/exclude").read_text().splitlines()


def index_record(cfg):
    row = db(cfg).execute("SELECT value FROM meta WHERE key='index_problem'").fetchone()
    return json.loads(row[0]) if row else None


def test_a_failed_index_is_recorded_shown_and_repeated(built, capsys):
    bad = indexed(built, LOG + "; echo no disk space; exit 3")
    head, hot = vgit(built, "rev-parse", "HEAD"), built.vault_path("MINI") / "wiki/hot.md"
    r = sync_paper(bad, "MINI")
    err = capsys.readouterr().err
    assert "MINI: warning: the search index was not built: index_cmd exited with 3: no disk space" in err
    assert db(bad).execute("SELECT status FROM sync_runs ORDER BY id DESC").fetchone()[0] == "ok"      # apart from the sync
    first = index_record(bad)
    assert first["revision"] == head and first["reason"] == "index_cmd exited with 3: no disk space"
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00", first["at"])
    assert r.write.written == ["wiki/hot.md", "wiki/reports/roundtrip.md"]                             # they say so at once
    assert "search index is out of date: use file search" in hot.read_text()
    assert f"`{head[:7]}` failed: index_cmd exited with 3: no disk space" in report(bad)
    flagged = vgit(built, "rev-parse", "HEAD")
    r = sync_paper(bad, "MINI")                                                # repeated though nothing was written
    assert runs(bad) == 2 and "exited with 3" in capsys.readouterr().err and r.write.written == []
    assert index_record(bad)["revision"] == flagged and index_record(bad)["first"]["revision"] == head
    sync_paper(indexed(built), "MINI")                                         # the notes change back, and are indexed so
    assert index_record(built) is None and runs(built) == 4 and "out of date" not in hot.read_text()
    assert vgit(built, "diff", head, "HEAD") == ""
    head = vgit(built, "rev-parse", "HEAD")
    assert sync_paper(indexed(built), "MINI").write.written == [] and runs(built) == 4
    assert capsys.readouterr().err == "" and vgit(built, "rev-parse", "HEAD") == head


@pytest.mark.parametrize("lost", ["index", "stamp"])
def test_the_stamp_counts_only_beside_the_index(built, capsys, lost):
    cfg = indexed(built)
    sync_paper(cfg, "MINI")
    (cfg.vault_path("MINI") / ".vault-meta" / {"index": "index", "stamp": "papergraph-indexed"}[lost]).unlink()
    sync_paper(cfg, "MINI")
    sync_paper(cfg, "MINI")
    assert runs(cfg) == 2 and capsys.readouterr().err == "" and index_record(cfg) is None
    sync_paper(indexed(built, "rm -f .vault-meta/index"), "MINI")
    assert index_record(cfg)["reason"] == "index_cmd left no file in .vault-meta"


def test_an_interrupted_refresh_is_no_success(built, monkeypatch):
    cfg = indexed(built)
    sync_paper(cfg, "MINI")
    note(cfg, uid(cfg, PEP)).write_text(note(cfg, uid(cfg, PEP)).read_text() + "a remark\n")
    with monkeypatch.context() as m:
        m.setattr(writer_mod, "_run_index", lambda *a: (_ for _ in ()).throw(Killed()))
        with pytest.raises(Killed):
            sync_paper(cfg, "MINI")
    assert not (cfg.vault_path("MINI") / ".vault-meta/papergraph-indexed").exists()
    assert index_record(cfg)["reason"] == "the refresh was interrupted"
    sync_paper(cfg, "MINI")
    assert index_record(cfg) is None and runs(cfg) == 3                        # one more for the notes that said so


@pytest.mark.parametrize("what", ["folder", "link", "linked folder", "link at the end"])
def test_a_broken_stamp_is_an_index_failure(built, tmp_path, capsys, what):
    """The sync goes on, nothing is written through a link, and a repaired stamp clears the record."""
    meta, target = built.vault_path("MINI") / ".vault-meta", tmp_path / "outside"
    target.mkdir()
    (target / "mine").write_text("mine")
    stamp, cfg = meta / "papergraph-indexed", indexed(built)
    if what == "linked folder":
        meta.symlink_to(target)
    else:
        meta.mkdir()
        if what == "folder":
            stamp.mkdir()
        elif what == "link":
            stamp.symlink_to(target / "mine")
        else:
            cfg = indexed(built, LOG + '; mkdir "$0/.vault-meta/papergraph-indexed"')
    sync_paper(cfg, "MINI")
    assert "the search index was not built" in capsys.readouterr().err and index_record(cfg) is not None
    assert (target / "mine").read_text() == "mine" and [f.name for f in target.iterdir()] == ["mine"]
    meta.unlink() if what == "linked folder" else shutil.rmtree(meta)
    sync_paper(indexed(built), "MINI")
    assert index_record(cfg) is None


def test_an_edit_during_the_index_run_asks_for_another_one(built, capsys):
    p = note(built, uid(built, PEP))
    sync_paper(indexed(built, LOG + f'; echo "saved while indexing" >> "{p}"'), "MINI")
    assert "notes were edited while it was built" in capsys.readouterr().err
    assert index_record(built)["reason"].startswith("notes were edited while it was built")
    sync_paper(indexed(built), "MINI")
    assert index_record(built) is None and "saved while indexing" in p.read_text() and vgit(built, "status", "--porcelain") == ""


def test_index_that_does_not_start_or_hangs(built, capsys, monkeypatch):
    cfg = dataclasses.replace(built, papers={"MINI": dataclasses.replace(built.papers["MINI"], index_cmd=("/no/such/tool",))})
    sync_paper(cfg, "MINI")
    assert "index_cmd did not start" in capsys.readouterr().err
    monkeypatch.setattr(writer_mod, "INDEX_TIMEOUT", 0.3)
    sync_paper(indexed(built, "sleep 60"), "MINI")
    assert "index_cmd ran longer than 0.3 s" in capsys.readouterr().err


def test_an_edit_during_the_sync_is_kept_and_not_indexed(built, monkeypatch, capsys):
    cfg, u, w = indexed(built), uid(built, PEP), uid(built, CAT)
    sync_paper(cfg, "MINI")
    execute(db(cfg), SetFlag(u, "weak"), "author", "cli")                         # this note will be written again
    real, p = sync_mod.render_vault, note(cfg, u)

    def saves_meanwhile(*a):
        out = real(*a)
        p.write_text(p.read_text().replace(PEP, NEW) + "saved during the sync\n")
        return out
    with monkeypatch.context() as m:
        m.setattr(sync_mod, "render_vault", saves_meanwhile)
        r = sync_paper(cfg, "MINI")
    assert r.write.skipped == [f"wiki/paragraphs/{u}.md"] and "saved during the sync" in p.read_text()
    assert runs(cfg) == 1 and "notes were edited meanwhile" in capsys.readouterr().err
    sync_paper(cfg, "MINI")
    assert "saved during the sync" in p.read_text() and [e["new_tex"] for e in db(cfg).execute("SELECT * FROM edits")] == [NEW]
    assert runs(cfg) == 3 and capsys.readouterr().err == "" and index_record(cfg) is None   # with the notes that said so


def test_a_damaged_note_does_not_stop_the_index(built, capsys):
    cfg, p = indexed(built), note(built, uid(built, PEP))
    p.write_text(p.read_text().replace("<!-- papergraph:text:end -->\n", ""))
    sync_paper(cfg, "MINI")
    assert runs(cfg) == 1 and "damaged" in report(cfg) and "search index" not in capsys.readouterr().err


def test_build_runs_the_gate_before_the_index_and_tells_the_failures_apart(built, repos, capsys):
    """The index sees no half-done build, and its failure leaves the build a success."""
    order = built.vault_path("MINI").parent / "index.log"
    gate = ("sh", "-c", f'echo gate >> "{order}"; exit 0')
    cfg = indexed(built, build_cmd=gate)
    sync_paper(cfg, "MINI")
    order.unlink()
    propose(cfg, uid(cfg, PEP), NEW)
    r = build_paper(cfg, "MINI")
    assert r.code == 0 and capsys.readouterr().err == ""
    seen = order.read_text().split()
    assert "gate" in seen and "run" in seen and "gate" not in seen[seen.index("run"):]
    # the index fails: exit 0, a warning
    propose(cfg, uid(cfg, CAT), "The catalyst run gives three states \\TODO{add DOI}.")
    r = build_paper(indexed(built, "exit 5", build_cmd=gate), "MINI")
    assert r.code == 0 and r.sha and "warning: the search index was not built" in capsys.readouterr().err
    # the build fails: exit 1, no word about the index
    propose(cfg, uid(cfg, NEW), "Peptides \\TODO{cite data} differ.")
    r = build_paper(indexed(built, build_cmd=("sh", "-c", "exit 1")), "MINI")
    assert r.code == 1 and "search index" not in capsys.readouterr().err + " ".join(r.lines)


def test_index_cmd_in_the_config(built, capsys):
    path = built.root / "config.toml"
    text = path.read_text()
    path.write_text(text + f"index_cmd = {json.dumps(['sh', '-c', LOG, '{vault}'])}\n")
    cfg = load_config(path)
    assert cfg.papers["MINI"].index_cmd == ("sh", "-c", LOG, "{vault}") and built.papers["MINI"].index_cmd is None
    assert main(["--config", str(path), "sync", "--paper", "MINI"]) == 0 and runs(cfg) == 1
    for bad in ('"sh index.sh"', "[]", "[1]"):
        path.write_text(text + f"index_cmd = {bad}\n")
        with pytest.raises(ValueError, match="index_cmd"):
            load_config(path)


def test_folders_of_the_author_are_never_touched(built):
    """Sheets and notes survive a migration, syncs and a build, also when the database claims them as generated."""
    vault = make_legacy(built)
    files = {vault / f: f"{f}\r\n[[paragraphs/u0001]]  % src: N1\n".encode() for f in (
        "wiki/sheets/sec-conclusion.md", "wiki/sheets/sub/x.md", "wiki/sheets/u0001.md", "notes/plan.md", "notes/u0001.md", "own.md")}
    for f, data in files.items():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
    same = lambda: {f: f.read_bytes() for f in files if f.exists()} == files

    def claim():
        conn = db(built)
        conn.executemany("INSERT OR REPLACE INTO vault_files VALUES(?, 'x', NULL, NULL)",
                         [(str(f.relative_to(vault)),) for f in files] + [("wiki/../own.md",), ("wiki/sheets/gone.md",)])
        conn.commit()
    claim()
    sync_paper(built, "MINI")                                  # moves the older layout
    assert same() and (vault / "wiki/index.md").exists()
    assert [r[0] for r in db(built).execute("SELECT path FROM vault_files WHERE path LIKE '%sheets%' OR path LIKE '%own.md' OR path LIKE 'notes%'")] == []
    claim()
    assert sync_paper(built, "MINI").write.written == [] and same()
    claim()
    propose(built, uid(built, PEP), NEW)
    assert build_paper(built, "MINI").code == 0 and same()
    (vault / "wiki/index.md").unlink()                         # a rebuild writes the generated notes again, only these
    claim()
    sync_paper(built, "MINI")
    assert same() and (vault / "wiki/index.md").exists() and vgit(built, "status", "--porcelain") == ""
