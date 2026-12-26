import json
import os
from pathlib import Path

import pytest

from papergraph.build import Refused, build_paper
from papergraph.cli import main
from papergraph.commands import AddLink, SetFlag, SetNote, execute
from papergraph.dependencies import rendering_states
from papergraph import prepare
from papergraph.prepare import map_path, plan_file, prepare_paper, regions, report_lines
from papergraph.store import ReassignmentNeeded, current_units, unit_raw
from papergraph.sync import sync_paper
from papergraph.texparse import parse_tex
from gitutil import git
from roundtrip import db, edit, propose, uid, update, with_paper, work
from test_state import accept

DRAFT = (Path(__file__).parent / "fixtures/prepare/draft.tex").read_text(encoding="utf-8")
M = "% --- paragraph ---\n"


def plan(source: str):
    return plan_file(parse_tex(source, "main.tex"))


def raws(doc) -> list[str]:
    return [doc.lex.source[b.span.start:b.span.end] for b in doc.blocks]


def test_each_marker_gets_one_block():
    p = plan(DRAFT)
    before, after = raws(p.before), raws(p.after)
    assert not p.problems and len(before) == 3 and len(after) == 5
    assert after[0] == before[0] and after[0].count("itemize") == 4 and "eq:g" in after[0]   # around an equation: one
    assert after[4] == before[2]
    assert [t.count("\\item ") for t in after[1:4]] == [2, 2, 2]
    assert all(t.startswith("\\begin{itemize}") and t.endswith("\\end{itemize}") and M[:-1] not in t for t in after[1:4])
    words = lambda t: t.replace("\\begin{itemize}", "").replace("\\end{itemize}", "").split()
    assert words(p.before.lex.masked) == words(p.after.lex.masked)   # nothing but the list commands
    assert plan(p.after.lex.source).edits == []                      # a prepared draft needs nothing


def test_job_line_stays_with_its_marker():
    job = M + "  % job: core claim\n"
    p = plan("\\section{A}\n\\begin{itemize}\n  " + job + "  \\item a\n  " + job + "  % a note\n  \\item b\n\\end{itemize}\n\n"
             + job + "\\begin{itemize}\n  \\item c\n\\end{itemize}\n")
    new, head = p.after.lex.source, M + "% job: core claim\n\\begin{itemize}\n"
    assert not p.problems and len(p.after.blocks) == 3
    assert new.count(head) == 2 and "\n\n" + head + "  % a note\n  \\item b" in new
    assert new.endswith(job + "\\begin{itemize}\n  \\item c\n\\end{itemize}\n")   # outside a list: as it was


def test_marker_directly_after_other_text():
    lists = "\\begin{itemize}\n\\item %s\n\\end{itemize}\n"
    p = plan("\\section{A}\n" + M + lists % "a" + M + lists % "b" + "\\begin{itemize}[nosep]\n" + M + "\\item c\n" + M + "\\item d\n\\end{itemize}\n")
    assert not p.problems and len(p.after.blocks) == 4
    assert raws(p.after)[3].startswith("\\begin{itemize}[nosep]")


