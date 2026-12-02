from papergraph.sentences import split_sentences
from papergraph.texlex import Span


def spans(text): return [text[s.start:s.end] for s in split_sentences(text, Span(0, len(text)))]


def test_et_al():
    assert len(spans(r"Kim et al.\ \cite{k} used X. Next one.")) == 2


def test_equation_inside():
    t = "The distance is\n\\begin{equation}\nd = a + b,\n\\end{equation}\nwhere a is 1. Then B."
    out = spans(t)
    assert len(out) == 2 and "where" in out[0] and out[1] == "Then B."


def test_equation_ending_with_stop_ends_sentence():
    t = "We define\n\\begin{equation}\nd = a.\n\\end{equation}\nThis is used later."
    assert len(spans(t)) == 2


def test_decimal():
    assert len(spans("It has 1.34 million frames. B.")) == 2


def test_tiling():
    t = "A one. B two?  C three!\nD four"
    assert "".join("".join(spans(t)).split()) == "".join(t.split())
    assert len(spans(t)) == 4


def test_paper_patterns():                                   # Review Focus 2
    t = (r"Bonds within 1~\AA{} of \texttt{mmbw\_ph} are kept, e.g.\ for C$'$. "
         r"The set has 40\,048 frames (Fig.~2). See Eq.~3 and Refs.~4 vs.\ 5.")
    assert len(spans(t)) == 3                                # "...C$'$." | "...(Fig.~2)." | "See Eq.~3 ... vs.\ 5."


def test_empty():
    assert split_sentences("   \n ", Span(0, 5)) == []


# Extra cases beyond the brief.

def test_more_paper_patterns():
    t = (r"As \textit{et al.} showed, see Fig.~\ref{x} and Eq.~(\ref{y}), the cutoff is \SI{1.5}{\angstrom}. "
         r"We use DFT, i.e., PBE, and e.g. B3LYP with $r = 0.85$ \cite{a,b}. "
         r"This follows Ref.~\cite{c} (see Sec.~\ref{s}). Done \ref{z}).")
    out = spans(t)
    assert len(out) == 4
    assert out[0].endswith(r"\angstrom}.") and out[1].endswith(r"\cite{a,b}.")
    assert out[3] == r"Done \ref{z})."


def test_inline_math_and_display_bracket():
    t = r"Let $a. B$ hold. We have \[ x = 1. Y \] and more. Then end."
    assert spans(t) == [r"Let $a. B$ hold.", r"We have \[ x = 1. Y \] and more.", "Then end."]


def test_subspan_offsets():
    t = "xx A one. B two. yy"
    out = split_sentences(t, Span(3, 16))
    assert [t[s.start:s.end] for s in out] == ["A one.", "B two."]


def test_unbalanced_braces_do_not_suppress_boundaries():
    assert len(spans("A } one. B two. C three.")) == 3
    assert len(spans("A {broken one. B two.\n\nC three. D four.")) == 3


def test_unclosed_environment_is_ignored():
    assert len(spans("A \\begin{equation} x. B two. C three.")) == 3


def test_display_body_ending_with_label():
    t = "We define\n\\begin{align*}\nd &= a. \\label{eq:d}\\\\\n\\end{align*}\nThis is used. Later."
    assert len(spans(t)) == 3


def test_comment_line_inside_sentence_is_not_blank():
    from papergraph.texlex import lex
    from papergraph.texparse import parse_tex
    src = "This is a sentence that\n% old wording\ncontinues here."
    lx = lex(src)
    assert len(split_sentences(lx.masked, Span(0, len(src)), lx.source)) == 1
    doc = parse_tex("\\begin{document}\n\\section{A}\n" + src + "\n\\end{document}\n", "main.tex")
    assert [len(b.sentences) for b in doc.blocks] == [1]
