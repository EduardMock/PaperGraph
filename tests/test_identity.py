from papergraph.identity import Item, match_items
from papergraph.textnorm import text_hash


def it(key, text, group="g", ord=0): return Item(key, text_hash(text), text, group, ord)


def test_typo_keeps_id():
    m = match_items([it("s00001", "The barier is high in this system.")], [it("n0", "The barrier is high in this system.")])
    assert (m[0].old_id, m[0].how) == ("s00001", "fuzzy")


def test_move_keeps_id():
    m = match_items([it("s00001", "Same text.", "a")], [it("n0", "Same text.", "b")])
    assert (m[0].old_id, m[0].how) == ("s00001", "hash")


def test_identical_pair_in_order():
    old = [it("s00001", "All routes used heavy atoms.", "g", 0), it("s00002", "All routes used heavy atoms.", "g", 5)]
    new = [it("n0", "All routes used heavy atoms.", "g", 0), it("n1", "All routes used heavy atoms.", "g", 7)]
    assert [m.old_id for m in match_items(old, new)] == ["s00001", "s00002"]


def test_identical_pair_prefers_same_group():
    old = [it("s00001", "Same.", "a", 0), it("s00002", "Same.", "b", 0)]
    new = [it("n0", "Same.", "b", 0), it("n1", "Same.", "a", 0)]
    assert [m.old_id for m in match_items(old, new)] == ["s00002", "s00001"]


def test_one_to_one_and_new():
    old = [it("s00001", "Alpha beta gamma delta.")]
    new = [it("n0", "Alpha beta gamma delta."), it("n1", "Alpha beta gamma delta!"), it("n2", "Unrelated words entirely here.")]
    m = match_items(old, new)
    assert [x.old_id for x in m] == ["s00001", None, None] and m[2].how == "new"


def test_hint_and_history_passes():
    from papergraph.identity import Item, match_items
    old = [Item("a", "h1", "alpha", "f", 0), Item("b", "h2", "beta", "f", 1), Item("c", "h3", "gamma", "g", 2)]
    new = [Item("0", "n1", "xxxxxxxx", "f", 0), Item("1", "n2", "yyyyyyyy", "f", 1), Item("2", "n3", "zzzzzzzz", "g", 2)]
    got = match_items(old, new, hints={"n1": ["b"]}, history={"n2": {"a", "c"}, "n3": {"a"}})
    # n2 is an earlier text of a and c, but only a is in its file; n3 belonged to a, which is in another file
    assert [(m.old_id, m.how) for m in got] == [("b", "hint"), ("a", "history"), (None, "new")]
    two = match_items(old[:2], new[:1], history={"n1": {"a", "b"}})
    assert two[0].old_id is None                               # ambiguous: no guess
