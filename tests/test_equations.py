"""Labelled display equations as units: found, referred to, shown, never edited, and no other unit moves for them."""
import json

import pytest

import papergraph.sync as sync_mod
import papergraph.texparse as texparse
from papergraph.build import build_paper
from papergraph.commands import ProposeEdit, SetNote, SyncSnapshot, execute, raw_hash
from papergraph.gitmirror import CommitInfo, Mirror
from papergraph.invariants import check_invariants
from papergraph.lint import bind_units, lint_docs
from papergraph.serve import graph_data, panel_data
from papergraph.store import current_units, unit_raw
from papergraph.texparse import parse_tex
from papergraph.vault.render import owner_of, render_vault, split_notes
from helpers import snap
from roundtrip import PEP, db, edit, propose, state, uid

ALIGN = "\\begin{align}\n a &= b \\label{eq:one}\\\\\n c &= d \\label{eq:two}\n\\end{align}"


def _doc(body, name="main.tex"):
    return parse_tex("\\begin{document}\n" + body + "\n\\end{document}\n", name)


def _eq(conn, label="eq:d"):
    return next(u for u in current_units(conn, "equation") if u["label"] == label)


# ---------------------------------------------------------------- parser

def test_labels_and_span():
    d = _doc("\\section{A}\nText\n" + ALIGN + "\nmore.\n\n\\begin{subequations}\\label{eq:s}\n"
             "\\begin{equation}x\\label{eq:sa}\\end{equation}\n\\end{subequations}\n")
    assert [e.labels for e in d.equations] == [["eq:one", "eq:two"], ["eq:s", "eq:sa"]]     # the outermost environment
    e = d.equations[0]
    assert d.lex.source[e.span.start:e.span.end] == ALIGN and e.line == 4 and e.section == 0


@pytest.mark.parametrize("body", [
    "\\begin{equation}x\\end{equation}", "\\[ x \\]", "\\begin{equation}x\\label{}\\end{equation}",
    "% \\begin{equation}x\\label{eq:c}\\end{equation}", "\\begin{equation}x\\label{eq:u}\n\\section{B}\nText."])
def test_no_unit_without_a_label_or_an_end(body):
    assert _doc("\\section{A}\nText " + body + "\n").equations == []


def test_unclosed_equation_does_not_eat_the_next():
    d = _doc("\\begin{equation}x\\label{eq:u}\n\n\\begin{equation}y\\label{eq:v}\\end{equation}\n")
    assert [e.labels for e in d.equations] == [["eq:v"]]


def test_equations_leave_the_blocks_alone(mini_dir, monkeypatch):
    text = (mini_dir / "main.tex").read_text()
    new = parse_tex(text, "main.tex", abstract_macro="normalsize")
    monkeypatch.setattr(texparse, "_equations", lambda *a: [])
    old = parse_tex(text, "main.tex", abstract_macro="normalsize")
    assert new.equations and new.blocks == old.blocks and new.labels == old.labels


@pytest.mark.parametrize("line", ["\\IfFileExists{sections/simulation}{\\input{sections/simulation}}{}",
                                  "\\IfFileExists{x.tex}{\\clearpage\\input{x}}{}", "\\InputIfFileExists{x}{}{}"])
def test_file_test_is_no_paragraph(line):
    d = _doc("\\section{A}\nText.\n\n" + line + "\n\nMore.\n")
    assert [d.lex.source[b.span.start:b.span.end] for b in d.blocks] == ["Text.", "More."]


def test_prose_in_a_file_test_is_kept():
    d = _doc("\\section{A}\n\\IfFileExists{x}{}{The file is missing.}\n")
    assert [len(b.sentences) for b in d.blocks] == [1]


# ---------------------------------------------------------------- store and identity

def test_unit_and_resolved_references(conn, paper, mini_dir):
    t = (mini_dir / "main.tex").read_text()
    snap(conn, t.replace("Peptides cluster cleanly", "Peptides follow Eq.~\\eqref{eq:d}"), "a1")
    e = _eq(conn)
    methods = next(u for u in current_units(conn, "section") if u["slug"] == "sec-methods")
    assert e["parent_id"] == methods["id"] and e["slug"] == "eq-d"
    assert json.loads(e["extra"])["raw"].startswith("\\begin{equation}\\label{eq:d}") and unit_raw(conn, e["id"]) is None
    concl = next(u for u in current_units(conn, "paragraph") if "follow Eq" in u["text_plain"])
    assert (concl["id"], e["id"], "ref") in {(x["source"], x["target"], x["kind"]) for x in graph_data(conn, paper)["edges"]}


def test_second_label_resolves(conn, paper):
    snap(conn, "\\begin{document}\n\\section{A}\nText\n" + ALIGN + "\nend.\n\nSee \\eqref{eq:two}.\n\\end{document}\n", "a1")
    e, see = _eq(conn, "eq:one"), current_units(conn, "paragraph")[-1]
    assert [(x["source"], x["target"]) for x in graph_data(conn, paper)["edges"]] == [(see["id"], e["id"])]


def test_id_follows_the_label(conn, mini_dir):
    t = (mini_dir / "main.tex").read_text()
    snap(conn, t, "a1")
    old = _eq(conn)["id"]
    snap(conn, t.replace("d = a + b,", "d = a - b + c,").replace("\\section{Methods}", "New text.\n\n\\section{Methods}"), "a2", "a1")
    assert _eq(conn)["id"] == old


def test_equation_label_moves_no_slug(conn):
    snap(conn, "\\begin{document}\n\\section{A}\nx \\begin{equation}y\\label{same}\\end{equation}\n\n\\section{Same}\nz.\n\\end{document}\n", "a1")
    assert [u["slug"] for u in current_units(conn, "section")] == ["a", "same"] and _eq(conn, "same")["slug"] == "same"


