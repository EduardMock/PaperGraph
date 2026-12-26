import dataclasses

from helpers import snap
from papergraph.commands import SyncSnapshot
from papergraph.gitmirror import CommitInfo
from papergraph.texparse import parse_tex
from papergraph.commands import SetNote, execute
from papergraph.store import current_units
from papergraph.vault.render import NOTES_HINT, NOTES_MARKER, _yaml, owner_of, render_vault, split_notes, strip_regions


def test_file_set(synced, paper):
    files = render_vault(synced, paper)
    assert {p for p in files if p.startswith("wiki/sections/")} == {f"wiki/sections/{s}.md" for s in
        ["introduction", "sec-methods", "sec-results", "sec-pep", "catalyst", "sec-conclusion", "acknowledgements"]}
    assert {"wiki/index.md", "wiki/figures/fig-pep.md", "wiki/reports/check.md", "wiki/reports/todos.md", "wiki/reports/dormant.md", "wiki/reports/words.md"} <= set(files)

def test_deterministic(synced, paper):
    assert render_vault(synced, paper) == render_vault(synced, paper)

FORBIDDEN = ("- [ ]", "$$", "\\[", "\\\\", "\\frac", "\\label{", "\\begin{", "\\cite{", "\\ref{")


def test_no_forbidden_text(synced, paper):
    for content in render_vault(synced, paper).values():
        assert not [f for f in FORBIDDEN if f in strip_regions(content)]


MATH_PARA = ("Clustering groups similar frames. Kim et al.\\ \\cite{kim2020} used density. % \\TODO{check Kim}\n"
             "We show two results in Section~\\ref{sec:results}.\n\n"
             "$x$ C--N \\AA{} $$E = mc^2$$ then \\[ x = \\frac{a}{b} \\\\ y = 2 \\] and\n"
             "\\begin{align}\\label{eq:al} a &= b \\\\ c &= d \\end{align} done.\n")


def test_display_math_never_rendered(synced, paper, mini_dir):
    text = (mini_dir / "main.tex").read_text()
    head = "Clustering groups similar frames. Kim et al.\\ \\cite{kim2020} used density. % \\TODO{check Kim}\n" \
           "We show two results in Section~\\ref{sec:results}.\n"
    assert head in text
    snap(synced, text.replace(head, MATH_PARA), "a2", "a1")
    files = render_vault(synced, paper)
    for content in files.values():
        assert not [f for f in FORBIDDEN if f in strip_regions(content)]
    intro = files["wiki/sections/introduction.md"]
    assert "$x$ C–N Å [equation] then [equation] and [equation]…" in intro

def test_only_eight_words(synced, paper):
    assert "Clustering groups similar frames. Kim et al. used…" in render_vault(synced, paper)["wiki/sections/introduction.md"]
    assert "We show two results" not in render_vault(synced, paper)["wiki/sections/introduction.md"]

def test_commit_only_in_index_and_hot(synced, paper):
    files = render_vault(synced, paper)
    assert {p for p, c in files.items() if '\ncommit: "a1"\n' in c} == {"wiki/index.md", "wiki/hot.md"}
    assert "branch: main\n" in files["wiki/index.md"] and "overleaf" not in files["wiki/index.md"].lower()   # "abc" is no project id
    linked = render_vault(synced, dataclasses.replace(paper, overleaf_id="0123456789abcdef01234567"))["wiki/index.md"]
    assert "(https://www.overleaf.com/project/0123456789abcdef01234567)" in linked

def test_notes_roundtrip(synced, paper):
    sid = current_units(synced, "section")[0]["id"]
    execute(synced, SetNote(sid, "keep LDA?\nsecond line", None), "author", "cli")
    gen, body = split_notes(render_vault(synced, paper)["wiki/sections/introduction.md"])
    assert body == "keep LDA?\nsecond line" and gen.rstrip().endswith(NOTES_MARKER)

def test_todo_report(synced, paper):
    t = render_vault(synced, paper)["wiki/reports/todos.md"]
    assert t.count("main.tex:") == 7 and "grant number" in t

