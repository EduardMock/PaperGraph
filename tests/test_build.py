import sys
from pathlib import Path

import pytest

import papergraph.build as build_mod
from papergraph.build import build_paper
from papergraph.cli import main
from papergraph.gitmirror import Mirror
from papergraph.invariants import check_invariants
from papergraph.texparse import parse_tex
from gitutil import git
from roundtrip import CAT, PEP, commits, db, edit, note, propose, report, state, uid, update, with_paper, work

NEW = "Peptides form \\TODO{cite data} clean clusters."


def fragments(source: str, spans: list[tuple[int, int]]) -> list[str]:
    out, pos = [], 0
    for lo, hi in sorted(spans):
        out, pos = [*out, source[pos:lo]], hi
    return [*out, source[pos:]]


# ---------------------------------------------------------------- no-op

def test_no_edits_no_commit(built, repos, capsys):
    before = state(built, repos)
    r = build_paper(built, "MINI")
    assert (r.code, r.sha, r.lines) == (0, None, ["nothing to build"]) and state(built, repos) == before
    assert main(["--config", str(built.root / "config.toml"), "build", "MINI"]) == 0
    assert capsys.readouterr().out == "nothing to build\n"


def test_fragments_and_raws_reassemble_every_file(built):
    root = Path(__file__).parent
    for f in [*(root / "fixtures/mini").glob("*.tex"), *(root.parent / "examples/demo").glob("*.tex")]:
        source = f.read_bytes().decode("utf-8")
        blocks = [b for b in parse_tex(source, f.name, abstract_macro="normalsize" if "mini" in str(f) else None).blocks
                  if b.kind in ("paragraph", "abstract")]
        rest = fragments(source, [(b.span.start, b.span.end) for b in blocks])
        raws = [source[b.span.start:b.span.end] for b in blocks] + [""]
        assert "".join(a + b for a, b in zip(rest, raws)).encode() == f.read_bytes()
    # and from the store: offsets and unit_raw of every file against the work clone
    conn = db(built)
    for file in ("main.tex", "SI.tex"):
        source = (work(built) / file).read_bytes().decode("utf-8")
        units = conn.execute("SELECT u.*, r.raw FROM units u JOIN unit_raw r ON r.unit_id=u.id WHERE file=? ORDER BY start_off",
                             (file,)).fetchall()
        rest = fragments(source, [(u["start_off"], u["end_off"]) for u in units])
        assert units and "".join(a + b for a, b in zip(rest, [u["raw"] for u in units] + [""])) == source


# ---------------------------------------------------------------- confinement

def test_one_edit_changes_only_its_span(built, repos):
    old = (work(built) / "main.tex").read_bytes()
    u = uid(built, PEP)
    e = propose(built, u, NEW)
    r = build_paper(built, "MINI", message="Reworded after review.")
    assert r.code == 0 and r.sha == git(repos.remote, "rev-parse", "main") == git(work(built), "rev-parse", "HEAD")
    assert (work(built) / "main.tex").read_bytes() == old.replace(PEP.encode(), NEW.encode())
    assert git(work(built), "show", "--format=", "--name-only", "HEAD") == "main.tex" and commits(built) == 2
    msg = git(work(built), "log", "-1", "--format=%B")
    assert msg.startswith("papergraph build: 1 units\n\nReworded after review.\n") and msg.endswith(f"PaperGraph-Build: {e}")
    assert f"{u} Conclusion: 5 -> 6 words, cli, author" in msg and "- re-parse: ok" in msg and "latex: skipped" in msg
    row = edit(built, e)
    assert (row["status"], row["commit_sha"]) == ("applied", r.sha)
    conn = db(built)
    assert conn.execute("SELECT origin FROM snapshots ORDER BY id DESC").fetchone()[0] == "build"
    assert check_invariants(conn, built.vault_path("MINI"), Mirror(built.mirror_path("MINI")), built.papers["MINI"],
                            built.state_dir) == []
    assert "in sync" in note(built, u).read_text() and NEW in note(built, u).read_text()