def test_old_store_upgrades_on_sync(cfg, monkeypatch):
    """A store written before equations were units: the next sync adds them, every old unit stays as it is."""
    keep = "SELECT id, kind, text_hash, slug, parent_id, label, start_off, end_off FROM units WHERE retired_snapshot IS NULL AND kind != 'equation' ORDER BY id"
    with monkeypatch.context() as m:
        m.setattr(texparse, "_equations", lambda *a: [])
        m.setattr(sync_mod, "TEXT_VERSION", "5")
        sync_mod.sync_paper(cfg, "MINI")
    conn = db(cfg)
    before = [tuple(r) for r in conn.execute(keep)]
    findings = [tuple(r) for r in conn.execute("SELECT fp, status, unit_id FROM findings ORDER BY fp")]
    execute(conn, SetNote(before[0][0], "kept", None), "author", "cli")
    assert current_units(conn, "equation") == []
    sync_mod.sync_paper(cfg, "MINI")
    assert [tuple(r) for r in conn.execute(keep)] == before and "eq:d" in [u["label"] for u in current_units(conn, "equation")]
    assert [tuple(r) for r in conn.execute("SELECT fp, status, unit_id FROM findings ORDER BY fp")] == findings
    assert check_invariants(conn, cfg.vault_path("MINI"), Mirror(cfg.mirror_path("MINI")), cfg.papers["MINI"], cfg.state_dir) == []
    ids = [u["id"] for u in current_units(conn, "equation")]
    sync_mod.sync_paper(cfg, "MINI")
    assert [u["id"] for u in current_units(conn, "equation")] == ids


def test_finding_stays_on_the_paragraph(conn):
    src = "\\begin{document}\n\\section{A}\\label{a}\n\\begin{equation}x\\label{eq:x}\\end{equation}\nwhere where x is one.\n\\end{document}\n"
    d = parse_tex(src, "main.tex")
    execute(conn, SyncSnapshot(CommitInfo("a1", None, "a", "node", "2026-12-02T10:00:00Z", "m"), (d,), frozenset()), "system", "system")
    para, eq = current_units(conn, "paragraph")[0], _eq(conn, "eq:x")
    assert para["start_off"] == eq["start_off"]
    assert {f.key.split("|")[0] for f in bind_units(conn, lint_docs([d], frozenset())) if f.rule == "word-repeated"} == {para["id"]}


# ---------------------------------------------------------------- vault and web app

def test_note(conn, paper, mini_dir):
    snap(conn, (mini_dir / "main.tex").read_text().replace("Peptides cluster cleanly", "Peptides follow Eq.~\\eqref{eq:d}"), "a1")
    e = _eq(conn)
    execute(conn, SetNote(e["id"], "check the sign", None), "author", "cli")
    files = render_vault(conn, paper)
    gen, body = split_notes(files["wiki/equations/eq-d.md"])
    assert body == "check the sign" and "type: paper-equation" in gen and "d = a + b," in gen
    assert "wiki/sections/sec-conclusion" in gen.split("## Referenced by")[1]
    assert "[[wiki/equations/eq-d" in files["wiki/sections/sec-methods.md"]
    assert owner_of("wiki/equations/eq-d.md", conn, paper.main) == e["id"]


def test_served_with_its_latex(synced_cfg):
    conn = db(synced_cfg)
    u = panel_data(conn, synced_cfg.papers["MINI"], _eq(conn)["id"], Mirror(synced_cfg.mirror_path("MINI")))
    assert u["tex"].startswith("\\begin{equation}")


# ---------------------------------------------------------------- round trip

def test_not_editable(built):
    conn = db(built)
    raw = json.loads(_eq(conn)["extra"])["raw"]
    r = execute(conn, ProposeEdit(_eq(conn)["id"], raw + " ", raw_hash(raw), "cli", False), "author", "cli")
    assert r.status == "rejected"


def test_edit_around_an_equation_keeps_its_id(built, repos):
    conn = db(built)
    before, u = _eq(conn)["id"], uid(built, "The distance is")
    raw = unit_raw(conn, u)
    assert build_paper(built, "MINI").code == 0
    e = propose(built, u, raw.replace("The distance is", "We define the distance as"))
    assert build_paper(built, "MINI").code == 0 and edit(built, e)["status"] == "applied"
    assert _eq(db(built))["id"] == before
    # the equation itself still needs `allow anchors`
    gate = state(built, repos)[0]
    e = propose(built, u, unit_raw(db(built), u).replace("a + b", "a - b"))
    assert build_paper(built, "MINI").code == 1 and edit(built, e)["status"] == "rejected"
    assert state(built, repos)[0] == gate


@pytest.mark.parametrize("old, new, left", [("\\label{eq:d}", "\\label{eq:e}", ["eq:e"]), ("\\label{eq:d}", "", [])])
def test_allowed_label_change_passes_the_identity_gate(built, old, new, left):
    conn = db(built)
    u = uid(built, "The distance is")
    others = [r["id"] for r in current_units(conn) if r["kind"] != "equation"]
    e = propose(built, u, unit_raw(conn, u).replace(old, new), allow=True)
    r = build_paper(built, "MINI")
    assert r.code == 0 and edit(built, e)["status"] == "applied", r.lines
    conn = db(built)
    assert [x["label"] for x in current_units(conn, "equation") if x["file"] == "main.tex"] == left
    assert [x["id"] for x in current_units(conn) if x["kind"] != "equation"] == others
    assert uid(built, PEP) in others
