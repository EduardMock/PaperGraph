from papergraph.textnorm import count_words, text_hash, to_plain


def test_hash_ignores_whitespace():
    assert text_hash("a  b\n") == text_hash("a b") != text_hash("a c")


def test_to_plain():
    assert to_plain(r"Kim et al.\ \cite{k} used $x^2$ in Section~\ref{s}.") == "Kim et al. used $x^2$ in Section [ref]."
    assert to_plain(r"a} \textbf{b") != ""  # damaged input must not raise


def test_count_words():
    assert count_words(r"The 614 isomers \cite{a} --- are $x$ fine.") == 6


def test_to_plain_display_math():
    out = to_plain(r"$x$ C--N \AA{} $$E = mc^2$$ then \[ x = \frac{a}{b} \\ y \] and "
                   r"\begin{align*} a &= b \\ c &= d \end{align*} R\&D \textbf{bold} {x}.")
    assert out == "$x$ C–N Å [equation] then [equation] and [equation] R&D bold x."


def test_line_break_is_not_display_math():
    out = to_plain(r"a \\[2pt] b then \[ x \] c")
    assert "b then" in out and "[equation]" in out


def test_text_wrappers_keep_their_argument():
    assert to_plain(r"Bonds in \texttt{mmbw\_ph} and \mbox{C--N} are kept.") == "Bonds in mmbw_ph and C–N are kept."


def test_author_text_macros_are_written_out():
    from papergraph.textnorm import text_macros
    src = "\\newcommand{\\pcc}{SeedSort}\n\\newcommand{\\TODO}[1]{\\textbf{#1}}\n\\renewcommand{\\figurename}{\\small{Fig.}}\n"
    macros = text_macros(src)
    assert macros == {"pcc": "SeedSort"}
    assert to_plain(r"Here we present \pcc{}, a toolkit; \pcc treats \pccx as unknown.", macros) == "Here we present SeedSort, a toolkit; SeedSort treats as unknown."


def test_refs_logos_and_spacing():
    assert to_plain(r"See Fig.~\ref{f}, Eq.~(\eqref{e}) and p.~\pageref{p}.") == "See Fig. [ref], Eq. ([ref]) and p. [ref]."
    assert to_plain(r"\citeauthor{k} (\citeyear{k}) showed it \citep[e.g.][p.~3]{k}.") == "[author] ([year]) showed it."
    assert to_plain(r"Typeset with \LaTeX\ and \LaTeXe{}, \TeX{} and \BibTeX.") == "Typeset with LaTeX and LaTeX2e, TeX and BibTeX."
    assert to_plain(r"3rd~ed.\hskip 1em plus 0.5em minus 0.4em\relax Harlow \hfill mds \vspace*{2pt}end") == \
        "3rd ed. Harlow mds end"
