import pytest

from papergraph.guards import anchors, check_anchors, check_encoding, check_structure, project_macros

MACROS = project_macros(["\\newcommand{\\tool}{X}\n\\def\\old#1{#1}\n\\DeclareRobustCommand*{\\dr}{y}\n% \\newcommand{\\no}{z}\n"
                         "\\renewcommand\\bare{b}\\providecommand{\\prov}[1]{p}"])


def test_project_macros():
    assert MACROS == {"tool", "old", "dr", "bare", "prov"}


@pytest.mark.parametrize("old, new, reason", [
    ("We cite \\citep[p.~2]{a, b}.", "We cite \\citep{a}.", "dropped citation b"),
    ("See it.", "See \\cref{sec:x}.", "added reference sec:x"),
    ("See \\hyperref[sec:x]{here}.", "See here.", "dropped reference sec:x"),
    ("\\tool{} sorts.", "It sorts.", "dropped project macro \\tool"),
    ("A \\label{x}.", "A.", "dropped label x"),
    ("A \\includegraphics[width=1cm]{f}.", "A.", "dropped graphic f"),
    ("A \\begin{equation}a\\end{equation}.", "A \\begin{equation}b\\end{equation}.", "dropped display equation"),
    ("A \\[ a \\\\[2pt] b \\].", "A \\[ a \\\\ b \\].", "dropped display equation"),
])
def test_anchor_changes(old, new, reason):
    assert reason in check_anchors(old, new, MACROS)[0]


def test_anchor_repeats_and_layout_are_no_change():
    old = "\\tool{} \\cite{a} \\begin{equation}\n a = b \n\\end{equation}"
    new = "\\tool{} \\cite{a} and \\cite{a} \\begin{equation}a=b\\end{equation} % \\cite{hidden}"
    assert check_anchors(old, new, MACROS) == ([], ["citation a used 1 -> 2 times"])
    assert anchors("x \\\\[2pt] y \\\\[2pt]", MACROS)["display equation"] == {}   # line breaks open no equation
    assert check_anchors("\\hyperref[a]{one}", "\\hyperref[a]{two}", MACROS) == ([], [])


@pytest.mark.parametrize("new, reason", [
    ("a {b", "unbalanced braces"), ("a\n\nb", "contains a blank line, which would split the unit"),
    ("a\n \t\nb", "contains a blank line, which would split the unit"),
    ("\\section{A} b", "contains a heading command"), ("a \\begin{figure}x\\end{figure}", "contains a float environment"),
    ("\\begin{a}\\begin{b}\\end{a}\\end{b}", "\\begin and \\end do not pair up"),
    ("a \\input{x}", "contains an include command"), ("a \\end{document}", "contains a command that ends the document"),
    ("a \\endinput", "contains a command that ends the document"),
    ("a % note", "the text starts or ends with a comment, \\verb or white space"),
    ("% note\na", "the text starts or ends with a comment, \\verb or white space"),
    ("\\begin{itemize}\n\\end{itemize}", "contains a list without \\item"),
    ("a\\", "the text ends with a single backslash"), ("% only", "the text is empty; removing a unit is not supported"),
])
def test_structure(new, reason):
    assert reason in check_structure("old", new, "paragraph")


def test_a_paragraph_marker_stays_where_it_is():
    marker, reason = "% --- paragraph ---\n", "adds or drops a paragraph marker (`% --- paragraph ---`)"
    assert reason in check_structure("a", marker + "a", "paragraph") and reason in check_structure("a\n" + marker + "b", "a b", "paragraph")
    assert check_structure("a\n" + marker + "b", "c\n" + marker + "d", "paragraph") == []


def test_display_equations_keep_their_order():
    one, two = "\\begin{equation}a\\end{equation}", "\\begin{equation}b\\end{equation}"
    assert check_anchors(f"x {one} y {two}", f"x {two} y {one}", frozenset())[0] == ["changed the order of the display equations"]
    assert check_anchors(f"x {one} y {two}", f"z {one} {two}", frozenset()) == ([], [])


def test_structure_accepts():
    for ok in ("a \\{ b", "50\\% of {x}\n% inside\nmore", "\\begin{itemize}\n\\item a\n\\end{itemize}", "x \\verb|{| y", "a \\\\"):
        assert check_structure("old", ok, "paragraph") == []
    assert check_structure("a\n\nb", "c\n\nd", "abstract") == [] and check_structure("a", "c\n\nd", "abstract")


def test_encoding():
    assert check_encoding("a", "Å – 中") == [] and check_encoding("a", "a\ufffd") and check_encoding("a", "\udc80")
    assert check_encoding("a", "a\x00")
