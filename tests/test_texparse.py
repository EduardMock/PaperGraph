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
