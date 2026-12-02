from helpers import snap
from papergraph.commands import SetNote, execute
from papergraph.store import current_units
from papergraph.vault.render import NOTES_MARKER, owner_of, render_vault, split_notes


def test_file_set(synced, paper):
    files = render_vault(synced, paper)
    assert {p for p in files if p.startswith("sections/")} == {f"sections/{s}.md" for s in
        ["introduction", "sec-methods", "sec-results", "sec-pep", "catalyst", "sec-conclusion", "acknowledgements"]}
    assert {"0_MINI.md", "figures/fig-pep.md", "reports/check.md", "reports/todos.md", "reports/dormant.md", "reports/words.md"} <= set(files)

def test_deterministic(synced, paper):
    assert render_vault(synced, paper) == render_vault(synced, paper)

def test_no_forbidden_text(synced, paper):
    for content in render_vault(synced, paper).values():
        assert "- [ ]" not in content and "\\begin{" not in content and "\\cite{" not in content and "\\ref{" not in content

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
    assert owner_of("sections/sec-pep.md", synced) == pep and owner_of("figures/fig-pep.md", synced) == fig
    assert owner_of("reports/check.md", synced) is None and owner_of("0_MINI.md", synced) is None
    snap(synced, (mini_dir / "main.tex").read_text().replace("\\subsection{Catalyst}\n", ""), "a2", "a1")
    assert owner_of("sections/catalyst.md", synced) is None
    assert "sections/catalyst.md" not in render_vault(synced, paper)


def test_frontmatter_and_links(synced, paper):
    files = render_vault(synced, paper)
    pep = files["sections/sec-pep.md"]
    assert pep.startswith("---\ntype: paper-section\npaper: MINI\nid: ")
    assert 'label: "sec:pep"\nstatus: active\nwords: 12\nword_target:\nmode: observe\n' \
           "tags: [papergraph/section]\ngenerated: true\n---\n" in pep
    assert "[[figures/fig-pep|Figure fig:pep]]" in pep and "[[sections/sec-results|Results]]" in pep
    assert "[[sections/sec-pep|Peptides]]" in files["figures/fig-pep.md"]
    assert pep.endswith("## Notes\n" + NOTES_MARKER + "\n")
    assert all("## Notes" not in c for p, c in files.items() if p.startswith("reports/"))
