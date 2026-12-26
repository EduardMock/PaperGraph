"""The evidence of a unit: number macros of the preamble, captions, equations and the sheets of its sections."""
import os
import re

import pytest

from papergraph.cli import main
from papergraph.dependencies import macro_definitions, rendering_state, rendering_states, unit_dependencies
from papergraph.store import current_units, unit_raw
from papergraph.sync import sync_paper
from roundtrip import db, note, propose, report, uid, update
from test_state import accept, render_all, run, source
from papergraph.commands import SetBullets

NUMBERS = """\\ifdefined\\nLoaded\\expandafter\\endinput\\fi   % read once
\\newcommand{\\nLoaded}{}
\\newcommand{\\nFrames}{30\\,720}%   store/a.csv
\\newcommand{\\nPairs}{512}  % store/b.csv
\\def\\nBase{6}
\\providecommand\\nTau{\\nBase\\,ps}
"""
PAPER = """\\documentclass{article}
\\input{numbers/a}
\\newcommand{\\strong}[1]{\\textbf{#1}}
\\begin{document}
\\section{Methods}\\label{sec:m}
The run has \\nFrames{} frames.

The box holds \\nPairs{} pairs.

The rate is
\\begin{equation}\\label{eq:r}
r = a + b
\\end{equation}

The decay follows Eq.~\\eqref{eq:r} closely.

Both decays are shown in Figure~\\ref{fig:f}.

\\begin{figure}
\\includegraphics{f.pdf}
\\caption{Decay with \\nTau.}\\label{fig:f}
\\end{figure}

\\strong{Nothing} is referred to here.

\\section{Results}\\label{sec:r}
The results are plain.

\\subsection{Detail}\\label{sec:d}
The detail is plain.
\\end{document}
"""
FRAMES, PAIRS, EQ, FIG, NONE = "The run has", "The box holds", "The decay follows", "Both decays", "is referred to"
RESULT, DETAIL = "The results are", "The detail is"


@pytest.fixture
def rendered(built, repos):
    """Every paragraph has accepted bullets and a recorded rendering."""
    update(built, repos, "numbers/a.tex", NUMBERS.encode())
    update(built, repos, "main.tex", PAPER.encode())
    render_all(built)
    return built


def stale(cfg):
    """First words of the units that are not current -> reasons."""
    conn = db(cfg)
    names = {uid(cfg, x): x for x in (FRAMES, PAIRS, EQ, FIG, NONE, RESULT, DETAIL)}
    return {names.get(u, unit_raw(conn, u)[:11]): s["reasons"] for u, s in rendering_states(conn).items() if s["state"] != "current"}


def test_one_macro_makes_exactly_its_users_stale(rendered, repos):
    assert stale(rendered) == {}
    update(rendered, repos, "numbers/a.tex", NUMBERS.replace("{512}", "{256}").encode())
    assert stale(rendered) == {PAIRS: ["evidence-changed"]}
    u = uid(rendered, PAIRS)
    assert rendering_states(db(rendered), [u])[u]["changed"] == ["macro \\nPairs"]
    assert "evidence-changed (`macro \\nPairs`)" in report(rendered, "renderings")
    update(rendered, repos, "numbers/a.tex", NUMBERS.replace("30\\,720", "30\\,721").encode())     # and 512 is back
    assert stale(rendered) == {FRAMES: ["evidence-changed"]}
    update(rendered, repos, "numbers/a.tex", NUMBERS.replace("nBase{6}", "nBase{7}").encode())      # through \nTau in the caption
    assert stale(rendered) == {FIG: ["evidence-changed"]}


def test_equation_content_and_caption(rendered, repos):
    source(rendered, repos, "r = a + b", "r = a - b")
    got = stale(rendered)
    assert got.pop(EQ) == ["evidence-changed"]
    assert got == {"The rate is": ["author-edit"]}             # the paragraph that holds the equation: its own text changed
    source(rendered, repos, "r = a - b", "r = a + b")
    source(rendered, repos, "Decay with", "Growth with")
    assert stale(rendered) == {FIG: ["evidence-changed"]}
    source(rendered, repos, "label{eq:r}\n", "label{eq:r}\n% a comment\n")
    assert EQ not in stale(rendered)                           # a comment changes nothing that is printed


