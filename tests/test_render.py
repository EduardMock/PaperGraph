from helpers import snap
from papergraph.commands import SyncSnapshot
from papergraph.gitmirror import CommitInfo
from papergraph.texparse import parse_tex
from papergraph.commands import SetNote, execute
from papergraph.store import current_units
from papergraph.vault.render import NOTES_MARKER, _yaml, owner_of, render_vault, split_notes


def test_file_set(synced, paper):
    files = render_vault(synced, paper)
    assert {p for p in files if p.startswith("sections/")} == {f"sections/{s}.md" for s in
        ["introduction", "sec-methods", "sec-results", "sec-pep", "catalyst", "sec-conclusion", "acknowledgements"]}
    assert {"0_MINI.md", "figures/fig-pep.md", "reports/check.md", "reports/todos.md", "reports/dormant.md", "reports/words.md"} <= set(files)

def test_deterministic(synced, paper):
    assert render_vault(synced, paper) == render_vault(synced, paper)

FORBIDDEN = ("- [ ]", "$$", "\\[", "\\\\", "\\frac", "\\label{", "\\begin{", "\\cite{", "\\ref{")


def test_no_forbidden_text(synced, paper):
    for content in render_vault(synced, paper).values():
        assert not [f for f in FORBIDDEN if f in content]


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
        assert not [f for f in FORBIDDEN if f in content]
    intro = files["sections/introduction.md"]
    assert "$x$ C–N Å [equation] then [equation] and [equation]…" in intro

def test_only_eight_words(synced, paper):
    assert "Clustering groups similar frames. Kim et al. used…" in render_vault(synced, paper)["sections/introduction.md"]
    assert "We show two results" not in render_vault(synced, paper)["sections/introduction.md"]

def test_sha_only_in_index(synced, paper):
    files = render_vault(synced, paper)
    assert "a1" in files["0_MINI.md"] and all("overleaf_sha" not in c for p, c in files.items() if p != "0_MINI.md")

def test_notes_roundtrip(synced, paper):
    sid = current_units(synced, "section")[0]["id"]
    execute(synced, SetNote(sid, "keep LDA?\nsecond line", None), "edm", "cli")
    gen, body = split_notes(render_vault(synced, paper)["sections/introduction.md"])
    assert body == "keep LDA?\nsecond line" and gen.rstrip().endswith(NOTES_MARKER)

def test_todo_report(synced, paper):
    t = render_vault(synced, paper)["reports/todos.md"]
    assert t.count("main.tex:") == 7 and "grant number" in t

def test_retired_with_note_kept(synced, paper, mini_dir):
    cat = [u for u in current_units(synced, "section") if u["slug"] == "catalyst"][0]["id"]
    execute(synced, SetNote(cat, "why removed", None), "edm", "cli")
    snap(synced, (mini_dir / "main.tex").read_text().replace("\\subsection{Catalyst}\n", ""), "a2", "a1")
    assert "status: removed" in render_vault(synced, paper)["sections/catalyst.md"]


def test_split_notes_without_marker():
    assert split_notes("# x\n") == ("# x\n", "")


def test_owner_of(synced, paper, mini_dir):
    pep = [u for u in current_units(synced, "section") if u["slug"] == "sec-pep"][0]["id"]
    fig = current_units(synced, "figure")[0]["id"]
    assert owner_of("sections/sec-pep.md", synced, paper.main) == pep and owner_of("figures/fig-pep.md", synced, paper.main) == fig
    assert owner_of("reports/check.md", synced, paper.main) is None and owner_of("0_MINI.md", synced, paper.main) is None
    snap(synced, (mini_dir / "main.tex").read_text().replace("\\subsection{Catalyst}\n", ""), "a2", "a1")
    assert owner_of("sections/catalyst.md", synced, paper.main) is None
    assert "sections/catalyst.md" not in render_vault(synced, paper)


def test_frontmatter_and_links(synced, paper):
    files = render_vault(synced, paper)
    pep = files["sections/sec-pep.md"]
    assert pep.startswith("---\ntype: paper-section\npaper: MINI\nid: ")
    assert 'label: "sec:pep"\nstatus: active\nwords: 13\nword_target:\nmode: observe\nflag:\n' \
           "tags: [papergraph/section]\ngenerated: true\n---\n" in pep
    assert "[[figures/fig-pep|Figure fig:pep]]" in pep and "[[sections/sec-results|Results]]" in pep
    assert "[[sections/sec-pep|Peptides]]" in files["figures/fig-pep.md"]
    assert pep.endswith("## Notes\n" + NOTES_MARKER + "\n")
    assert all("## Notes" not in c for p, c in files.items() if p.startswith("reports/"))


