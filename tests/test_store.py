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