def test_unrelated_commit_leaves_all_current(rendered, repos):
    update(rendered, repos, "numbers/a.tex", NUMBERS.replace("store/b.csv", "store/c.csv").encode() + b"\\newcommand{\\nNew}{1}\n")
    update(rendered, repos, "references.bib", b"@article{new2026, title={x}}\n")
    source(rendered, repos, "\\textbf", "\\emph")
    source(rendered, repos, "Results}\\label", "Findings}\\label")
    assert stale(rendered) == {}


def test_lost_target_is_a_change(rendered, repos):
    update(rendered, repos, "numbers/a.tex", NUMBERS.replace("\\newcommand{\\nPairs}{512}", "").encode())
    assert stale(rendered) == {PAIRS: ["evidence-changed"]}


def test_sheet_belongs_to_the_paragraphs_of_its_section(rendered):
    vault = rendered.vault_path("MINI")
    sheets = vault / "wiki/sheets"
    sheets.mkdir()
    (sheets / "sec-r.md").write_text("# what Results needs\r\n\\cite{x} - [ ] free text\n")
    (sheets / "unknown.md").write_text("no section has this name\n")
    before = {f: f.read_bytes() for f in sheets.iterdir()}
    sync_paper(rendered, "MINI")
    assert stale(rendered) == {RESULT: ["sheet-changed"], DETAIL: ["sheet-changed"]}     # a new sheet is a change too
    assert "[[wiki/sheets/sec-r|" in (vault / "wiki/sections/sec-r.md").read_text()
    assert all("wiki/sheets/" not in (vault / f"wiki/sections/{s}.md").read_text() for s in ("sec-m", "sec-d"))
    propose(rendered, uid(rendered, NONE), "\\strong{Nothing} at all is referred to here.")
    from papergraph.build import build_paper
    assert build_paper(rendered, "MINI").code == 0
    assert {f: f.read_bytes() for f in sheets.iterdir()} == before
    (sheets / "sec-r.md").unlink()                             # the author takes it away: back to what was recorded
    sync_paper(rendered, "MINI")
    assert set(stale(rendered)) == {NONE} and "wiki/sheets/" not in (vault / "wiki/sections/sec-r.md").read_text()


def test_names_of_the_dependencies(rendered):
    conn = db(rendered)
    deps = lambda text, new: sorted(unit_dependencies(conn, uid(rendered, text), new))
    assert deps(NONE, "See \\nPairs and \\cref{eq:r,fig:f,sec:r}, \\ref{nolabel}, \\strong{x}. % \\nFrames") == \
        ["caption fig:f", "equation eq:r", "macro \\nPairs"]
    with pytest.raises(LookupError):
        unit_dependencies(conn, current_units(conn, "section")[0]["id"], "x")
    conn.execute("DELETE FROM evidence_values")
    conn.execute("DELETE FROM meta WHERE key='evidence_of'")
    with pytest.raises(ValueError, match="run a sync"):
        unit_dependencies(conn, uid(rendered, NONE), "x")


def test_macro_reader():
    files = {"main.tex": "\\input{n/a}\\input n/b\n\\newcommand*\\x[0]{1{2}3}\\renewcommand{\\x}{4}% \\def\\y{0}\n"
                         "\\newcommand{\\f}[1]{#1}\\def\\g#1{#1}\\definecolor{c}{rgb}{1,1,1}\\input{gone}\\begin{document}\\input{body}",
             "n/a.tex": "\\input{main}\\newcommand{\\a}{ $^{31}$P,\n PH }% a source", "n/b.tex": "\\gdef\\b{\\a}", "body.tex": "\\def\\late{5}"}
    got, notes, seen = macro_definitions(files.__getitem__, set(files), "main.tex")
    assert got == {"a": "$^{31}$P, PH", "b": "\\a", "x": "4", "late": "5"} and seen == set(files)
    assert {k: v[0] for k, v in notes.items()} == {"f": "untracked", "g": "untracked"}


@pytest.mark.parametrize("tex, value, note", [
    (r"\newcommand{\n}{1}\renewcommand{\n}{2}", "2", None), (r"\def\n{4}\providecommand{\n}{5}", "4", None),
    (r"\providecommand{\n}{5}\def\n{4}", "4", None), (r"\providecommand{\n}{5}\providecommand{\n}{6}", "5", None),
    (r"\def\n{4}\input{b}\providecommand{\n}{5}", "7", None),   # \input{b} has \renewcommand{\n}{7}
    (r"\newcommand{\n}{1}\newcommand{\n}{2}", "1\n2", "ambiguous"), (r"\def\n{1}{\def\n{2}}", "1\n2", "ambiguous"),
    (r"\def\n{1}\begingroup\def\n{2}\endgroup", "1\n2", "ambiguous"), (r"\def\n{1}\ifdraft\def\n{2}\fi", "1\n2", "ambiguous"),
    (r"\def\n{1}\begin{document}\def\n{2}", "1\n2", "ambiguous"), (r"\newcommand{\n}[1]{#1}", None, "untracked")])