def test_si_and_main_do_not_collide(conn, paper):
    body = ("\\section{Methods}\\label{sec:methods}\nWe use Figure~\\ref{fig:a} here.\n\n"
            "\\begin{figure}\n\\includegraphics{a.pdf}\n\\caption{A map.}\\label{fig:a}\n\\end{figure}\n")
    doc = lambda name: parse_tex("\\documentclass{article}\n\\begin{document}\n" + body + "\\end{document}\n",
                                 name, abstract_macro="normalsize")
    execute(conn, SyncSnapshot(CommitInfo("b1", None, "a", "node", "2026-12-02T10:00:00Z", "m"),
                               (doc("main.tex"), doc("SI.tex")), frozenset()), "system", "system")
    secs = {u["file"]: u["id"] for u in current_units(conn, "section")}
    figs = {u["file"]: u["id"] for u in current_units(conn, "figure")}
    execute(conn, SetNote(secs["SI.tex"], "si note", None), "edm", "cli")
    files = render_vault(conn, paper)
    assert {"sections/sec-methods.md", "sections/SI-sec-methods.md", "figures/fig-a.md", "figures/SI-fig-a.md"} <= set(files)
    assert split_notes(files["sections/SI-sec-methods.md"])[1] == "si note"
    assert split_notes(files["sections/sec-methods.md"])[1] == ""
    assert "[[figures/SI-fig-a|Figure fig:a]]" in files["sections/SI-sec-methods.md"]
    assert "[[figures/fig-a|Figure fig:a]]" in files["sections/sec-methods.md"]
    assert "[[sections/SI-sec-methods|Methods]]" in files["figures/SI-fig-a.md"]
    assert "[[sections/sec-methods|Methods]]" not in files["figures/SI-fig-a.md"]
    for path, uid in (("sections/sec-methods.md", secs["main.tex"]), ("sections/SI-sec-methods.md", secs["SI.tex"]),
                      ("figures/fig-a.md", figs["main.tex"]), ("figures/SI-fig-a.md", figs["SI.tex"])):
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
    assert owner_of("sections/sec-pep.md", synced, "other.tex") is None
    assert owner_of("sections/main-sec-pep.md", synced, "other.tex") is not None


def test_words_report_own_and_total(synced, paper):
    sec = {u["slug"]: u for u in current_units(synced, "section")}
    words = render_vault(synced, paper)["reports/words.md"]
    assert "| Section | Own | Total | Target | Difference |" in words
    total = sec["sec-pep"]["words"] + sec["catalyst"]["words"]
    assert sec["sec-results"]["words"] == 0 and total > 0
    assert f"| [[sections/sec-results\\|Results]] | 0 | {total} |  |  |" in words
    assert f"| [[sections/sec-results\\|Results]] | {total} |" in render_vault(synced, paper)["0_MINI.md"]


def test_retired_note_survives_when_live_unit_takes_its_path(synced, paper, mini_dir):
    text = (mini_dir / "main.tex").read_text()
    cat = [u for u in current_units(synced, "section") if u["slug"] == "catalyst"][0]["id"]
    execute(synced, SetNote(cat, "why removed", None), "edm", "cli")
    snap(synced, text.replace("\\subsection{Catalyst}\n", ""), "a2", "a1")
    snap(synced, text, "a3", "a2")
    new = [u for u in current_units(synced, "section") if u["slug"] == "catalyst"][0]["id"]
    assert new != cat
    files = render_vault(synced, paper)
    moved = f"sections/catalyst-removed-{cat}.md"
    assert "status: active" in files["sections/catalyst.md"] and split_notes(files["sections/catalyst.md"])[1] == ""
    assert "status: removed" in files[moved] and split_notes(files[moved])[1] == "why removed"
    assert owner_of(moved, synced, paper.main) == cat and owner_of("sections/catalyst.md", synced, paper.main) == new


def test_untitled_section_display(conn, paper):
    from papergraph.serve import graph_data
    from papergraph.lint import lint_docs
    src = "\\begin{document}\n\\section{A}\\label{a}\nText \\ref{a}.\n\\section{}\nMore text.\n\\end{document}\n"
    snap(conn, src, "u1")
    files = render_vault(conn, paper)
    assert "# (untitled)" in files["sections/untitled.md"] and "|(untitled)]]" in files["0_MINI.md"]
    assert [n["title"] for n in graph_data(conn, paper)["nodes"] if n["kind"] == "section"] == ["A", "(untitled)"]
    msgs = [f.message for f in lint_docs([parse_tex(src, "main.tex")], frozenset()) if f.rule == "section-unlabelled"]
    assert msgs == ["Section '(untitled)' has no label"]
