from papergraph.anchors import Anchor, Resolution, make_anchor, resolve_anchor
from papergraph.texlex import Span

SRC = "Alpha one. The set is large. Beta two. The set is large. Gamma three."

def test_roundtrip():
    sp = Span(11, 28)
    assert resolve_anchor(make_anchor(SRC, sp, "m.tex", None, "abc", 1, context=12), SRC) == Resolution("exact-global", sp, 100.0)

def test_duplicate_disambiguated():
    second = Span(SRC.rindex("The set"), SRC.rindex("The set") + 17)
    assert resolve_anchor(make_anchor(SRC, second, "m.tex", None, "abc", 1, context=12), SRC).span == second

def test_section_first():
    sp = Span(11, 28)
    r = resolve_anchor(make_anchor(SRC, sp, "m.tex", "s", "abc", 1, context=12), SRC, section_span=Span(0, 30))
    assert r.status == "exact" and r.span == sp

def test_survives_edit_above():
    sp = Span(11, 28); a = make_anchor(SRC, sp, "m.tex", None, "abc", 1, context=12)
    assert resolve_anchor(a, "New lead sentence. " + SRC).span == Span(30, 47)

def test_fuzzy():                                            # the edited sentence's exact twin must not capture the anchor
    sp = Span(11, 28); a = make_anchor(SRC, sp, "m.tex", None, "abc", 1, context=12)
    r = resolve_anchor(a, SRC.replace("The set is large. Beta", "The set is larger. Beta"))
    assert r.status == "fuzzy" and r.score >= 85.0

def test_ambiguous_orphaned():
    two = "X. Same text here. X. Same text here. X."
    a = Anchor("m.tex", "Same text here.", "X. ", " X.", None, "abc", 1)
    assert resolve_anchor(a, two) == Resolution("orphaned", None, 0.0)

def test_deleted():
    a = make_anchor(SRC, Span(11, 28), "m.tex", None, "abc", 1, context=12)
    assert resolve_anchor(a, "Completely different content here.").span is None