def test_effective_value_of_a_macro(tex, value, note):
    files = {"main.tex": tex, "b.tex": r"\renewcommand{\n}{7}"}
    values, notes, _ = macro_definitions(files.__getitem__, set(files), "main.tex")
    assert (values.get("n"), notes.get("n", (None,))[0]) == (value, note)
    assert note != "ambiguous" or notes["n"][1] == "main.tex:1 and main.tex:1"


SHEET = """---
title: Results
type: sheet
section: sec:r
status: draft
---
## Message
- **M1** The rate is plain.

## Numbers
| id | text |
|---|---|
| N1 | 40 % at 10 MHz |
| N2 | 12 ps |
| F1 | the figure |
| F1b | its second panel |
"""


def test_only_the_named_entries_of_a_sheet_count(built, repos):
    """A sheet names its section by label. `% src:` lines limit a paragraph to the entries it uses."""
    update(built, repos, "main.tex", PAPER.replace("\\input{numbers/a}\n", "").encode())
    sheet = built.vault_path("MINI") / "wiki/sheets/pond-colours.md"
    sheet.parent.mkdir()
    sheet.write_text(SHEET)
    sync_paper(built, "MINI")
    result, detail = uid(built, RESULT), uid(built, DETAIL)
    accept(built, result, "- plain\n  % src: N1, F1b\n- known\n  % src: author")
    accept(built, detail, "- no source line")
    assert "[[wiki/sheets/pond-colours|" in (built.vault_path("MINI") / "wiki/sections/sec-r.md").read_text()
    render_all(built)
    assert stale(built) == {}

    def after(old, new):
        sheet.write_text(SHEET.replace(old, new))
        sync_paper(built, "MINI")
        return {k: s for k, s in stale(built).items() if k in (RESULT, DETAIL)}
    assert after("12 ps", "13 ps") == {DETAIL: ["sheet-changed"]}                  # an entry of another paragraph
    assert after("40 %", "41 %") == {RESULT: ["sheet-changed"], DETAIL: ["sheet-changed"]}
    assert rendering_states(db(built), [result])[result]["changed"] == ["sheet N1"]
    assert RESULT in after("the figure", "another figure")                          # the figure of the named panel
    assert RESULT not in after("| N1 | 40 %", "| N1   |  40 %")                     # a realigned table
    assert after("| N1 | 40 % at 10 MHz |\n", "")[RESULT] == ["sheet-changed"]     # the entry is gone
    assert after("", "") == {}


def test_updated_follows_the_equation(rendered, repos):
    """The note of a paragraph gets the date of a commit that changes what it points to."""
    def updated(text):
        return re.search(r"^updated: (.*)$", note(rendered, uid(rendered, text)).read_text(), re.M).group(1)
    before = {x: updated(x) for x in (EQ, FRAMES, RESULT)}
    os.environ.update(GIT_COMMITTER_DATE="2031-05-06T12:00:00", GIT_AUTHOR_DATE="2031-05-06T12:00:00")
    try:
        source(rendered, repos, "r = a + b", "r = a - b")
    finally:
        del os.environ["GIT_COMMITTER_DATE"], os.environ["GIT_AUTHOR_DATE"]
    assert updated(EQ) == "2031-05-06" and {x: updated(x) for x in (FRAMES, RESULT)} == {x: before[x] for x in (FRAMES, RESULT)}
    assert sync_paper(rendered, "MINI").write.written == []


def refused(cfg, text):
    s = rendering_state(db(cfg), uid(cfg, text))
    assert s["replaceable"] is (not s["refused"])
    return s["refused"]