@pytest.mark.parametrize("body, reason", [
    ("\\begin{enumerate}\n" + M + "\\item a\n" + M + "\\item b\n\\end{enumerate}\n", "inside enumerate"),
    ("\\begin{itemize}\n\\item a\n\\begin{itemize}\n" + M + "\\item b\n\\end{itemize}\n\\end{itemize}\n", "inside itemize > itemize"),
    ("\\begin{itemize}\n" + M + "\\item a\n" + M + "\\end{itemize}\n", "no \\item follows"),
    ("\\begin{itemize}\n\\small\n" + M + "\\item a\n\\end{itemize}\n", "other text stands between"),
    ("\\begin{itemize}\n\\item a\n" + M + "\\item b\n\\end{itemize}\n", "before the first marker"),
    (M + "\\begin{itemize}\n\\item a\n\n\\item b\n\\end{itemize}\n", "owns 2 blocks"),
    (M + "\\begin{itemize}\n\\item a\n\\end{itemize}\n\n\\begin{itemize}\n\\item \\textbf{Claim:} b\n\\end{itemize}\n",
     "owns 2 blocks, not one (others at line 7)"),   # the label decides nothing
    (M + "\n\\section{B}\nText.\n", "owns 0 blocks"),
    ("\\begin{description}\n" + M + "\\item[x] a\n" + M + "\\item[y] b\n\\end{description}\n", "inside description"),
    ("\\begin{itemize}\n" + M + "\\item one {\n" + M + "\\item two}\n\\end{itemize}\n", "inside a brace group"),
    ("\\textbf{\\begin{itemize}\n" + M + "\\item a\n" + M + "\\item b\n\\end{itemize}}\n", "inside a brace group"),
    ("\\textbf{one\n" + M + "two}\n", "inside a brace group"),
    ("\\begin{itemize}\n" + M + "\\item one }\n" + M + "\\item two\n\\end{itemize}\n", "opens or closes a group"),
    ("\\begin{itemize}\n\\item loose\n\\end{itemize}\n\n" + M + "Text.\n", "before the first marker"),
    ("\\begin{figure}\n\\begin{itemize}\n\\item loose\n\\end{itemize}\n\\end{figure}\n" + M + "Text.\n", "before the first marker"),
    ("\\begin{itemize}\n\\begingroup\n" + M + "\\item a\n" + M + "\\item b\n\\endgroup\n\\end{itemize}\n", "brace group that is still open"),
    ("\\begin{itemize}\n" + M + "\\item a\\bgroup\n" + M + "\\item b\\egroup\n\\end{itemize}\n", "brace group that is still open"),
    (M + "\\begin{figure}\n\\begin{itemize}\n\\item a\n\\end{itemize}\n\\end{figure}\nProse.\n", "follows the marker at line 2, but is not in"),
])
def test_ambiguous(body, reason):
    p = plan("\\section{A}\n" + body)
    assert any(reason in what for _, what in p.problems), p.problems


def test_group_open_before_the_section():
    """A cut inside a group that opened anywhere in the body, also around the whole section, is refused."""
    lists = "\\section{A}\n\\begin{itemize}\n" + M + "\\item a\n" + M + "\\item b\n\\end{itemize}\n"
    for opened, closed in (("{\n\n", "\n\n}\n"), ("\\begingroup\n\n", "\n\n\\endgroup\n")):
        assert any("still open" in what for _, what in plan(DOC % (opened + lists + closed)).problems)
        assert not plan(DOC % (opened + closed + lists)).problems


def test_report_names_what_is_no_paragraph():
    p = plan("\\section{A}\n" + M + "\\begin{itemize}\n\\item a\n\\end{itemize}\n\n% only\n% notes\n\n"
             "\\IfFileExists{sections/x}{\\input{sections/x}}{}\n\n\\section{B}\n\\newcommand{\\x}{y}\n")
    out = report_lines([p], {})
    assert not p.problems and [x for x in out if "no unit" in x or "unit without" in x] == [
        "| main.tex:7 | comment only, no unit |", "| main.tex:10 | include only, no unit |",
        "| main.tex:13 | unit without marker and bullets: `\\newcommand{\\x}{y}` |"]


def ids(cfg) -> dict[str, str]:
    return {r["id"]: unit_raw(db(cfg), r["id"]) for r in current_units(db(cfg), "paragraph")}


def publish(cfg, message: str) -> None:
    git(work(cfg), "commit", "-qam", message)
    git(work(cfg), "push", "-q", "origin", "main")
    sync_paper(cfg, "MINI")