CASES = {
    "crlf": (b"\\begin{document}\r\n\\section{S}\r\nFirst line\r\nof two.\r\n\r\nSecond one.\r\n\\end{document}\r\n",
             "First line", "New first\nline.", b"First line\r\nof two.", b"New first\r\nline."),
    "non-ascii": ("\\begin{document}\n\\section{S}\nÅngström – für 中文.\n\nZweiter Absatz ü.\n\\end{document}\n".encode(),
                  "Zweiter", "Dritter Absatz ß.", "Zweiter Absatz ü.".encode(), "Dritter Absatz ß.".encode()),
    "escaped percent": (b"\\begin{document}\n\\section{S}\nWe keep 50\\% of all. % a comment\n\nNext one.\n\\end{document}\n",
                        "We keep", "We drop 40\\% of all.", b"We keep 50\\% of all.", b"We drop 40\\% of all."),
    "comment line inside": (b"\\begin{document}\n\\section{S}\nOne line.\n% keep me\nTwo lines.\n\nNext one.\n\\end{document}\n",
                            "One line", "One line.\n% keep me\nThree lines.", b"Two lines.", b"Three lines."),
    "no final newline": (b"\\section{S}\nOnly one paragraph here.\n\nThe last one ends.", "The last", "The very last one ends.",
                         b"The last one", b"The very last one"),
    "bom": (b"\xef\xbb\xbf\\begin{document}\n\\section{S}\nFirst one.\n\nSecond one.\n\\end{document}\n", "Second", "Third one.",
            b"Second one.", b"Third one."),
}


@pytest.mark.parametrize("name", CASES)
def test_confinement(built, repos, name):
    source, find, new, a, b = CASES[name]
    update(built, repos, "main.tex", source)
    propose(built, uid(built, find), new)
    r = build_paper(built, "MINI")
    assert r.code == 0, r.lines
    assert (work(built) / "main.tex").read_bytes() == source.replace(a, b)
    assert git(repos.remote, "rev-parse", "main") == r.sha


def test_file_included_twice(built, repos):
    update(built, repos, "part.tex", b"Shared words here.\n")
    main_tex = b"\\begin{document}\n\\section{A}\n\\input{part}\n\n\\section{B}\n\\input{part}\n\nOwn words.\n\\end{document}\n"
    update(built, repos, "main.tex", main_tex)
    propose(built, uid(built, "Shared"), "Other words here.")
    assert build_paper(built, "MINI").code == 0
    assert (work(built) / "part.tex").read_bytes() == b"Other words here.\n"
    assert (work(built) / "main.tex").read_bytes() == main_tex


def test_two_edits_in_one_file_and_only(built):
    a, b = uid(built, PEP), uid(built, CAT)
    ea, eb = propose(built, a, NEW + " It is long."), propose(built, b, "Two states \\TODO{add DOI}.")
    assert build_paper(built, "MINI", only=(b,)).code == 0
    assert (edit(built, ea)["status"], edit(built, eb)["status"]) == ("pending", "applied")
    propose(built, b, "Three states \\TODO{add DOI} appear.")
    assert build_paper(built, "MINI").code == 0
    text = (work(built) / "main.tex").read_text()
    assert "Three states \\TODO{add DOI} appear.\n" in text and NEW + " It is long.\n" in text and commits(built) == 3
    assert "no pending edit for u9999" in build_paper(built, "MINI", only=("u9999",)).lines[-1]


def test_empty_abstract_can_be_written(built):
    u = db(built).execute("SELECT id FROM units WHERE kind='abstract'").fetchone()[0]
    propose(built, u, "We sort seeds by shape.")
    r = build_paper(built, "MINI")
    assert r.code == 0, r.lines
    assert "\\noindent\\normalsize{We sort seeds by shape.}" in (work(built) / "main.tex").read_text()