def test_ambiguous_and_untracked_macros(rendered, repos, capsys):
    update(rendered, repos, "numbers/a.tex", NUMBERS.encode() + b"\\providecommand{\\nPairs}{999}\n")
    assert stale(rendered) == {} and refused(rendered, PAIRS) == []      # without effect: the value is the same
    line = NUMBERS.count("\n") + 1
    update(rendered, repos, "numbers/a.tex", NUMBERS.encode() + b"\\newcommand{\\nPairs}{999}\n")
    assert stale(rendered) == {PAIRS: ["evidence-changed"]}
    assert refused(rendered, PAIRS) == [f"ambiguous macro \\nPairs: numbers/a.tex:4 and numbers/a.tex:{line}"] and refused(rendered, FRAMES) == []
    update(rendered, repos, "numbers/a.tex", NUMBERS.encode() + b"{\\gdef\\nBase{9}}\n")   # used by the caption through \\nTau
    assert refused(rendered, FIG) == [f"ambiguous macro \\nBase: numbers/a.tex:5 and numbers/a.tex:{line}"]
    s = rendering_state(db(rendered), uid(rendered, NONE))
    assert (s["untracked"], s["replaceable"]) == (["macro \\strong"], True)   # a macro with an argument: said, not refused
    capsys.readouterr()
    assert main(["--config", str(rendered.root / "config.toml"), "state", "MINI"]) == 0
    out = capsys.readouterr().out
    assert "not tracked: macro \\strong" in out and "may be replaced: no (ambiguous macro \\nBase: numbers/a.tex:5 and " in out


def test_caption_from_a_file(built, repos):
    """The caption of a figure can be read with \\input inside the figure."""
    update(built, repos, "cap.tex", b"\\caption{Value 42.}\n")
    text = PAPER.replace("\\input{numbers/a}\n", "").replace("\\caption{Decay with \\nTau.}", "\\input{cap}").replace("\\nFrames{}", "3").replace("\\nPairs{}", "3")
    update(built, repos, "main.tex", text.encode())
    render_all(built, {uid(built, FIG): "Both decays are indeed shown in Figure~\\ref{fig:f}."})
    accept(built, uid(built, EQ), "- as the equation")
    assert FIG not in stale(built) and refused(built, FIG) == []
    update(built, repos, "cap.tex", b"\\caption{Value 12.}\n")
    assert stale(built)[FIG] == ["evidence-changed"]
    source(built, repos, "\\input{cap}", "\\input{gone}")
    assert refused(built, FIG) == ["unresolved caption fig:f: \\input{gone}"] and refused(built, EQ) == []


def test_reference_that_resolves_later(rendered, repos):
    u = uid(rendered, NONE)
    accept(rendered, u, "- See \\ref{fig:later}.")
    assert refused(rendered, NONE) == ["unresolved reference fig:later"]
    later = "\\begin{figure}\\caption{C.}\\label{fig:later}\\end{figure}\n\\end{document}"
    source(rendered, repos, "\\end{document}", later)
    render_all(rendered, {u: "\\strong{Nothing} at all is referred to here."})
    assert NONE not in stale(rendered)
    source(rendered, repos, later, "\\end{document}")
    assert refused(rendered, NONE) == ["unresolved reference fig:later"]
    source(rendered, repos, "\\end{document}", later.replace("C.", "B."))
    s = rendering_state(db(rendered), u)
    assert (s["reasons"], s["changed"], s["replaceable"]) == (["evidence-changed"], ["caption fig:later"], True)
    source(rendered, repos, "\\end{document}", "\\begin{figure}\\caption{D.}\\label{fig:later}\\end{figure}\n\\end{document}")
    assert refused(rendered, NONE)[0].startswith("ambiguous label fig:later: main.tex:")


def test_sheets_that_say_two_things(built, repos):
    update(built, repos, "main.tex", PAPER.replace("\\input{numbers/a}\n", "").encode())
    sheets = built.vault_path("MINI") / "wiki/sheets"
    sheets.mkdir()
    u = uid(built, RESULT)

    def after(**files):
        for name, text in files.items():
            (sheets / f"{name}.md").write_text(text)
        sync_paper(built, "MINI")
        return refused(built, RESULT)
    accept(built, u, "- plain\n  % src: N1, F1b")
    assert after(a=SHEET) == []
    line = SHEET[:SHEET.index("| N1")].count("\n") + 1
    assert after(a=SHEET.replace("| N2 |", "| N1 |")) == [f"ambiguous sheet N1: a.md lines {line} and {line + 1}"]
    assert after(a=SHEET, b=SHEET.replace("40 %", "50 %")) == ["ambiguous sheet: a.md and b.md name the same section"]
    (sheets / "b.md").unlink()
    accept(built, u, "- plain\n  % src: N1, N9")
    assert after() == ["unresolved sheet N9"]
    run(built, SetBullets(u, "- plain\n  % src: N1", None))
    assert after() == ["bullets-not-accepted", "unresolved sheet N9"]   # the accepted version is what would be rendered
    accept(built, u, "- plain\n  % src: N1")
    assert after() == []
