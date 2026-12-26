import pytest

import papergraph.build as build_mod
from papergraph.build import build_paper
from papergraph.commands import AddLink, SetFlag, SetNote, execute
from papergraph.gitmirror import CommitInfo, WorkClone, classify_origin, is_local_url
from papergraph.store import current_units
from papergraph.sync import sync_paper
from gitutil import commit_file, git
from roundtrip import PEP, commits, db, edit, note, propose, report, state, uid, update, with_paper, work

NEW = "Peptides form \\TODO{cite data} clean clusters."


# ---------------------------------------------------------------- preconditions

@pytest.mark.parametrize("break_it, reason", [
    (lambda w, repos: (w / "main.tex").write_text("dirty"), "uncommitted"),
    (lambda w, repos: (w / "stray.txt").write_text("x"), "untracked"),
    (lambda w, repos: git(w, "checkout", "-qb", "other"), "is on other, not on main"),
    (lambda w, repos: git(w, "remote", "set-url", "origin", "https://git.example.org/x"), "not a local path"),
    (lambda w, repos: git(w, "remote", "set-url", "origin", "git@host:x.git"), "not a local path"),
    (lambda w, repos: git(w, "remote", "set-url", "--push", "origin", "https://git.example.org/x"), "not a local path"),
    (lambda w, repos: git(w, "config", "url.https://git.example.org/.insteadOf", "/"), "not a local path"),
    (lambda w, repos: git(w, "remote", "set-url", "origin", str(repos.source)), "not the repository PaperGraph reads"),
    (lambda w, repos: git(w, "remote", "remove", "origin"), "no origin"),
    (lambda w, repos: git(w, "commit", "-q", "--allow-empty", "-m", "own work"), "but the hub at"),
])
def test_preconditions(built, repos, break_it, reason):
    propose(built, uid(built, PEP), NEW)
    break_it(work(built), repos)
    before = state(built, repos)
    r = build_paper(built, "MINI")
    assert r.code == 1 and reason in r.lines[-1] and state(built, repos) == before


def test_store_behind_and_missing_clone(built, repos):
    propose(built, uid(built, PEP), NEW)
    commit_file(repos, "references.bib", "@article{kim2020, title={x}}\n@article{fisher1936, title={y}}\n")
    assert "git pull" in build_paper(built, "MINI").lines[-1]
    git(work(built), "pull", "-q")
    assert "papergraph sync --paper MINI" in build_paper(built, "MINI").lines[-1]
    assert "no work_clone is set" in build_paper(with_paper(built, work_clone=None), "MINI").lines[-1]
    assert "is not a git clone" in build_paper(with_paper(built, work_clone=built.root), "MINI").lines[-1]


def test_local_urls():
    assert all(is_local_url(u) for u in ("/a/b.git", "../hub.git", "./x:y"))
    assert not any(is_local_url(u) for u in ("", "https://h/x", "ssh://h/x", "git@h:x", "host:x", "ext::sh -c x", "file:///x"))


def test_build_origin():
    origin = lambda msg: classify_origin(CommitInfo("s", None, "a", "node", "t", msg))
    assert origin("papergraph build: 1 units\n\nu0001\n\nPaperGraph-Build: e0001, e0002") == "build"
    assert origin("Mentions\n\nPaperGraph-Build: e0001\n\nin the middle") == "overleaf"


# ---------------------------------------------------------------- conflict

def test_conflict_keeps_both_texts(built, repos):
    u = uid(built, PEP)
    e = propose(built, u, NEW)
    theirs = "Peptides cluster very cleanly \\TODO{cite data}."
    update(built, repos, "main.tex", (work(built) / "main.tex").read_bytes().replace(PEP.encode(), theirs.encode()))
    assert (edit(built, e)["status"], edit(built, e)["reason"]) == ("conflict", "the source changed since this edit")
    text = note(built, u).read_text()
    assert f"conflict {e}: the source changed" in text and NEW in text and "> " + theirs in text
    r = build_paper(built, "MINI")
    assert r.lines == ["nothing to build"] and commits(built) == 2 and e in report(built)
    p = note(built, u)                                     # merging the two in the note resolves it
    p.write_text(p.read_text().replace(NEW, "Peptides form \\TODO{cite data} very clean clusters."))
    assert build_paper(built, "MINI").code == 0 and "very clean clusters" in (work(built) / "main.tex").read_text()


def test_comment_only_source_change_is_a_conflict(built, repos):
    """The stored text hash ignores comments; an edit must not silently undo a co-author's comment."""
    update(built, repos, "main.tex", b"\\begin{document}\n\\section{S}\nOne line. % old remark\nTwo lines.\n\\end{document}\n")
    e = propose(built, uid(built, "One line"), "One line. % old remark\nThree lines.")
    update(built, repos, "main.tex", b"\\begin{document}\n\\section{S}\nOne line. % NEW remark\nTwo lines.\n\\end{document}\n")
    assert edit(built, e)["status"] == "conflict"