def test_retired_with_note_kept(synced, paper, mini_dir):
    cat = [u for u in current_units(synced, "section") if u["slug"] == "catalyst"][0]["id"]
    execute(synced, SetNote(cat, "why removed", None), "author", "cli")
    snap(synced, (mini_dir / "main.tex").read_text().replace("\\subsection{Catalyst}\n", ""), "a2", "a1")
    assert "status: removed" in render_vault(synced, paper)["wiki/sections/catalyst.md"]


def test_split_notes_without_marker():
    assert split_notes("# x\n") == ("# x\n", "")


def test_owner_of(synced, paper, mini_dir):
    pep = [u for u in current_units(synced, "section") if u["slug"] == "sec-pep"][0]["id"]
    fig = current_units(synced, "figure")[0]["id"]
    assert owner_of("wiki/sections/sec-pep.md", synced, paper.main) == pep and owner_of("wiki/figures/fig-pep.md", synced, paper.main) == fig
    assert owner_of("wiki/reports/check.md", synced, paper.main) is None and owner_of("wiki/index.md", synced, paper.main) is None
    snap(synced, (mini_dir / "main.tex").read_text().replace("\\subsection{Catalyst}\n", ""), "a2", "a1")
    assert owner_of("wiki/sections/catalyst.md", synced, paper.main) is None
    assert "wiki/sections/catalyst.md" not in render_vault(synced, paper)


def test_frontmatter_and_links(synced, paper):
    files = render_vault(synced, paper)
    pep = files["wiki/sections/sec-pep.md"]
    assert pep.startswith('---\ntype: paper-section\ntitle: "Results: Peptides"\npaper: MINI\nstatus: active\n'
                          "created: 2026-12-02\nupdated: 2026-12-02\nid: ")
    assert 'kind: section\nlabel: "sec:pep"\nsection: Results\npart: main\n' in pep
    assert "words: 13\nword_target:\nmode: observe\nflag:\ntags: [papergraph/section]\ngenerated: true\n---\n" in pep
    assert "[[wiki/figures/fig-pep|Figure fig:pep]]" in pep and "[[wiki/sections/sec-results|Results]]" in pep
    assert "[[wiki/sections/sec-pep|Peptides]]" in files["wiki/figures/fig-pep.md"]
    assert pep.endswith("## Notes\n" + NOTES_HINT + "\n" + NOTES_MARKER + "\n")
    assert all("## Notes" not in c for p, c in files.items() if p.startswith("wiki/reports/"))


def test_si_and_main_do_not_collide(conn, paper):
    body = ("\\section{Methods}\\label{sec:methods}\nWe use Figure~\\ref{fig:a} here.\n\n"
            "\\begin{figure}\n\\includegraphics{a.pdf}\n\\caption{A map.}\\label{fig:a}\n\\end{figure}\n")
    doc = lambda name: parse_tex("\\documentclass{article}\n\\begin{document}\n" + body + "\\end{document}\n",
                                 name, abstract_macro="normalsize")
    execute(conn, SyncSnapshot(CommitInfo("b1", None, "a", "node", "2026-12-02T10:00:00Z", "m"),
                               (doc("main.tex"), doc("SI.tex")), frozenset()), "system", "system")
    secs = {u["file"]: u["id"] for u in current_units(conn, "section")}
    figs = {u["file"]: u["id"] for u in current_units(conn, "figure")}
    execute(conn, SetNote(secs["SI.tex"], "si note", None), "author", "cli")
    files = render_vault(conn, paper)
    assert {"wiki/sections/sec-methods.md", "wiki/sections/SI-sec-methods.md", "wiki/figures/fig-a.md", "wiki/figures/SI-fig-a.md"} <= set(files)
    assert split_notes(files["wiki/sections/SI-sec-methods.md"])[1] == "si note"
    assert split_notes(files["wiki/sections/sec-methods.md"])[1] == ""
    assert "[[wiki/figures/SI-fig-a|Figure fig:a]]" in files["wiki/sections/SI-sec-methods.md"]
    assert "[[wiki/figures/fig-a|Figure fig:a]]" in files["wiki/sections/sec-methods.md"]
    assert "[[wiki/sections/SI-sec-methods|Methods]]" in files["wiki/figures/SI-fig-a.md"]
    assert "[[wiki/sections/sec-methods|Methods]]" not in files["wiki/figures/SI-fig-a.md"]
    for path, uid in (("wiki/sections/sec-methods.md", secs["main.tex"]), ("wiki/sections/SI-sec-methods.md", secs["SI.tex"]),
                      ("wiki/figures/fig-a.md", figs["main.tex"]), ("wiki/figures/SI-fig-a.md", figs["SI.tex"])):
        assert owner_of(path, conn, "main.tex") == uid