@pytest.mark.parametrize("crlf", [False, True])
def test_prepare_convert_and_undo(built, repos, crlf):
    source = (DRAFT.replace("\n", "\r\n") if crlf else DRAFT).encode("utf-8")
    update(built, repos, "main.tex", source)
    tex = work(built) / "main.tex"
    original = ids(built)
    code, lines = prepare_paper(built, "MINI")
    prepared = tex.read_bytes()
    assert code == 0 and prepared != source and (b"\n" in prepared.replace(b"\r\n", b"")) is not crlf
    publish(built, "prepare")
    assert set(original) < set(ids(built)) and len(ids(built)) == len(original) + 2   # the list lives on in its first group
    assert "4 of 4 markers have their unit" in prepare_paper(built, "MINI")[1][-1]

    markers = json.loads(map_path(built, "MINI").read_text(encoding="utf-8"))["markers"]
    for k in markers:   # the spans are bytes, also behind non-ASCII text
        assert unit_raw(db(built), k["unit"]).encode("utf-8") == prepared[slice(*k["after"])]
    assert original[markers[1]["unit"]].count("\\item") == 6
    assert source[slice(*markers[2]["before"])].startswith(b"\\item In early spring")

    # one group becomes prose, and the lists around an equation become prose around the same equation
    group, theory = markers[2]["unit"], markers[0]["unit"]
    assert group == uid(built, "In early spring")
    equation = "\\begin{equation}\n  G(t) = a + b \\, S(t) ,\n  \\label{eq:g}\n\\end{equation}"
    propose(built, group, "In early spring the colour is 30~\\% too pale.")
    propose(built, theory, f"One function sets the colour,\n{equation}\nwhere $S(t)$ is the shade of one tree.")
    r = build_paper(built, "MINI")
    assert r.code == 0, r.lines
    assert unit_raw(db(built), group).startswith("In early spring") and "One function" in unit_raw(db(built), theory)
    changed = tex.read_bytes()
    for k in (markers[1], markers[3]):
        assert prepared[slice(*k["after"])] in changed
    with pytest.raises(Refused, match="changed since the preparation"):
        prepare_paper(built, "MINI", undo=True)

    bad = propose(built, theory, f"One function sets the colour,\n{equation.replace('a + b', 'a - b')}\nof one tree.")
    build_paper(built, "MINI")
    assert "dropped display equation" in edit(built, bad)["reason"]
    assert build_paper(built, "MINI", undo=True).code == 0 and tex.read_bytes() == prepared
    prepare_paper(built, "MINI", undo=True)
    assert tex.read_bytes() == source and not map_path(built, "MINI").exists()
    publish(built, "undo the preparation")
    assert ids(built) == original


def test_stops_and_report_only_write_nothing(built, repos, capsys):
    cli = ["--config", str(built.root / "config.toml"), "prepare", "MINI"]
    update(built, repos, "main.tex", DRAFT.encode("utf-8"))
    assert main([*cli, "--report-only"]) == 0
    out = capsys.readouterr().out
    assert "4 markers, 9 bullets, 9 of them in the paragraph of a marker" in out
    line = DRAFT[:DRAFT.index("\\item \\textbf{Claim")].count("\n") + 1
    assert f"| main.tex:{line} | 4 | 2 | Claim that closes the garden walk. |" in out
    assert git(work(built), "status", "--porcelain") == "" and not map_path(built, "MINI").exists()

    update(built, repos, "main.tex", DRAFT.replace("itemize", "enumerate").encode("utf-8"))
    assert main(cli) == 1 and "only an outermost itemize can be split" in capsys.readouterr().out
    assert git(work(built), "status", "--porcelain") == "" and not map_path(built, "MINI").exists()
    assert main([*cli, "--undo"]) == 1 and "no preparation is recorded" in capsys.readouterr().err


def test_dirty_clone_is_refused(built, repos):
    update(built, repos, "main.tex", DRAFT.encode("utf-8"))
    (work(built) / "stray.txt").write_text("x")
    with pytest.raises(Refused, match="uncommitted or untracked"):
        prepare_paper(built, "MINI")


def test_escaped_braces_nested_items_and_verbatim():
    body = ("\\begin{itemize}\n" + M + "\\item a \\{ \\verb|{| % {\n  \\begin{itemize}\n  \\item a1\n  \\item a2\n  \\end{itemize}\n"
            + M + "\\item b\n\\begin{verbatim}\n" + M + "\\item no bullet {\n\\end{verbatim}\n\\end{itemize}\n")
    p = plan("\\section{A}\n" + body)
    after = raws(p.after)
    assert not p.problems and len(after) == 2 and [r.bullets for r in regions(p.after) if r.marker] == [3, 1]
    assert "\\item a2" in after[0] and "\\begin{verbatim}\n" + M + "\\item no bullet {" in after[1]