def test_edit_of_a_removed_unit_is_kept(built, repos):
    u = uid(built, PEP)
    e = propose(built, u, NEW)
    update(built, repos, "main.tex", (work(built) / "main.tex").read_bytes().replace(PEP.encode(), b""))
    assert edit(built, e)["status"] == "conflict" and "> " + NEW in note(built, u).read_text()


# ---------------------------------------------------------------- identity

def test_marks_follow_an_edit_and_a_complete_rewrite(built, repos):
    items = "\\begin{itemize}\n\\item Alpha beta gamma.\n\\item Delta epsilon.\n\\end{itemize}"
    update(built, repos, "main.tex", ("\\begin{document}\n\\section{A}\n" + items + "\n\nOther words.\n\\end{document}\n").encode())
    u, other, conn = uid(built, "Alpha"), uid(built, "Other"), db(built)
    for cmd in (SetNote(u, "my note", None), SetFlag(u, "key"), AddLink(u, other, "why")):
        assert execute(conn, cmd, "author", "web").status == "applied"
    ids = {r["id"] for r in current_units(conn)}
    propose(built, u, "Completely different prose without any list sits here now.")
    assert build_paper(built, "MINI").code == 0
    assert {r["id"] for r in current_units(conn)} == ids and uid(built, "Completely different") == u
    text = note(built, u).read_text()
    assert "my note" in text and "flag: key" in text and "→ [[wiki/paragraphs/" + other in text
    # undo brings back the bytes and the ids
    before = git(work(built), "rev-parse", "HEAD^")
    r = build_paper(built, "MINI", undo=True)
    assert r.code == 0, r.lines
    assert git(work(built), "diff", before, "HEAD") == "" and git(repos.remote, "rev-parse", "main") == r.sha
    assert uid(built, "Alpha") == u and {r["id"] for r in current_units(conn)} == ids
    assert conn.execute("SELECT status FROM edits").fetchone()[0] == "reverted" and "my note" in note(built, u).read_text()
    assert "is not a build commit" in build_paper(built, "MINI", undo=True).lines[-1]


# ---------------------------------------------------------------- interruption

class Crash(BaseException):
    pass


def crash(*a, **k):
    raise Crash


@pytest.mark.parametrize("target, name", [("clone", "push"), ("module", "sync_locked"), ("run", "decide")])
def test_interrupted_build_is_finished_by_the_next(built, repos, monkeypatch, target, name):
    u = uid(built, PEP)
    e = propose(built, u, NEW)
    with monkeypatch.context() as m:
        m.setattr({"clone": WorkClone, "module": build_mod, "run": build_mod._Run}[target], name, crash)
        with pytest.raises(Crash):
            build_paper(built, "MINI")
    if name == "sync_locked":
        sync_paper(built, "MINI")                      # a scheduled sync gets in between
        assert uid(built, NEW) == u and edit(built, e)["status"] == "pending"
    r = build_paper(built, "MINI")
    assert r.code == 0 and "finished the interrupted build" in r.lines[0] and commits(built) == 2
    assert edit(built, e)["status"] == "applied" and uid(built, NEW) == u
    assert git(repos.remote, "rev-parse", "main") == git(work(built), "rev-parse", "HEAD") == r.sha
    assert build_paper(built, "MINI").lines == ["nothing to build"]


def test_crash_before_the_commit_leaves_a_clean_clone(built, repos, monkeypatch):
    propose(built, uid(built, PEP), NEW)
    before = state(built, repos)
    with monkeypatch.context() as m:
        m.setattr(WorkClone, "commit", crash)
        with pytest.raises(Crash):
            build_paper(built, "MINI")
    assert state(built, repos) == before


def test_new_edit_after_an_interruption(built, monkeypatch):
    """The commit is finished although its edit was replaced meanwhile; the newer edit becomes a conflict."""
    u = uid(built, PEP)
    e = propose(built, u, NEW)
    with monkeypatch.context() as m:
        m.setattr(WorkClone, "push", crash)
        with pytest.raises(Crash):
            build_paper(built, "MINI")
    later = propose(built, u, "Another \\TODO{cite data} text.")
    assert build_paper(built, "MINI").code == 0
    assert (edit(built, e)["status"], edit(built, later)["status"]) == ("applied", "conflict")


def test_interrupted_undo(built, monkeypatch):
    e = propose(built, uid(built, PEP), NEW)
    build_paper(built, "MINI")
    with monkeypatch.context() as m:
        m.setattr(WorkClone, "push", crash)
        with pytest.raises(Crash):
            build_paper(built, "MINI", undo=True)
    r = build_paper(built, "MINI", undo=True)
    assert r.code == 0 and "finished the interrupted undo" in r.lines[0]
    assert commits(built) == 3 and edit(built, e)["status"] == "reverted" and uid(built, PEP)
