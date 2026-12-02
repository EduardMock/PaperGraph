import pytest

from papergraph.texparse import parse_tex


@pytest.fixture
def doc(mini_dir): return parse_tex((mini_dir / "main.tex").read_text(), "main.tex", abstract_macro="normalsize")

def test_sections(doc):
    assert [s.title for s in doc.sections] == ["Introduction","Methods","Results","Peptides","Catalyst","Conclusion","Acknowledgements"]
    assert [s.label for s in doc.sections] == [None,"sec:methods","sec:results","sec:pep",None,"sec:conclusion",None]
    assert doc.sections[3].parent == 2 and doc.sections[6].starred

def test_commented_subsection_ignored(doc):
    assert "Old system" not in [s.title for s in doc.sections] and "sec:old" not in doc.labels

def test_blocks(doc):
    assert [b.kind for b in doc.blocks].count("paragraph") == 6
    paras = [b for b in doc.blocks if b.kind == "paragraph"]
    assert [len(b.sentences) for b in paras] == [3, 2, 2, 1, 1, 1]
    assert paras[0].section == 0

def test_equation_does_not_split_block(doc):
    methods = [b for b in doc.blocks if b.kind == "paragraph"][1]
    assert "eq:d" in doc.labels and methods.span.start < doc.labels["eq:d"] < methods.span.end

def test_abstract_empty(doc):
    ab = [b for b in doc.blocks if b.kind == "abstract"]
    assert len(ab) == 1 and ab[0].sentences == []

def test_float_and_src(doc):
    f = doc.floats[0]
    assert (f.kind, f.label, f.src, f.graphics) == ("figure", "fig:pep", "a/plot.py", ["figures/pep.pdf"])
    assert doc.blocks[f.caption].kind == "caption" and len(doc.blocks[f.caption].sentences) == 2

def test_offsets_are_source_offsets(doc):
    src = doc.lex.source
    b = [b for b in doc.blocks if b.kind == "paragraph"][2]
    assert src[b.sentences[0].start:b.sentences[0].end].startswith("The peptide set has 614 isomers")

def test_stray_brace_does_not_swallow_sections(mini_dir):        # Review Focus 3
    src = (mini_dir / "main.tex").read_text().replace("used density.", "used density}.")
    d = parse_tex(src, "main.tex", abstract_macro="normalsize")
    assert len(d.sections) == 7 and [b.kind for b in d.blocks].count("paragraph") == 6


def _wrap(body): return "\\begin{document}\n" + body + "\\end{document}\n"

def _paras(d): return [b for b in d.blocks if b.kind == "paragraph"]

def test_unclosed_abstract_stops_at_first_heading():
    d = parse_tex(_wrap("\\normalsize{ Abstract text {with stray open. }\n\\section{Intro}\nFirst para.\n\nSecond para with stray}.\n"),
                  "x.tex", abstract_macro="normalsize")
    ab = [b for b in d.blocks if b.kind == "abstract"][0]
    assert ab.span.end <= d.sections[0].span.start and len(_paras(d)) == 2
    spans = sorted((b.span.start, b.span.end) for b in d.blocks)
    assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))

def test_unclosed_group_and_wrapped_paragraphs_are_prose():
    d = parse_tex(_wrap("\\section{A}\n{\\bf Unclosed group starts this paragraph.\n\n\\emph{Whole paragraph emphasised.}\n\n"
                        "\\textit{Also wrapped.}\n\n\\footnotetext{A note.}\n\n\\vspace{1em}\\clearpage\n\nLast one.\n"), "x.tex")
    texts = [d.lex.source[b.span.start:b.span.end] for b in _paras(d)]
    assert texts == ["{\\bf Unclosed group starts this paragraph.", "\\emph{Whole paragraph emphasised.}",
                     "\\textit{Also wrapped.}", "Last one."]

def test_display_only_chunk_is_not_a_block():
    d = parse_tex(_wrap("\\section{A}\nBefore.\n\n\\begin{equation}\\label{eq:a}\nx = 1\n\\end{equation}\n\n"
                        "\\[ y = 2 \\]\n\n$$ z = 3 $$\n\n\\begin{align*}\nu &= v\n\\end{align*}\n\n"
                        "\\begin{multline}\\label{eq:m}\nw = 4\n\\end{multline}\n\nAfter.\n"), "x.tex")
    assert [d.lex.source[b.span.start:b.span.end] for b in _paras(d)] == ["Before.", "After."]
    assert "eq:a" in d.labels and "eq:m" in d.labels

def test_label_after_blank_line_is_not_section_label():
    d = parse_tex(_wrap("\\section{A}\n\n\\label{x}\nText.\n"), "x.tex")
    assert d.sections[0].label is None and "x" in d.labels


def test_abstract_environment_without_macro():
    src = "\\begin{document}\n\\begin{abstract}\nWe sort seeds. It works.\n\\end{abstract}\n\\section{A}\nText.\n\\end{document}\n"
    d = parse_tex(src, "m.tex")
    ab = [b for b in d.blocks if b.kind == "abstract"]
    assert len(ab) == 1 and len(ab[0].sentences) == 2 and ab[0].span.end < d.sections[0].span.start
    empty = parse_tex(src.replace("We sort seeds. It works.", "% to be written"), "m.tex")
    assert [len(b.sentences) for b in empty.blocks if b.kind == "abstract"] == [0]