LIST = "\\begin{itemize}\n%" + M + "  \\item %s\n%" + M + "  \\item %s\n\\end{itemize}\n"
PLAIN = "\\begin{itemize}\n  \\item %s\n\\end{itemize}\n"
DOC = "\\documentclass{article}\n\\begin{document}\n\\section{A}\n%s\\end{document}\n"


def markers(cfg) -> list[dict]:
    return json.loads(map_path(cfg, "MINI").read_text(encoding="utf-8"))["markers"]


def test_included_file_that_starts_with_a_list(built, repos):
    text = (LIST % ("Alpha one.", "Beta two.\n  \\item Beta three.")).encode()
    update(built, repos, "sections/a.tex", text)
    update(built, repos, "main.tex", (DOC % "\\input{sections/a}\n").encode())
    out = prepare_paper(built, "MINI")[1]
    assert "2 markers, 3 bullets, 3 of them in the paragraph of a marker, 0 outside of one" in out
    assert [x.split("|")[3].strip() for x in out if "sections/a.tex:" in x and "bytes" not in x][:2] == ["1", "2"]
    publish(built, "prepare")
    prepare_paper(built, "MINI")
    new = (work(built) / "sections/a.tex").read_bytes()
    assert [(new[slice(*k["after"])].count(b"\\item"), text[slice(*k["before"])].split()[1]) for k in markers(built)] \
        == [(1, b"Alpha"), (2, b"Beta")]
    assert "Alpha" in unit_raw(db(built), markers(built)[0]["unit"])
    prepare_paper(built, "MINI", undo=True)
    assert (work(built) / "sections/a.tex").read_bytes() == text


@pytest.mark.parametrize("body", [
    LIST % ("Alpha one.", "Beta two.") + "\n" + PLAIN % "Alpha one.",
    PLAIN % "Alpha one." + "\n" + LIST % ("Alpha one.", "Beta two."),
    LIST % ("Beta two.", "Alpha one.") + "\n" + PLAIN % "Alpha one.",   # the second group equals the paragraph after it
    LIST % ("Alpha one.", "Alpha one.") + "\n" + LIST % ("Alpha one.", "Beta two."),
])
def test_repeated_text_keeps_every_id(built, repos, body):
    """The first group of a split list keeps its id, and no other paragraph takes or loses one, on both ways."""
    source = (DOC % ("\n" + body.replace(PLAIN % "Alpha one.", M + PLAIN % "Alpha one."))).encode()
    update(built, repos, "main.tex", source)
    order = lambda: [r["id"] for r in current_units(db(built), "paragraph") if r["file"] == "main.tex"]
    first, second = original = order()
    prepare_paper(built, "MINI")
    publish(built, "prepare")
    after = order()
    at = 1 if body.startswith(PLAIN % "Alpha one.") else 2   # groups of the first list
    assert after[0] == first and after[at] == second and len(set(after)) == len(after) == body.count("\\item")
    assert not [x for x in prepare_paper(built, "MINI")[1] if "warning" in x]
    prepare_paper(built, "MINI", undo=True)
    publish(built, "undo the preparation")
    assert order() == original and (work(built) / "main.tex").read_bytes() == source


def waiting(cfg) -> list[str]:
    return [r[0] for r in db(cfg).execute("SELECT file FROM prepared_files ORDER BY file")]


def test_hints_go_with_their_preparation(built, repos):
    update(built, repos, "main.tex", DRAFT.encode("utf-8"))
    conn = db(built)
    conn.execute("INSERT INTO identity_hints(text_hash, kind, unit_id) VALUES('other', 'paragraph', ?)", (uid(built, "In early"),))
    conn.commit()
    prepare_paper(built, "MINI")
    hints = lambda: [r[0] for r in db(built).execute("SELECT text_hash FROM identity_hints")]
    assert waiting(built) == ["main.tex"] and hints() == ["other"]
    update(built, repos, "other.tex", b"nothing\n")   # a sync that does not bring the prepared file
    assert waiting(built) == ["main.tex"]
    prepare_paper(built, "MINI", undo=True)
    assert waiting(built) == [] and hints() == ["other"] and git(work(built), "status", "--porcelain") == ""