# ---------------------------------------------------------------- edit gates

GATES = [
    ("Clustering groups", lambda t: t.replace("\\cite{kim2020} ", ""), "anchors: dropped citation kim2020"),
    (PEP, lambda t: t + " See \\ref{sec:pep}.", "anchors: added reference sec:pep"),
    (PEP, lambda t: "Peptides cluster cleanly.", "anchors: dropped project macro \\TODO"),
    ("The distance is", lambda t: t.replace("a + b", "a - b"), "anchors: dropped display equation"),
    (PEP, lambda t: t + " {open", "structure: unbalanced braces"),
    (PEP, lambda t: t + "\n\nMore.", "structure: contains a blank line"),
    (PEP, lambda t: t + "\n\\section{X} y.", "structure: contains a heading command"),
    (PEP, lambda t: t + "\n\\begin{figure}x\\end{figure} y.", "structure: contains a float environment"),
]


@pytest.mark.parametrize("find, change, reason", GATES)
def test_edit_gates_refuse(built, repos, find, change, reason):
    u = uid(built, find)
    before = state(built, repos)
    raw = db(built).execute("SELECT raw FROM unit_raw WHERE unit_id=?", (u,)).fetchone()[0]
    e = propose(built, u, change(raw))
    r = build_paper(built, "MINI")
    assert r.code == 1 and edit(built, e)["status"] == "rejected" and reason in edit(built, e)["reason"]
    after = state(built, repos)
    assert after[:5] == before[:5] and any(reason in x for x in r.lines)
    assert e in report(built).split("## Refused edits")[1]
    text = note(built, u).read_text()            # the refused text stays readable below the source
    assert f"refused {e}" in text and f"The refused text of {e}" in text
    assert "```latex\n" + raw in text


def test_a_refused_edit_does_not_stop_the_others(built):
    bad, good = propose(built, uid(built, CAT), "No macro."), propose(built, uid(built, PEP), NEW)
    r = build_paper(built, "MINI")
    assert r.code == 0 and (edit(built, bad)["status"], edit(built, good)["status"]) == ("rejected", "applied")


def test_allow_anchors(built):
    e = propose(built, uid(built, PEP), "Peptides cluster cleanly \\cite{kim2020}.", allow=True)
    r = build_paper(built, "MINI")
    assert r.code == 0 and edit(built, e)["status"] == "applied"
    assert any("anchors allowed: dropped project macro \\TODO" in x for x in r.lines)
    assert any("anchors allowed: added citation kim2020" in x for x in r.lines)


def test_group_across_units_is_not_broken(built, repos):
    source = b"\\begin{document}\n\\section{S}\n{\\small One text.\n\nTwo text.}\n\nThree.\n\\end{document}\n"
    update(built, repos, "main.tex", source)
    e = propose(built, uid(built, "One"), "One balanced text.")
    assert build_paper(built, "MINI").code == 1 and "neighbours" in edit(built, e)["reason"]
    assert (work(built) / "main.tex").read_bytes() == source


# ---------------------------------------------------------------- tree gates

def refused_and_unchanged(cfg, repos, reason):
    before = state(cfg, repos)
    r = build_paper(cfg, "MINI")
    assert r.code == 1 and reason in r.lines[-1], r.lines
    assert state(cfg, repos) == before and before[1] == ""
    assert reason in report(cfg).split("## Last build")[1]
    return r


def test_failing_build_cmd_rolls_back(built, repos):
    e = propose(built, uid(built, PEP), NEW)
    refused_and_unchanged(with_paper(built, build_cmd=("false",)), repos, "latex: build_cmd exited with 1")
    assert edit(built, e)["status"] == "pending"
    refused_and_unchanged(with_paper(built, build_cmd=("no-such-program",)), repos, "latex: build_cmd did not start")
    refused_and_unchanged(with_paper(built, build_cmd=("sleep", "30"), build_timeout=1), repos, "ran longer than 1 s")
    assert build_paper(built, "MINI").code == 0


