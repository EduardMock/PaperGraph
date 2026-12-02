from papergraph.texlex import Span, brace_errors, lex, line_of


def test_escaped_percent():
    lx = lex(r"10\% noise % c")
    assert len(lx.comments) == 1 and lx.comments[0].text == " c" and not lx.comments[0].full_line


def test_mask_keeps_length():
    src = "a % x\n% full\nb\n"
    lx = lex(src)
    assert len(lx.masked) == len(src)
    assert [i for i, c in enumerate(src) if c == "\n"] == [i for i, c in enumerate(lx.masked) if c == "\n"]
    assert lx.masked.startswith("a    ") and lx.comments[1].full_line


def test_line_of():
    lx = lex("a\nb\nc")
    assert [line_of(lx, 0), line_of(lx, 2), line_of(lx, 4)] == [1, 2, 3]


def test_stray_close():
    assert brace_errors("a} b", Span(0, 4)) == [(1, "unmatched-close")]
    assert brace_errors(r"a\} {b}", Span(0, 7)) == []
    assert brace_errors("{a", Span(0, 2)) == [(0, "unclosed-open")]


def test_verbatim_is_masked():
    from papergraph.texlex import lex
    src = ("A \\verb|\\end{document}| and \\verb*+%x+ end.\n\\begin{verbatim}\n\\section{Fake}\n% not a comment\n"
           "\\end{verbatim}\n\\begin{lstlisting}[x]\n\\cite{fake}\n\\end{lstlisting}\n\\begin{comment}\n\\label{f}\n"
           "\\end{comment}\nAfter % real\n")
    lx = lex(src)
    assert len(lx.masked) == len(src) and lx.masked.count("\n") == src.count("\n")
    for bad in ("end{document}", "%x", "Fake", "not a comment", "fake", "label"):
        assert bad not in lx.masked
    assert [c.text for c in lx.comments] == [" real"]
    assert len(lx.line_starts) == src.count("\n") + 1
    assert "\\begin{verbatim}" in lx.masked and "\\end{lstlisting}" in lx.masked