def test_moved_id_is_reported(built, repos):
    update(built, repos, "main.tex", DRAFT.encode("utf-8"))
    prepare_paper(built, "MINI")
    conn = db(built)
    conn.execute("DELETE FROM prepared_files")   # as a restored older copy of the store has it
    conn.commit()
    publish(built, "prepare")
    assert any("was to stay" in x for x in prepare_paper(built, "MINI")[1])


def change_map(cfg, change) -> None:
    mapping = json.loads(map_path(cfg, "MINI").read_text(encoding="utf-8"))
    change(mapping)
    map_path(cfg, "MINI").write_text(json.dumps(mapping), encoding="utf-8")


def test_undo_only_where_the_preparation_was_made(built, repos):
    update(built, repos, "main.tex", DRAFT.encode("utf-8"))
    prepare_paper(built, "MINI")
    tex, path = work(built) / "main.tex", map_path(built, "MINI")
    prepared = tex.read_bytes()
    publish(built, "prepare")
    git(repos.source, "pull", "-q", "--ff-only", "origin", "main")
    git(work(built), "branch", "other")
    git(work(built), "push", "-q", "origin", "other")
    recorded = path.read_text(encoding="utf-8")
    assert json.loads(recorded)["base"] == git(work(built), "rev-parse", "HEAD~1")

    def refused(cfg, reason):
        with pytest.raises(Refused, match=reason):
            prepare_paper(cfg, "MINI", undo=True)
        assert tex.read_bytes() == (repos.source / "main.tex").read_bytes() == prepared and path.exists()
        path.write_text(recorded, encoding="utf-8")
    refused(with_paper(built, work_clone=None), "no work_clone")
    refused(with_paper(built, work_clone=repos.source), "belongs to clone")
    git(work(built), "checkout", "-q", "other")
    refused(built, "is on other")
    refused(with_paper(built, branch="other"), "belongs to branch main, not other")
    git(work(built), "checkout", "-q", "main")
    change_map(built, lambda m: m.update(paper="ELSE"))
    refused(built, "belongs to paper ELSE")
    change_map(built, lambda m: m.update(base="0" * 40))
    refused(built, "not in the history")
    for bad in (str(tex), "../source/main.tex", "sections/../main.tex"):
        change_map(built, lambda m: m["files"].update({bad: m["files"].pop("main.tex")}))
        refused(built, "no plain path")
    git(work(built), "commit", "-q", "--allow-empty", "-m", "local")
    refused(built, "but the hub at")
    git(work(built), "reset", "-q", "--hard", "HEAD~1")
    tex.unlink()
    tex.symlink_to(repos.source / "main.tex")
    refused(built, "symbolic link")
    tex.unlink()
    git(work(built), "checkout", "-q", "main.tex")
    prepare_paper(built, "MINI", undo=True)
    assert tex.read_text(encoding="utf-8") == DRAFT and (repos.source / "main.tex").read_bytes() == prepared


def test_diverged_clone_or_store_is_refused_before_the_first_write(built, repos):
    update(built, repos, "main.tex", DRAFT.encode("utf-8"))

    def refused(reason):
        with pytest.raises(Refused, match=reason):
            prepare_paper(built, "MINI")
        assert git(work(built), "status", "--porcelain") == "" and not map_path(built, "MINI").exists() and not waiting(built)
    git(work(built), "commit", "-q", "--allow-empty", "-m", "local")
    refused("but the hub at")
    git(work(built), "push", "-q", "origin", "main")
    refused("but the work clone at")
    sync_paper(built, "MINI")
    assert prepare_paper(built, "MINI")[0] == 0
    publish(built, "prepare")
    git(work(built), "commit", "-q", "--allow-empty", "-m", "local")   # a second run writes no file: still possible
    assert "4 of 4 markers have their unit" in prepare_paper(built, "MINI")[1][-1]