def test_split_notes_strips_both_ends():
    assert split_notes("x\n" + NOTES_MARKER + "\n\n  body\n\n")[1] == "body"


def test_yaml_quoting():
    assert [_yaml(v) for v in ("0x1F", "1e3", "123", "a\nb", "plain", "sec:pep")] == \
        ['"0x1F"', '"1e3"', '"123"', '"a\\nb"', "plain", '"sec:pep"']


def test_owner_of_requires_main(synced):
    import inspect
    assert inspect.signature(owner_of).parameters["main"].default is inspect.Parameter.empty
    # Units from a file other than main live under a prefixed path, never the bare one.
    assert owner_of("wiki/sections/sec-pep.md", synced, "other.tex") is None
    assert owner_of("wiki/sections/main-sec-pep.md", synced, "other.tex") is not None


def test_words_report_own_and_total(synced, paper):
    sec = {u["slug"]: u for u in current_units(synced, "section")}
    words = render_vault(synced, paper)["wiki/reports/words.md"]
    assert "| Section | Own | Total | Target | Difference |" in words
    total = sec["sec-pep"]["words"] + sec["catalyst"]["words"]
    assert sec["sec-results"]["words"] == 0 and total > 0
    assert f"| [[wiki/sections/sec-results\\|Results]] | 0 | {total} |  |  |" in words
    assert f"| [[wiki/sections/sec-results\\|Results]] | {total} |" in render_vault(synced, paper)["wiki/index.md"]


def test_retired_note_survives_when_live_unit_takes_its_path(synced, paper, mini_dir):
    text = (mini_dir / "main.tex").read_text()
    cat = [u for u in current_units(synced, "section") if u["slug"] == "catalyst"][0]["id"]
    execute(synced, SetNote(cat, "why removed", None), "author", "cli")
    snap(synced, text.replace("\\subsection{Catalyst}\n", ""), "a2", "a1")
    snap(synced, text, "a3", "a2")
    new = [u for u in current_units(synced, "section") if u["slug"] == "catalyst"][0]["id"]
    assert new != cat
    files = render_vault(synced, paper)
    moved = f"wiki/sections/catalyst-removed-{cat}.md"
    assert "status: active" in files["wiki/sections/catalyst.md"] and split_notes(files["wiki/sections/catalyst.md"])[1] == ""
    assert "status: removed" in files[moved] and split_notes(files[moved])[1] == "why removed"
    assert owner_of(moved, synced, paper.main) == cat and owner_of("wiki/sections/catalyst.md", synced, paper.main) == new


def test_untitled_section_display(conn, paper):
    from papergraph.serve import graph_data
    from papergraph.lint import lint_docs
    src = "\\begin{document}\n\\section{A}\\label{a}\nText \\ref{a}.\n\\section{}\nMore text.\n\\end{document}\n"
    snap(conn, src, "u1")
    files = render_vault(conn, paper)
    assert "# (untitled)" in files["wiki/sections/untitled.md"] and "|(untitled)]]" in files["wiki/index.md"]
    assert [n["title"] for n in graph_data(conn, paper)["nodes"] if n["kind"] == "section"] == ["A", "(untitled)"]
    msgs = [f.message for f in lint_docs([parse_tex(src, "main.tex")], frozenset()) if f.rule == "section-unlabelled"]
    assert msgs == ["Section '(untitled)' has no label"]
