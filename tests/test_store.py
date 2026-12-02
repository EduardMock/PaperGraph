import json

from helpers import snap
from papergraph.store import current_sentences, current_units, search


def test_first_snapshot_counts(conn, mini_dir):
    st = snap(conn, (mini_dir / "main.tex").read_text(), "a1")
    assert len(current_units(conn, "section")) == 7 and len(current_units(conn, "paragraph")) == 6
    assert len(current_units(conn, "figure")) == 1 and st.sentences_new == 12 and len(current_sentences(conn)) == 12
    assert conn.execute("SELECT count(*) FROM todos").fetchone()[0] == 7
    assert [r["slug"] for r in current_units(conn, "section")][:2] == ["introduction", "sec-methods"]


def test_same_text_new_sha(conn, mini_dir):
    t = (mini_dir / "main.tex").read_text(); snap(conn, t, "a1"); st = snap(conn, t, "a2", "a1")
    assert (st.units_new, st.units_retired, st.sentences_new, st.sentences_retired) == (0, 0, 0, 0)


def test_typo_keeps_sentence_id(conn, mini_dir):
    t = (mini_dir / "main.tex").read_text(); snap(conn, t, "a1")
    ids = {r["id"] for r in current_sentences(conn)}
    snap(conn, t.replace("similar frames", "similiar frames"), "a2", "a1")
    assert {r["id"] for r in current_sentences(conn)} == ids


def test_splice_keeps_ids(conn, mini_dir):
    t = (mini_dir / "main.tex").read_text(); snap(conn, t, "a1")
    st = snap(conn, t.replace("\n\n\\subsection{Catalyst}\n", " "), "a2", "a1")     # heading lost, two paragraphs joined
    assert st.sentences_retired == 0 and len(current_units(conn, "section")) == 6


def test_moved_paragraph_and_duplicate_keep_ids(conn):                              # Review Focus 1
    a = "\\section{A}\\label{a}\nAll routes used heavy atoms. First unique here.\n\n\\section{B}\\label{b}\nAll routes used heavy atoms. Second unique here.\n"
    b = "\\section{A}\\label{a}\nAll routes used heavy atoms. Second unique here.\n\n\\section{B}\\label{b}\nAll routes used heavy atoms. First unique here.\n"
    snap(conn, a, "a1"); before = {r["text_plain"] + "|" + str(r["ord"]) + "|" + r["unit_id"]: r["id"] for r in current_sentences(conn)}
    snap(conn, b, "a2", "a1"); after = current_sentences(conn)
    by_text = lambda t: [r["id"] for r in after if r["text_plain"] == t]
    assert len(by_text("All routes used heavy atoms.")) == 2 and len(set(r["id"] for r in after)) == 4
    assert set(r["id"] for r in after) == set(before.values())


def test_refs_resolved(conn, mini_dir):
    snap(conn, (mini_dir / "main.tex").read_text(), "a1")
    assert conn.execute("SELECT count(*) FROM refs WHERE kind='ref' AND resolved=1").fetchone()[0] == 2


def test_search_cite_key_and_dormant(conn, mini_dir):
    snap(conn, (mini_dir / "main.tex").read_text(), "a1")
    assert any("LDA" in r["snippet"] for r in search(conn, "fisher1936"))
    assert [r["kind"] for r in search(conn, "35 clusters")] == ["dormant"]


def test_event_payload_has_no_text(conn, mini_dir):
    snap(conn, (mini_dir / "main.tex").read_text(), "a1")
    p = conn.execute("SELECT payload FROM events").fetchone()[0]
    assert "Clustering" not in p and json.loads(p)["sha"] == "a1"


def test_insert_above_and_move_paragraph_rebinds_offsets(conn, mini_dir):
    from papergraph.texlex import lex
    from papergraph.textnorm import text_hash
    t = (mini_dir / "main.tex").read_text(); snap(conn, t, "a1")
    before = {r["id"]: r for r in current_sentences(conn)}
    secs = {u["slug"]: u["id"] for u in current_units(conn, "section")}
    moved = "Peptides cluster cleanly \\TODO{cite data}.\n"
    para = next(u for u in current_units(conn, "paragraph") if u["parent_id"] == secs["sec-conclusion"])
    t2 = (t.replace("\\section{Introduction}\n", "\\section{Introduction}\nA new opening sentence sits here.\n\n")
           .replace(moved, "")
           .replace("\n% \\subsection{Old system}", "\n" + moved + "\n% \\subsection{Old system}"))
    assert t2.count(moved) == 1 and t2 != t
    st = snap(conn, t2, "a2", "a1")
    assert st.sentences_retired == 0 and st.sentences_new == 1
    after = {r["id"]: r for r in current_sentences(conn)}
    assert set(before) <= set(after)
    lx = lex(t2)
    for sid, old in before.items():
        s = after[sid]
        assert s["start_off"] != old["start_off"]
        assert s["anchor_exact"] == t2[s["start_off"]:s["end_off"]]
        assert s["text_hash"] == text_hash(lx.masked[s["start_off"]:s["end_off"]]) == old["text_hash"]
    unit = conn.execute("SELECT * FROM units WHERE id=?", (para["id"],)).fetchone()
    assert unit["retired_snapshot"] is None and unit["parent_id"] == secs["sec-methods"]
    assert unit["start_off"] == t2.index(moved)


def test_multi_file_snapshot(conn):
    from papergraph.commands import SyncSnapshot, execute
    from papergraph.gitmirror import CommitInfo
    from test_texparse import _project
    docs = _project()
    execute(conn, SyncSnapshot(CommitInfo("m1", None, "a", "node", "2026-12-02T10:00:00Z", "x"), tuple(docs),
                               frozenset()), "system", "system")
    secs = {u["title"]: u for u in current_units(conn, "section")}
    assert secs["Deep"]["parent_id"] == secs["Introduction"]["id"] and secs["Deep"]["file"] == "sec/deep.tex"
    assert secs["Details"]["parent_id"] == secs["Methods"]["id"]
    rows = conn.execute("SELECT kind, file, title, parent_id, words FROM units WHERE retired_snapshot IS NULL ORDER BY ord").fetchall()
    order = [r["title"] for r in rows if r["kind"] == "section"]
    assert order == ["Introduction", "Deep", "Methods", "Details"]       # reading order across files
    orphan = next(r for r in rows if r["kind"] == "paragraph" and r["file"] == "sec/details.tex"
                  and r["parent_id"] == secs["Methods"]["id"])
    assert orphan["words"] == 4 and secs["Introduction"]["words"] == 11   # own text + heading-less text of deep
    assert conn.execute("SELECT resolved FROM refs WHERE target='sec:d'").fetchone()[0] == 1   # across files
    parts = json.loads(conn.execute("SELECT value FROM meta WHERE key='docs'").fetchone()[0])
    assert [p["file"] for p in parts] == [d.file for d in docs] and {p["part"] for p in parts} == {"main"}