def test_undo_leaves_other_files_and_stops_at_later_changes(built, repos):
    source = (DOC % ("\n" + LIST % ("Alpha one.\n    \\begin{itemize}\n    \\item Inner.\n    \\end{itemize}", "Beta – two."))
              ).replace("\n", "\r\n").rstrip().encode("utf-8")   # CRLF, no line end at the end, a nested list
    update(built, repos, "main.tex", source)
    tex, si = work(built) / "main.tex", work(built) / "SI.tex"
    tex.chmod(0o664)
    prepare_paper(built, "MINI")
    prepared = tex.read_bytes()
    assert not prepared.endswith(b"\n") and tex.stat().st_mode & 0o777 == 0o664
    si.write_bytes(si.read_bytes() + b"% changed\n")
    changed = si.read_bytes()
    tex.write_bytes(prepared + b"% later")
    with pytest.raises(Refused, match="changed since the preparation"):
        prepare_paper(built, "MINI", undo=True)
    assert tex.read_bytes() == prepared + b"% later" and map_path(built, "MINI").exists()
    assert "(the file changed since)" in "".join(prepare_paper(built, "MINI")[1])
    tex.write_bytes(prepared)
    prepare_paper(built, "MINI", undo=True)
    assert tex.read_bytes() == source and si.read_bytes() == changed
    assert not [p for p in work(built).iterdir() if ".pg-" in p.name]


def test_interrupted_write_can_be_undone(built, repos, monkeypatch):
    update(built, repos, "sections/a.tex", (LIST % ("Alpha one.", "Beta two.")).encode())
    update(built, repos, "main.tex", (DOC % ("\n" + LIST % ("Gamma.", "Delta.") + "\n\\input{sections/a}\n")).encode())
    real, calls = prepare._replace, []

    def fail(*args):
        calls.append(args)
        if len(calls) == 2:
            raise OSError("disk full")
        real(*args)
    monkeypatch.setattr(prepare, "_replace", fail)
    with pytest.raises(OSError):
        prepare_paper(built, "MINI")
    assert git(work(built), "status", "--porcelain") != ""
    prepare_paper(built, "MINI", undo=True)
    assert git(work(built), "status", "--porcelain") == "" and not waiting(built)


# ---------------------------------------------------------------- somebody saves during the write

LATER = b"\\documentclass{article}\n\\begin{document}\n\\section{A}\nSaved by the author.\n\\end{document}\n"


def save_during_the_write(monkeypatch, path: Path, when: str) -> None:
    """The author's editor saves LATER to `path` before it is moved aside, after that, or through an open handle."""
    real_copy, real_link, done = prepare.shutil.copymode, prepare.os.link, []

    def copymode(src, dst):
        real_copy(src, dst)
        if when == "before" and Path(src) == path and not done:
            done.append(path.write_bytes(LATER))

    def link(src, dst):
        if when == "between" and Path(dst) == path and not done:
            done.append(path.write_bytes(LATER))
        real_link(src, dst)
        if when == "handle" and Path(dst) == path and not done:
            done.append(next(path.parent.glob(".pg-old-*")).write_bytes(LATER))
    monkeypatch.setattr(prepare.shutil, "copymode", copymode)
    monkeypatch.setattr(prepare.os, "link", link)


@pytest.mark.parametrize("undo", [False, True])
@pytest.mark.parametrize("when", ["before", "between", "handle"])
def test_a_save_during_the_write_is_kept(built, repos, monkeypatch, when, undo):
    first = (LIST % ("Alpha one.", "Beta two.")).encode()
    update(built, repos, "sections/a.tex", first)
    update(built, repos, "main.tex", (DOC % ("\n" + LIST % ("Gamma.", "Delta.") + "\n\\input{sections/a}\n")).encode())
    a, tex = work(built) / "sections/a.tex", work(built) / "main.tex"
    if undo:
        prepare_paper(built, "MINI")
    was = {p: p.read_bytes() for p in (a, tex)}
    last = [p for p in map(lambda f: work(built) / f, json.loads(map_path(built, "MINI").read_text())["files"])][-1] if undo else a
    save_during_the_write(monkeypatch, last, when)
    with pytest.raises(Refused, match="saved by another program"):
        prepare_paper(built, "MINI", undo=undo)
    assert last.read_bytes() == LATER and all(p.read_bytes() == was[p] for p in was if p != last)
    assert not list(work(built).rglob(".pg-*")) and map_path(built, "MINI").exists() is undo and bool(waiting(built)) is undo
    monkeypatch.undo()
    last.write_bytes(was[last])
    if not undo:
        assert prepare_paper(built, "MINI")[0] == 0
    prepare_paper(built, "MINI", undo=True)
    assert a.read_bytes() == first and git(work(built), "status", "--porcelain") == ""


