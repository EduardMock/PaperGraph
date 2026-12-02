from collections import Counter

import pytest

from papergraph.texitems import extract_dormant, extract_refs, extract_todos, parse_bib_keys
from papergraph.texparse import parse_tex


@pytest.fixture
def doc(mini_dir):
    return parse_tex((mini_dir / "main.tex").read_text(), "main.tex", abstract_macro="normalsize")


def test_todo_states(doc):
    todos = extract_todos(doc)
    assert Counter(t.state for t in todos) == {"live": 4, "dormant": 2, "plain": 1}
    assert [t.text for t in todos if t.state == "live"] == ["add ORCID", "add DOI", "cite data", "grant number"]
    assert [t.text for t in todos if t.state == "plain"] == ["funder name"]


def test_newcommand_not_todo(doc):
    assert all(t.line != 3 for t in extract_todos(doc))


def test_pg_id():
    d = parse_tex("\\section{A}\nText \\todo[inline]{PG-a12f: move this}.\n", "m.tex")
    assert extract_todos(d)[0].pg_id == "PG-a12f"


def test_refs(doc):
    assert [(r.kind, r.target) for r in extract_refs(doc)] == [
        ("cite", "kim2020"), ("ref", "sec:results"), ("cite", "fisher1936"), ("cite", "kim2020"),
        ("ref", "fig:pep"), ("si", "Figure S2")]


def test_split_line_ref():
    d = parse_tex("\\section{A}\nSee Figure~\\ref{\n  fig:x}.\n", "m.tex")
    assert extract_refs(d)[0].target == "fig:x"


def test_dormant(doc):
    d = extract_dormant(doc)
    assert len(d) == 1 and (d[0].line_start, d[0].line_end) == (20, 22)
    assert d[0].headings == ["Old system"] and d[0].labels == ["sec:old"] and "35 clusters" in d[0].text


def test_banner_and_commented_figure():
    src = ("\\section{A}\n%%%%%%%%%%%%\n%%% BLOCK %%%\nText.\n\n"
           "% \\begin{figure}\n% % src: old/plot.py\n% \\includegraphics{old.pdf}\n% \\end{figure}\n")
    d = parse_tex(src, "m.tex")
    assert d.floats == [] and extract_todos(d) == []
    assert [x.line_start for x in extract_dormant(d)] == [6]


def test_bib_keys(mini_dir):
    assert parse_bib_keys((mini_dir / "references.bib").read_text()) == {"kim2020", "fisher1936", "unused2001"}


def test_newcommand_in_body_not_todo():
    d = parse_tex("\\section{A}\n\\newcommand{\\x}{\\todo{a}}\nText here.\n", "m.tex")
    assert extract_todos(d) == []


def test_dormant_run_crosses_blank_and_punctuation_lines():
    src = ("\\section{A}\nText.\n\n% line one is here ok\n%\n% line three is here ok\n% }\n"
           "% more words in this line\n\nAfter.\n")
    d = extract_dormant(parse_tex(src, "m.tex"))
    assert [(x.line_start, x.line_end) for x in d] == [(4, 8)]


def test_cite_variants_extracted():
    d = parse_tex("\\begin{document}\n\\section{A}\nAs shown \\citealp{alpha2001} by \\citeauthor*{beta2002}.\n"
                  "\\end{document}\n", "main.tex")
    assert [(r.kind, r.target) for r in extract_refs(d)] == [("cite", "alpha2001"), ("cite", "beta2002")]


def test_bib_files_and_items():
    from papergraph.texitems import bib_files, bib_items
    d = parse_tex("\\addbibresource{x.bib}\n\\begin{document}\n\\bibliography{a,sub/b}\n"
                  "\\begin{thebibliography}{1}\n\\bibitem{k1} One.\n\\bibitem[Lee]{ k2 } Two.\n"
                  "\\end{thebibliography}\n\\end{document}\n", "m.tex")
    assert bib_files([d], {"a.bib", "sub/b.bib", "x.bib", "other.bib"}) == ["x.bib", "a.bib", "sub/b.bib"]
    assert bib_files([d], {"other.bib", "z/y.bib"}) == ["other.bib", "z/y.bib"]    # fallback: every .bib
    assert bib_items(d) == {"k1": "One.", "k2": "Two."}
