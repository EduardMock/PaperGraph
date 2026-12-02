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


# ---------------------------------------------------------------- multi-file papers (\input, \include, \subfile)

from papergraph.texparse import block_section, parse_project, section_parent  # noqa: E402

PROJECT = {
    "main.tex": "\\documentclass{article}\n\\input{macros}\n\\begin{document}\n\\begin{abstract}\nWe study rods.\n"
                "\\end{abstract}\n\\input{sec/intro}\n\\section{Methods}\\label{sec:m}\nLead text.\n\n"
                "\\include{sec/details.tex}\n\\subfile{missing/part}\n\\input{sec/intro}\n\\end{document}\n",
    "macros.tex": "\\newcommand{\\tool}{RodSim}\n\\section{Not a body section}\n",
    "sec/intro.tex": "\\section{Introduction}\\label{sec:i}\nRods are long. See Section~\\ref{sec:d}.\n\n"
                     "\\input{sec/deep}\n",
    "sec/deep.tex": "Text before any heading of deep.\n\n\\subsection{Deep}\nDeep text \\input{sec/intro}.\n",
    "sec/details.tex": "Orphan text of details.\n\n\\subsection{Details}\\label{sec:d}\nDetail text.\n",
}


def _project(files=PROJECT, si=None):
    def read(f):
        if f not in files:
            raise FileNotFoundError(f)
        return files[f]
    return parse_project(read, set(files), "main.tex", si)


def test_project_follows_includes_in_reading_order():
    docs = _project()
    assert [d.file for d in docs] == ["main.tex", "sec/intro.tex", "sec/deep.tex", "sec/details.tex"]
    assert all(d.part == "main" for d in docs)       # the preamble \input{macros} is not followed
    inc = {(i.command, i.target, i.found) for i in docs[0].includes}
    assert {("include", "sec/details.tex", True), ("subfile", "missing/part", False)} <= inc


def test_project_structure_continues_across_files():
    docs = _project()
    main, intro, deep, details = docs
    assert [s.title for s in main.sections] == ["Methods"]
    # \section{Introduction} at the top of main is a root; the heading-less text of deep belongs to Introduction
    assert section_parent(docs, 1, 0) is None
    assert block_section(docs, 2, deep.blocks[0].section) == (1, 0)
    assert section_parent(docs, 2, 0) == (1, 0)       # \subsection{Deep} nests under Introduction
    assert section_parent(docs, 3, 0) == (0, 0)       # \subsection{Details} nests under Methods
    assert block_section(docs, 3, details.blocks[0].section) == (0, 0)
    assert [s.line for s in details.sections] == [3]  # lines and offsets stay per file
    assert details.lex.source[details.sections[0].span.start:].startswith("\\subsection{Details}")


def test_project_cycles_and_missing_si():
    docs = _project(si="nosuch.tex")
    assert len(docs) == 4                              # sec/intro.tex included three times, parsed once
    files = dict(PROJECT, **{"si.tex": "\\begin{document}\n\\input{sec/si-part}\n\\end{document}\n",
                             "sec/si-part.tex": "\\section{Extra}\nMore.\n"})
    docs = _project(files, si="si.tex")
    assert [(d.file, d.part) for d in docs][-2:] == [("si.tex", "si"), ("sec/si-part.tex", "si")]


def test_verbatim_hides_structure():
    d = parse_tex(_wrap("\\section{A}\nWrite \\verb|\\end{document}| at the end:\n\\begin{verbatim}\n"
                        "\\section{Fake}\n\\label{fake}\n\\end{verbatim}\n\nLast \\verb+\\section{#1}+ words.\n"), "x.tex")
    assert [s.title for s in d.sections] == ["A"] and "fake" not in d.labels
    assert len(_paras(d)) == 2 and d.lex.source[_paras(d)[1].span.start:].startswith("Last")


def test_lone_environment_markers_are_not_paragraphs():
    d = parse_tex(_wrap("\\section{A}\nText.\n\n\\begin{acknowledgement}\n\nThanks.\n\n\\end{acknowledgement}\n"), "x.tex")
    assert [d.lex.source[b.span.start:b.span.end] for b in _paras(d)] == ["Text.", "Thanks."]


def test_bibliography_and_biographies_are_not_paragraphs():
    d = parse_tex(_wrap("\\section{End}\nLast words.\n\n\\appendix\n\n\\begin{thebibliography}{00}\n\\bibitem{a}\n"
                        "A. Author, Title, 1994.\n\n\\bibitem{b} B. Author.\n\\end{thebibliography}\n\n"
                        "\\begin{IEEEbiography}{Jane Doe}\nBiography text here.\n\\end{IEEEbiography}\n\n"
                        "\\begin{IEEEbiographynophoto}{John Doe}\nMore biography.\n\\end{IEEEbiographynophoto}\n"), "x.tex")
    assert [d.lex.source[b.span.start:b.span.end] for b in _paras(d)] == ["Last words."]


def test_heading_titles_labels_and_levels():
    d = parse_tex(_wrap("\\section[Short]{\\label{sec:one}First heading:\\protect\\\\ The line\nbreak was forced}\n"
                        "Body one.\n\\subsection{Second\\label{sec:two}}\nBody two.\n\\paragraph{Run-in} Text of it.\n"
                        "\\subparagraph*{Deeper}\nDeep text.\n\\section{}\nEmpty title.\n"), "x.tex")
    assert [(s.title, s.label, s.level) for s in d.sections] == [
        ("First heading:\\protect\\\\ The line break was forced", "sec:one", 1), ("Second", "sec:two", 2),
        ("Run-in", None, 4), ("Deeper", None, 5), ("", None, 1)]
    assert d.sections[2].parent == 1 and d.sections[3].parent == 2 and d.sections[3].starred
    assert [d.lex.source[b.span.start:b.span.end] for b in _paras(d)][:3] == ["Body one.", "Body two.", "Text of it."]


def test_float_environments():
    envs = ["scheme", "chart", "graph", "algorithm", "listing", "video", "teaserfigure", "SCfigure", "wrapfigure",
            "sidewaysfigure", "sidewaystable", "figure*", "table*", "wraptable"]
    body = "".join(f"\\begin{{{e}}}{{r}}\\includegraphics{{g{i}}}\\caption{{Cap {i}.}}\\label{{f:{i}}}\\end{{{e}}}\n"
                   for i, e in enumerate(envs))
    d = parse_tex(_wrap("\\section{A}\nText.\n" + body +
                        "\\begin{figure}\\begin{wrapfigure}{r}\\caption{In.}\\end{wrapfigure}\\label{outer}\\end{figure}\n"),
                  "x.tex")
    got = [(f.kind, f.label) for f in d.floats]
    assert got[:len(envs)] == [("table" if "table" in e else "figure", f"f:{i}") for i, e in enumerate(envs)]
    assert len(d.floats) == len(envs) + 1 and d.floats[-1].label == "outer"
    assert all(f.caption is not None for f in d.floats) and _paras(d)[0].span.end < d.floats[0].span.start