@pytest.mark.parametrize("moment", ["moved", "linked"])
def test_a_killed_run_is_cleaned_by_the_next_one(built, repos, moment):
    update(built, repos, "main.tex", (DOC % ("\n" + LIST % ("Gamma.", "Delta."))).encode())
    source, stray = (work(built) / "main.tex").read_bytes(), work(built) / ".pg-old-mine"
    if not (child := os.fork()):   # no handler of the killed process runs
        real = os.link
        try:
            prepare.os.link = lambda *a: (real(*a) if moment == "linked" else None, os._exit(9))
            prepare_paper(built, "MINI")
        finally:
            os._exit(1)
    assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 9
    assert (work(built) / "main.tex").exists() is (moment == "linked") and len(list(work(built).glob(".pg-*"))) == 2
    stray.write_text("not named by the mapping")
    prepare_paper(built, "MINI", undo=True)
    assert (work(built) / "main.tex").read_bytes() == source and list(work(built).glob(".pg-*")) == [stray]
    assert not waiting(built)


# ---------------------------------------------------------------- the ids and acceptances of a split

def accepted(cfg) -> dict[str, str]:
    return {u: s["accepted"] for u, s in rendering_states(db(cfg)).items() if s["accepted"] != "no"}


@pytest.mark.parametrize("group", ["Alpha one.", "Beta two."])
def test_every_part_is_split_after_a_sync_in_between(built, repos, group):
    """Also two parts with the same text; the sync of another file leaves the preparation waiting."""
    update(built, repos, "main.tex", (DOC % ("\n" + LIST % ("Alpha one.", group) + "\n" + M + PLAIN % "Alpha one.")).encode())
    order = lambda: [r["id"] for r in current_units(db(built), "paragraph") if r["file"] == "main.tex"]
    whole, last = order()
    assert accept(built, whole, "- A\n- B")[0] == accept(built, last, "- A")[0] == "applied"
    prepare_paper(built, "MINI")
    update(built, repos, "other.tex", b"nothing\n")
    assert waiting(built) == ["main.tex"] and accepted(built) == {whole: "yes", last: "yes"}
    publish(built, "prepare")
    first, second, third = order()
    assert (first, third) == (whole, last) and not waiting(built)
    assert accepted(built) == {whole: "split", second: "split", last: "yes"}
    # accepted as the first part only: the whole list, back again, is not what was accepted
    assert accept(built, whole, "- A")[0] == "applied" and accepted(built)[whole] == "yes"
    prepare_paper(built, "MINI", undo=True)
    publish(built, "undo")
    assert order() == [whole, last] and accepted(built) == {whole: "split", last: "yes"}


def test_a_changed_part_stops_before_any_id(built, repos, capsys):
    update(built, repos, "main.tex", (DOC % ("\n" + LIST % ("Alpha one.", "Beta two.") + "\n" + M + PLAIN % "Beta two.")).encode())
    whole, last = (uid(built, "Alpha one."), current_units(db(built), "paragraph")[-1]["id"])
    accept(built, whole, "- A\n- B")
    accept(built, last, "- B")
    before = [tuple(r) for r in db(built).execute("SELECT id, text_hash, start_off FROM units ORDER BY id")]
    prepare_paper(built, "MINI")
    tex = work(built) / "main.tex"
    tex.write_text(tex.read_text().replace("Beta two.", "Beta 2.", 1))
    with pytest.raises(ReassignmentNeeded, match="reassignment needed: main.tex"):
        publish(built, "prepare and edit")
    assert [tuple(r) for r in db(built).execute("SELECT id, text_hash, start_off FROM units ORDER BY id")] == before
    cli = ["--config", str(built.root / "config.toml")]
    assert main([*cli, "sync", "--paper", "MINI"]) == 1 and "reassignment needed" in "".join(capsys.readouterr())
    assert main([*cli, "prepare", "MINI", "--reassign"]) == 0
    sync_paper(built, "MINI")
    new = [r["id"] for r in current_units(db(built), "paragraph") if r["file"] == "main.tex"]
    assert len(new) == 3 and not waiting(built) and accepted(built).get(new[2]) == "yes" and new[2] == last
    assert [accepted(built).get(u) for u in new[:2]] == ["split", "split"]
    assert main([*cli, "prepare", "MINI", "--reassign"]) == 1 and "no prepared file waits" in capsys.readouterr().err


