from papergraph.textnorm import count_words, text_hash, to_plain


def test_hash_ignores_whitespace():
    assert text_hash("a  b\n") == text_hash("a b") != text_hash("a c")


def test_to_plain():
    assert to_plain(r"Kim et al.\ \cite{k} used $x^2$ in Section~\ref{s}.") == "Kim et al. used $x^2$ in Section ."
    assert to_plain(r"a} \textbf{b") != ""  # damaged input must not raise


def test_count_words():
    assert count_words(r"The 614 isomers \cite{a} --- are $x$ fine.") == 6