FAKE_TEX = """import pathlib, re
t = pathlib.Path("main.tex").read_text()
log = "".join("LaTeX Warning: Reference `%s' on page 1 unde\\nfined on input line 3.\\n" % k for k in re.findall(r"\\\\pageref{(.*?)}", t))
pathlib.Path("main.log").write_text(log + "Output written on main.pdf (%d pages, 1 bytes).\\n" % (1 + t.count("long")))
open(%r, "a").write("run\\n")
"""


def test_latex_gate_compares_with_the_baseline(built, repos):
    script, runs = built.root / "fake.py", built.root / "runs"
    script.write_text(FAKE_TEX.replace("%r", repr(str(runs))))
    c = with_paper(built, build_cmd=(sys.executable, str(script)))
    propose(c, uid(c, PEP), NEW + " It is long \\pageref{sec:pep}.", allow=True)
    refused_and_unchanged(c, repos, "latex: 1 undefined references and citations, 0 before")
    assert runs.read_text().count("run") == 2          # the new tree and the base
    propose(c, uid(c, PEP), NEW + " It is long.")
    r = build_paper(c, "MINI")
    assert r.code == 0 and "latex: ok, 0 undefined (0 before), 2 pages (1 before)" in r.lines
    assert runs.read_text().count("run") == 3          # the baseline is stored
    assert db(c).execute("SELECT pages FROM build_baselines WHERE sha=?", (r.sha,)).fetchone()[0] == 2


def test_new_lint_finding_rolls_back(built, repos):
    propose(built, uid(built, PEP), "Peptides cluster cluster cleanly \\TODO{cite data}.")
    refused_and_unchanged(built, repos, "lint: new findings: word-repeated at main.tex")


def test_reparse_gate_and_identity_gate(built, repos, monkeypatch):
    # past the edit gates, the tree gates still see a text that becomes two units ...
    monkeypatch.setattr(build_mod, "check_structure", lambda *a: [])
    propose(built, uid(built, PEP), NEW + "\n\nA second paragraph.")
    refused_and_unchanged(built, repos, "re-parse: the blocks of main.tex changed")
    # ... or a new text that another unit already has, which would swap the two ids
    update(built, repos, "main.tex", b"\\begin{document}\n\\section{S}\nThe first text.\n\nThe second text.\n\\end{document}\n")
    propose(built, uid(built, "first"), "The second text.")
    refused_and_unchanged(built, repos, "identity:")


def test_git_filters_are_caught(built, repos):
    propose(built, uid(built, PEP), NEW)
    (work(built) / ".git/info/attributes").write_text("*.tex ident\n")
    assert build_paper(built, "MINI").code == 0        # nothing for the filter to change
    update(built, repos, "main.tex", b"\\begin{document}\n\\section{S}\nOne $Id$ text.\n\nPlain text.\n\\end{document}\n")
    propose(built, uid(built, "Plain"), "Simple text.")
    before = state(built, repos)
    r = build_paper(built, "MINI")
    assert r.code == 1 and "differs from its commit" in r.lines[-1] and state(built, repos) == before


def test_failed_push_takes_the_commit_back(built, repos):
    hook = repos.remote / "hooks/pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    propose(built, uid(built, PEP), NEW)
    refused_and_unchanged(built, repos, "push to the hub failed")
    hook.unlink()
    assert build_paper(built, "MINI").code == 0 and commits(built) == 2


def test_dry_run_changes_nothing(built, repos):
    propose(built, uid(built, PEP), NEW)
    bad = propose(built, uid(built, CAT), "No macro.")
    before = state(built, repos)
    r = build_paper(built, "MINI", dry_run=True)
    assert r.code == 0 and state(built, repos) == before and edit(built, bad)["status"] == "pending"
    assert f"+{NEW}" in r.lines and f"-{PEP}" in r.lines and any("dropped project macro" in x for x in r.lines)