@pytest.mark.parametrize("change", ["first goes", "second goes", "moved"])
def test_equal_texts_pass_no_acceptance(built, repos, change):
    one, two, other = M + PLAIN % "Alpha one.", M + PLAIN % "Alpha one.", M + PLAIN % "Other."
    text = lambda *parts: (DOC % ("\n" + "\n".join(parts))).encode()
    update(built, repos, "main.tex", text(one, other, two))
    order = lambda: [r["id"] for r in current_units(db(built), "paragraph") if r["file"] == "main.tex"]
    first, middle, second = order()
    accept(built, first, "- the first A")
    accept(built, middle, "- other")
    update(built, repos, "main.tex", {"first goes": text(other, two), "second goes": text(one, other), "moved": text(other, one, two)}[change])
    assert accepted(built).pop(middle) == "yes"
    assert "yes" not in {k: v for k, v in accepted(built).items() if k != middle}.values()


def test_report_lists_what_the_first_group_takes_over(built, repos):
    update(built, repos, "main.tex", DRAFT.encode("utf-8"))
    whole, theory = uid(built, "In early spring"), uid(built, "The colour depends")
    conn = db(built)
    for cmd in (SetNote(whole, "Check | the reeds.", None), SetFlag(whole, "weak"), AddLink(theory, whole, "See the limit"),
                SetNote(theory, "Stays with its paragraph.", None)):
        assert execute(conn, cmd, "author", "cli").status == "applied"
    for report_only in (True, False):
        text = "\n".join(prepare_paper(built, "MINI", report_only=report_only)[1])
        assert "needs a look by the author" in text and "Stays with" not in text
        for row in (f"| {whole} | note | Check \\| the reeds. |", f"| {whole} | flag | weak |",
                    f"| {whole} | link from | {theory} See the limit |"):
            assert row in text, text


def test_six_markers_convert_and_undo(built, repos):
    source = (Path(__file__).parent / "fixtures/prepare/six.tex").read_bytes()
    update(built, repos, "main.tex", source)
    tex, original = work(built) / "main.tex", ids(built)
    code, lines = prepare_paper(built, "MINI")
    assert code == 0 and "7 markers, 15 bullets, 15 of them in the paragraph of a marker, 0 outside of one" in lines
    prepared = tex.read_bytes()
    publish(built, "prepare")
    assert len(ids(built)) == len(original) + 5
    assert "7 of 7 markers have their unit" in prepare_paper(built, "MINI")[1][-1]
    theory, first, low = (k["unit"] for k in markers(built)[:3])
    assert first in original and original[first].count("\\item") == 12

    equation = "\\begin{equation}\n  G(t) = a + b \\, S(t) ,\n  \\label{eq:g}\n\\end{equation}"
    propose(built, low, "In early spring, the visited ponds alone look about 30~\\% too pale.")
    propose(built, theory, f"One function sets the colour,\n{equation}\nwhere $S(t)$ is the shade of one tree.")
    r = build_paper(built, "MINI")
    assert r.code == 0 and "identity: ok, every unit keeps its id" in r.lines, r.lines
    changed = tex.read_bytes()
    for k in (markers(built)[1], *markers(built)[3:]):   # the other groups are untouched
        assert prepared[slice(*k["after"])] in changed
    assert "visited ponds alone look" in unit_raw(db(built), low)
    assert build_paper(built, "MINI", undo=True).code == 0 and tex.read_bytes() == prepared
    prepare_paper(built, "MINI", undo=True)
    assert tex.read_bytes() == source
    publish(built, "undo the preparation")
    assert ids(built) == original
