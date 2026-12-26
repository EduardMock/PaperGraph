"""Accepted bullet versions, the record of a rendering and the state computed from both."""
import asyncio
import collections
import dataclasses
import gzip
import itertools
import json
import re
import sqlite3
from pathlib import Path

import pytest

from papergraph.build import build_paper
from papergraph.cli import main
from papergraph.commands import (AcceptBullets, DecideEdit, ProposeEdit, RecordRendering, SetBullets, SetNote, execute,
                                 raw_hash)
from papergraph.db import OLD_BASE, connect, exact_digest
from papergraph.dependencies import rendering_state, rendering_states, unit_dependencies
from papergraph.prepare import prepare_paper
from papergraph.query import unit_data
from papergraph.store import bullet_versions, unit_raw
from papergraph.sync import sync_paper
from papergraph.textnorm import text_hash
from papergraph.vault.render import read_regions
from gitutil import git
from roundtrip import CAT, PEP, db, edit, note, propose, report, uid, update, work

OLD, NEW = "- the peptides cluster", "- the peptides do not cluster"
PROSE = "Peptides form \\TODO{cite data} clean clusters."


def run(cfg, cmd):
    r = execute(db(cfg), cmd, "author", "cli")
    return r.status, r.reason


def cli(cfg, *args):
    return main(["--config", str(cfg.root / "config.toml"), *args])


def accept(cfg, u, body):
    run(cfg, SetBullets(u, body, None))
    return run(cfg, AcceptBullets(u, exact_digest(body)))


def rendering_of(cfg, edit_id, **changes) -> RecordRendering:
    """The record of an edit as a build makes it."""
    conn = db(cfg)
    e = conn.execute("SELECT * FROM edits WHERE id=?", (edit_id,)).fetchone()
    fields = dict(unit_id=e["unit_id"], bullet_version=bullet_versions(conn, e["unit_id"])[-1]["version"],
                  source_base=e["base_hash"], dependencies=unit_dependencies(conn, e["unit_id"], e["new_tex"]),
                  style="plain", style_digest="s1", procedure_digest="p1", candidate_digest=exact_digest(e["new_tex"]),
                  review="passed", reviewer="agent", edit_id=edit_id, commit_sha=git(work(cfg), "rev-parse", "HEAD"))
    return RecordRendering(**{**fields, **changes})


def render_all(cfg, new=None):
    """Accept bullets for the units, build a new text for each and record it."""
    conn = db(cfg)
    if new is None:   # every paragraph; the text gets a word that keeps what the tests look for
        new = {u: re.sub(r"(?<=[\w}])(?=\.(?:\s|$)|\n)", " indeed", unit_raw(conn, u), count=1) for u in rendering_states(conn)
               if unit_raw(conn, u)}
    for u in new:
        if not bullet_versions(conn, u):
            assert accept(cfg, u, f"- bullet of {u}")[0] == "applied"
    ids = [propose(cfg, u, text) for u, text in new.items()]
    r = build_paper(cfg, "MINI")
    assert r.code == 0, r.lines
    for i in ids:
        assert run(cfg, rendering_of(cfg, i)) == ("applied", None)
    sync_paper(cfg, "MINI")


@pytest.fixture
def one(built):
    """One paragraph rendered from accepted bullets."""
    u = uid(built, PEP)
    accept(built, u, OLD)
    render_all(built, {u: PROSE})
    return built, u


def state(cfg, u, **asked):
    s = rendering_state(db(cfg), u, **asked)
    return s["state"], s["reasons"], s["replaceable"]


def source(cfg, repos, old, new):
    text = (work(cfg) / "main.tex").read_text()
    assert text.count(old) == 1
    update(cfg, repos, "main.tex", text.replace(old, new).encode())


# ---------------------------------------------------------------- accepted versions and their digest

def test_exact_digest():
    assert exact_digest("a\r\nb\rc") == exact_digest("a\nb\nc")
    swallowed, whole = "- a % note\n- b", "- a % note - b"
    assert text_hash(swallowed) == text_hash(whole) and exact_digest(swallowed) != exact_digest(whole)
    assert exact_digest("a  b") != exact_digest("a b") and exact_digest("a\n") != exact_digest("a")


def test_versions_are_immutable_and_restorable(one):
    cfg, u = one
    first = bullet_versions(db(cfg), u)
    assert [(v["version"], v["body"], v["digest"], v["accepted_by"]) for v in first] == [(1, OLD, exact_digest(OLD), "author")]
    assert first[0]["accepted_at"] and first[0]["sha"]
    run(cfg, SetBullets(u, NEW, None))
    assert state(cfg, u) == ("stale", ["bullets-changed"], False)     # not accepted: nothing to write from
    run(cfg, SetBullets(u, OLD, None))                         # restored: the digest of version 1, current again
    assert state(cfg, u) == ("current", [], True) and unit_data(db(cfg), cfg.papers["MINI"], u)["accepted"] == "yes"
    assert run(cfg, AcceptBullets(u, exact_digest(OLD))) == ("noop", "already accepted as version 1")
    assert accept(cfg, u, NEW)[0] == "applied"
    run(cfg, SetBullets(u, OLD, None))                         # superseded: the author has to accept it again
    s = rendering_state(db(cfg), u)
    assert (s["state"], s["accepted"], s["bullet_version"]) == ("stale", "stale", 2)
    assert accept(cfg, u, OLD)[0] == "applied" and state(cfg, u)[0] == "current"
    assert [v["body"] for v in bullet_versions(db(cfg), u)] == [OLD, NEW, OLD] and bullet_versions(db(cfg), u)[0] == first[0]
    conn = db(cfg)
    for table in ("bullet_versions", "renderings"):
        for sql in (f"UPDATE {table} SET seq=0", f"DELETE FROM {table}"):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(sql)
            conn.rollback()


def test_replace_does_not_replace_a_stored_row(one):
    """INSERT OR REPLACE deletes without a DELETE trigger, unless recursive triggers are on: also on a plain connection."""
    cfg, u = one
    plain = sqlite3.connect(cfg.db_path("MINI"))
    for conn in (db(cfg), plain):
        for table, change in (("bullet_versions", {"body": "- other"}), ("bullet_versions", {"version": 7}),
                              ("bullet_versions", {"seq": 99999}), ("renderings", {"review": "x"}), ("renderings", {"id": 77}),
                              ("renderings", {"edit_id": "e9999"}), ("events", {"payload": "{}"})):
            cur = conn.execute(f"SELECT * FROM {table} ORDER BY rowid LIMIT 1")
            row = {**dict(zip([c[0] for c in cur.description], cur.fetchone())), **change}
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                conn.execute(f"INSERT OR REPLACE INTO {table}({', '.join(row)}) VALUES({', '.join('?' * len(row))})", (*row.values(),))
            conn.rollback()
    assert bullet_versions(db(cfg), u)[0]["body"] == OLD and state(cfg, u)[0] == "current"


def test_an_edit_needs_the_exact_source_text(built, repos):
    """White space can decide what LaTeX prints: here a word that was in a comment comes back."""
    old = "The runs at many different temperatures do % note\nnot\nshow a change in viscosity."
    new = old.replace("note\nnot", "note not")
    source(built, repos, PEP, old)
    u = uid(built, "The runs at")
    assert accept(built, u, "- no change")[0] == "applied" and state(built, u)[2]
    waits = propose(built, u, "The viscosity does not change.")
    source(built, repos, old, new)
    assert uid(built, "The runs at") == u and text_hash(old) == text_hash(new) and raw_hash(old) != raw_hash(new)
    assert db(built).execute("SELECT status FROM edits WHERE id=?", (waits,)).fetchone()[0] == "conflict"
    assert run(built, ProposeEdit(u, "The viscosity stays the same.", raw_hash(old), "cli")) == ("applied", "stale-base")
    s = rendering_state(db(built), u)
    assert not s["replaceable"] and {"author-edit", "conflict"} <= set(s["refused"])
    build_paper(built, "MINI")
    assert new in (work(built) / "main.tex").read_text()


def test_cleared_bullets_keep_an_edit_from_before(built):
    u = uid(built, PEP)
    run(built, SetBullets(u, OLD, None))
    run(built, SetBullets(u, "", exact_digest(OLD)))
    assert run(built, SetBullets(u, NEW, exact_digest(OLD))) == ("applied", "stale-base")   # started from bullets that are gone
    body = db(built).execute("SELECT body FROM bullets WHERE unit_id=?", (u,)).fetchone()[0]
    assert body.startswith(NEW) and body != NEW                # no text is lost, and it is not taken for the scientific record
    assert run(built, AcceptBullets(u, exact_digest(body))) == ("rejected", "the bullets hold two versions after a conflict; keep one of them")
    assert accept(built, u, NEW)[0] == "applied"


def test_commands_use_the_exact_digest(built):
    u = uid(built, PEP)
    run(built, SetBullets(u, "- a % note\n- b", None))
    assert run(built, AcceptBullets(u, exact_digest("- a % note - b")))[0] == "rejected"
    assert run(built, SetBullets(u, "- c", exact_digest("- a % note - b"))) == ("applied", "stale-base")


def test_note_and_api_use_the_exact_digest(built):
    u, body = uid(built, PEP), "- a % note\n- b"
    accept(built, u, body)
    sync_paper(built, "MINI")
    d = unit_data(db(built), built.papers["MINI"], u)
    assert read_regions(note(built, u).read_text())[0]["bullets"][0] == d["bullets_base"] == exact_digest(body)
    assert "accepted=yes" in note(built, u).read_text() and d["accepted"] == "yes"
    p = note(built, u)
    p.write_text(p.read_text().replace(body, "- a % note - b"))   # only a line break: the writer has to notice it
    sync_paper(built, "MINI")
    d = unit_data(db(built), built.papers["MINI"], u)
    assert (d["bullets"], d["accepted"]) == ("- a % note - b", "stale") and "accepted=stale" in p.read_text()


def test_source_lines_of_bullets_are_kept_byte_for_byte(built):
    """`% src:` names the sheet entries of a bullet; it is part of what the author accepts."""
    u = uid(built, PEP)
    body = "- The rate is 40 % lower.\n  % src: N3, F1b\n- **Limit** ten cations\n    % src: author"
    assert accept(built, u, body)[0] == "applied"
    sync_paper(built, "MINI")
    p = note(built, u)
    assert read_regions(p.read_text())[0]["bullets"][1] == body + "\n" and "accepted=yes" in p.read_text()
    p.write_text(p.read_text() + "a remark\n")                 # the note is read again
    sync_paper(built, "MINI")
    d = unit_data(db(built), built.papers["MINI"], u)
    assert (d["bullets"], d["accepted"], bullet_versions(db(built), u)[0]["body"]) == (body, "yes", body)
    p.write_text(p.read_text().replace("N3, F1b", "N4, F1b"))
    sync_paper(built, "MINI")
    assert unit_data(db(built), built.papers["MINI"], u)["accepted"] == "stale"


def test_split_needs_a_new_assignment_and_acceptance(built, repos):
    mark = "% --- paragraph ---\n"
    update(built, repos, "main.tex", ("\\documentclass{article}\n\\begin{document}\n\\section{A}\n\\begin{itemize}\n" + mark
           + "\\item A stands here.\n" + mark + "\\item B stands there.\n\\end{itemize}\n\n\\section{B}\nOther text.\n\\end{document}\n").encode())
    whole, other = uid(built, "A stands"), uid(built, "Other text")
    both = "- A\n- B"
    assert accept(built, whole, both)[0] == accept(built, other, "- other")[0] == "applied"
    code, lines = prepare_paper(built, "MINI")
    assert code == 0, "\n".join(lines)

    def publish(message):
        git(work(built), "commit", "-qam", message)
        git(work(built), "push", "-q", "origin", "main")
        sync_paper(built, "MINI")
        return {u: s["accepted"] for u, s in rendering_states(db(built)).items() if s["accepted"] != "no"}
    said = publish("split")
    a, b = uid(built, "A stands"), uid(built, "B stands")
    assert whole in (a, b) and said == {a: "split", b: "split", other: "yes"}
    assert [(s := rendering_state(db(built), u))["state"] for u in (a, b)] == ["missing"] * 2 and not s["replaceable"]
    assert [v["body"] for v in bullet_versions(db(built), whole)] == [both]        # the history stays
    for u in (a, b):
        assert "is split now" in note(built, u).read_text() and f"[[wiki/paragraphs/{u}|" in report(built, "roundtrip")
    assert report(built, "renderings").count(", split") == 2
    assert publish_undo(built, publish) == {whole: "yes", other: "yes"}            # the whole text is back, and its acceptance
    code, lines = prepare_paper(built, "MINI")
    assert code == 0, "\n".join(lines)
    assert set(publish("split again").values()) == {"split", "yes"}
    a, b = uid(built, "A stands"), uid(built, "B stands")
    assert accept(built, whole, both)[0] == "applied" and bullet_versions(db(built), whole)[-1]["version"] == 2   # said again
    assert accept(built, a, "- A")[0] == accept(built, b, "- B")[0] == "applied"
    assert {u: s["accepted"] for u, s in rendering_states(db(built)).items() if s["accepted"] != "no"} == {a: "yes", b: "yes", other: "yes"}


def publish_undo(cfg, publish):
    assert prepare_paper(cfg, "MINI", undo=True)[0] == 0
    return publish("undo")


def test_cli_accepts_only_what_was_read(built, capsys):
    u = uid(built, PEP)
    run(built, SetBullets(u, OLD, None))
    sync_paper(built, "MINI")
    capsys.readouterr()
    assert cli(built, "bullets", "MINI", u, "--show") == 0
    shown = capsys.readouterr()
    assert shown.out == OLD + "\n" and shown.err == f"base {exact_digest(OLD)}\n"
    read = shown.err.split()[1]
    assert cli(built, "bullets", "MINI", u, "--accept") == 1 and "needs --base" in capsys.readouterr().err
    p = note(built, u)
    p.write_text(p.read_text().replace(OLD, NEW))              # changed in the vault after it was read
    assert cli(built, "bullets", "MINI", u, "--accept", "--base", read) == 1
    assert "look at them again" in capsys.readouterr().err and bullet_versions(db(built), u) == []
    assert cli(built, "bullets", "MINI", u, "--accept", "--base", exact_digest(NEW)) == 0
    assert [v["body"] for v in bullet_versions(db(built), u)] == [NEW]


def test_mcp_accepts_only_what_was_read(built):
    pytest.importorskip("mcp")
    from papergraph.mcp_server import make_server
    server, u = make_server(built), uid(built, PEP)
    call = lambda **a: asyncio.run(server.call_tool("bullets", {"paper": "MINI", "unit": u, **a}))
    run(built, SetBullets(u, "- a % note\n- b", None))
    base = unit_data(db(built), built.papers["MINI"], u)["bullets_base"]
    assert base in str(call(action="get"))
    run(built, SetBullets(u, "- a % note - b", None))
    with pytest.raises(Exception, match="look at them again"):
        call(action="accept", base=base)
    call(action="accept", base=exact_digest("- a % note - b"))
    assert [v["body"] for v in bullet_versions(db(built), u)] == ["- a % note - b"]


# ---------------------------------------------------------------- the record

def test_record_and_read_back(one):
    cfg, u = one
    conn = db(cfg)
    r = conn.execute("SELECT * FROM renderings").fetchone()
    e = conn.execute("SELECT * FROM edits").fetchone()
    assert (r["unit_id"], r["bullet_version"], r["source_base"], r["style"], r["style_digest"], r["procedure_digest"],
            r["review"], r["reviewer"], r["edit_id"]) == (u, 1, e["base_hash"], "plain", "s1", "p1", "passed", "agent", e["id"])
    assert r["commit_sha"] == e["commit_sha"] == git(work(cfg), "rev-parse", "HEAD") and r["candidate_digest"] == exact_digest(PROSE)
    ev = conn.execute("SELECT * FROM events WHERE seq=?", (r["seq"],)).fetchone()
    assert (ev["command"], ev["result"]) == ("RecordRendering", "applied") and "clusters" not in ev["payload"]
    assert run(cfg, rendering_of(cfg, e["id"])) == ("noop", None)                        # a repeated build
    assert "1 renderings recorded" in report(cfg, "changes")


@pytest.mark.parametrize("wrong", [{"style": "other"}, {"candidate_digest": "x"}, {"source_base": "x"}, {"commit_sha": "x"},
                                   {"bullet_version": 2}, {"edit_id": "e9999"}, {"unit_id": "u0001"}])
def test_record_refuses_what_does_not_belong_together(one, wrong):
    cfg, u = one
    good = db(cfg).execute("SELECT id FROM edits").fetchone()[0]
    assert run(cfg, dataclasses.replace(rendering_of(cfg, good), **wrong))[0] == "rejected"
    assert db(cfg).execute("SELECT count(*) FROM renderings").fetchone()[0] == 1


@pytest.fixture
def unrecorded(built):
    """An applied edit of a text with a macro and a reference, without its record."""
    u = uid(built, PEP)
    accept(built, u, OLD)
    edit_id = propose(built, u, PROSE)
    assert build_paper(built, "MINI").code == 0
    return built, u, edit_id


WRONG = [
    ({"review": "failed"}, "passed review"), ({"reviewer": " "}, "passed review"), ({"style_digest": ""}, "passed review"),
    ({"procedure_digest": ""}, "passed review"), ({"commit_sha": "0" * 40}, "applied in another commit"),
    ({"commit_sha": "before"}, "applied in another commit"), ({"candidate_digest": "x"}, "not the text of the edit"),
    ({"source_base": "x"}, "another source text"), ({"bullet_version": 1}, "not the accepted one"), ({"dependencies": {}}, "dependencies are missing")]


def test_record_is_checked_before_it_is_stored(unrecorded, repos):
    cfg, u, first = unrecorded
    accept(cfg, u, NEW)                                        # version 2, then a second edit that points to a figure
    source(cfg, repos, "\\end{document}", "\\begin{figure}\\caption{C.}\\label{fig:c}\\end{figure}\n\\end{document}")
    edit_id = propose(cfg, u, PROSE.replace("clusters.", "clusters, see Figure~\\ref{fig:c}."), allow=True)
    assert build_paper(cfg, "MINI").code == 0
    for wrong, reason in WRONG:
        if wrong.get("commit_sha") == "before":
            wrong = {"commit_sha": git(work(cfg), "rev-parse", "HEAD~1")}
        status, why = run(cfg, rendering_of(cfg, edit_id, **wrong))
        assert status == "rejected" and reason in why, (wrong, why)
    assert state(cfg, u)[0] == "missing" and db(cfg).execute("SELECT count(*) FROM renderings").fetchone()[0] == 0
    assert run(cfg, rendering_of(cfg, edit_id)) == ("applied", None) and run(cfg, rendering_of(cfg, edit_id)) == ("noop", None)
    assert state(cfg, u) == ("current", [], True)
    assert run(cfg, rendering_of(cfg, first, commit_sha=edit(cfg, first)["commit_sha"], bullet_version=2))[0] == "rejected"
    waits = propose(cfg, u, PROSE)                             # not built: no commit has it
    assert run(cfg, rendering_of(cfg, waits)) == ("rejected", "the commit is not a synced build of this edit")


def test_record_between_the_sync_and_the_decision_of_a_build(unrecorded):
    """A build records first and decides last; interrupted in between, it repeats both and the record counts for nothing yet."""
    cfg, u, edit_id = unrecorded
    conn = db(cfg)
    conn.execute("UPDATE edits SET status='pending', commit_sha=NULL, decided_seq=NULL")
    conn.commit()
    record, sha = rendering_of(cfg, edit_id), git(work(cfg), "rev-parse", "HEAD")
    assert run(cfg, record) == ("applied", None) and state(cfg, u)[0] == "missing"
    assert run(cfg, record) == ("noop", None) and run(cfg, DecideEdit(edit_id, "applied", None, sha)) == ("applied", None)
    assert state(cfg, u) == ("current", [], True) and run(cfg, record) == ("noop", None)


def test_record_of_an_edit_that_was_taken_back(unrecorded):
    cfg, u, edit_id = unrecorded
    late = rendering_of(cfg, edit_id)
    assert build_paper(cfg, "MINI", undo=True).code == 0
    assert run(cfg, late)[0] == "rejected" and state(cfg, u)[0] == "missing"


# ---------------------------------------------------------------- the six situations

def test_missing(built):
    u = uid(built, PEP)
    assert state(built, u) == ("missing", [], False)           # no accepted bullets to write from
    accept(built, u, OLD)
    assert state(built, u) == ("missing", [], True)


def test_current(one):
    assert state(*one) == ("current", [], True) and state(*one, style="plain", style_digest="s1") == ("current", [], True)


def test_stale_with_each_reason(one):
    cfg, u = one
    accept(cfg, u, NEW)
    sheets = cfg.vault_path("MINI") / "wiki/sheets"
    sheets.mkdir()
    (sheets / "sec-conclusion.md").write_text("a new number\n")
    sync_paper(cfg, "MINI")
    assert state(cfg, u, style="lively") == ("stale", ["bullets-changed", "sheet-changed", "style-changed"], True)
    assert state(cfg, u, style="plain", style_digest="s2")[1][-1] == "style-changed"
    s = rendering_state(db(cfg), u, style="lively")
    assert (s["accepted"], s["changed"]) == ("yes", ["sheet sec-conclusion"])   # another style leaves the science accepted


def test_manual(one, repos):
    cfg, u = one
    source(cfg, repos, "clean clusters", "clean small clusters")
    assert state(cfg, u) == ("manual", ["author-edit"], False)
    source(cfg, repos, "clean small clusters", "clean clusters")
    assert state(cfg, u) == ("current", [], True)


def test_manual_and_stale(one, repos):
    cfg, u = one
    source(cfg, repos, "clean clusters", "clean small clusters")
    accept(cfg, u, NEW)
    assert state(cfg, u) == ("manual", ["bullets-changed", "author-edit"], False)


def test_pending_and_conflict(one, repos):
    cfg, u = one
    p = note(cfg, u)
    p.write_text(p.read_text().replace(PROSE, "Peptides \\TODO{cite data} form clusters."))
    sync_paper(cfg, "MINI")
    assert state(cfg, u) == ("current", ["pending-edit"], False)
    assert state(cfg, u, edit_id=db(cfg).execute("SELECT max(id) FROM edits").fetchone()[0]) == ("current", [], True)
    accept(cfg, u, NEW)
    source(cfg, repos, "clean clusters", "clean small clusters")
    assert state(cfg, u) == ("manual", ["bullets-changed", "author-edit", "conflict"], False)


def test_first_rendering_does_not_replace_a_later_correction(built, repos):
    """No record yet: the text that the bullets were accepted for is what may be replaced."""
    u = uid(built, PEP)
    accept(built, u, OLD)
    assert state(built, u) == ("missing", [], True)
    fixed = PEP.replace("cleanly", "poorly")
    source(built, repos, PEP, fixed)
    assert state(built, u) == ("missing", ["author-edit"], False)
    edit_id = propose(built, u, PROSE)                         # an edit of the corrected text does not carry the permission
    assert state(built, u, edit_id=edit_id) == ("missing", ["author-edit"], False)
    assert run(built, AcceptBullets(u, exact_digest(OLD)))[0] == "applied"   # the author accepts the bullets for this text
    assert state(built, u, edit_id=edit_id) == ("missing", [], True) and bullet_versions(db(built), u)[-1]["version"] == 2
    assert run(built, AcceptBullets(u, exact_digest(OLD)))[0] == "noop"


def test_truth_table_of_the_permission(one):
    """The 320 cases of the review (56 of them could replace what they must not), and the base of the own edit."""
    cfg, u = one
    c, counts = db(cfg), collections.Counter()
    raw = unit_raw(c, u)
    for rec, bullets, sheet, style, author, edits in itertools.product(
            (0, 1), ("yes", "no", "stale", "split"), (0, 1), (0, 1), (0, 1),
            ("none", "pending", "conflict", "own-pending", "own-conflict", "own-old-base")):
        c.execute("BEGIN")
        if not rec:                                            # as if this text were the one the bullets were accepted for
            c.execute("UPDATE edits SET status='reverted'")
            c.execute("INSERT INTO bullet_versions SELECT unit_id, 2, body, digest, sha, 99999, ? FROM bullet_versions WHERE unit_id=?",
                      (raw_hash(raw), u))
        if bullets == "split":
            c.execute("INSERT INTO splits VALUES(?, ?, 'x', 999999)", (u, u))
        if bullets in ("no", "stale"):
            c.execute("UPDATE bullets SET body=? WHERE unit_id=?", ("" if bullets == "no" else NEW, u))
        if author:
            c.execute("UPDATE unit_raw SET raw = raw || ' correction' WHERE unit_id=?", (u,))
        if sheet:
            c.execute("INSERT INTO evidence_values VALUES('sheet', 'sec-conclusion', ?)",
                      (json.dumps({"section": "", "digest": "x", "entries": {}, "repeated": {}}),))
        if edits != "none":
            base = "old" if edits == "own-old-base" else raw_hash(unit_raw(c, u))
            c.execute("INSERT INTO edits(id, unit_id, base_hash, new_tex, origin, status, created_seq) VALUES('e9', ?, ?, 'b', 'cli', ?, 999999)",
                      (u, base, "conflict" if "conflict" in edits else "pending"))
        s = rendering_state(c, u, style="new" if style else "plain", edit_id="e9" if edits.startswith("own") else None)
        may = bullets == "yes" and not author and edits in ("none", "own-pending")
        assert s["replaceable"] is may and bool(s["refused"]) is not may, (rec, bullets, sheet, style, author, edits, s)
        assert s["accepted"] == bullets
        assert s["state"] == ("missing" if not rec else "manual" if author else
                              "stale" if sheet or style or bullets in ("no", "stale") else "current")
        counts[edits != "own-old-base", may] += 1
        c.rollback()
    assert counts[True, True] + counts[True, False] == 320 and counts[True, True] == 2 * 2 * 2 * 2


# ---------------------------------------------------------------- what the states survive

def test_undo_brings_the_earlier_rendering_back(one):
    cfg, u = one
    accept(cfg, u, NEW)
    again = "Peptides \\TODO{cite data} do not cluster."
    render_all(cfg, {u: again})
    assert state(cfg, u) == ("current", [], True)
    assert build_paper(cfg, "MINI", undo=True).code == 0
    assert state(cfg, u) == ("stale", ["bullets-changed"], True)      # the first rendering, from the first bullets
    accept(cfg, u, OLD)
    assert state(cfg, u) == ("current", [], True)


def test_undo_of_the_only_rendering_and_second_sync(one):
    cfg, u = one
    sync_paper(cfg, "MINI")
    assert sync_paper(cfg, "MINI").write.written == [] and state(cfg, u) == ("current", [], True)
    assert build_paper(cfg, "MINI", undo=True).code == 0
    assert state(cfg, u) == ("missing", [], True)
    assert "rendering: missing" in note(cfg, u).read_text() and "bullets: accepted" in note(cfg, u).read_text()


def test_upgrade_of_a_database_from_before_the_versions(tmp_path):
    """tests/fixtures/upgrade/before_versions.sqlite.gz was written by the code from before this change."""
    path = tmp_path / "old.sqlite"
    path.write_bytes(gzip.decompress((Path(__file__).parent / "fixtures/upgrade/before_versions.sqlite.gz").read_bytes()))
    old = sqlite3.connect(path)
    events, bodies = old.execute("SELECT * FROM events").fetchall(), old.execute("SELECT * FROM bullets").fetchall()
    assert old.execute("SELECT count(*) FROM acceptances").fetchone()[0] == 3
    old.close()
    body = "- first point\n  - detail, a line of its own"
    for _ in range(2):                                         # a second start changes nothing
        conn = connect(path)
        v = bullet_versions(conn, "u0003")
        assert [(x["version"], x["body"], x["digest"], x["sha"], x["accepted_by"]) for x in v] == [(1, body, exact_digest(body), "a1", "author")]
        # changed after it was accepted (u0005), never accepted (u0009), changed in a line break only (u0013)
        assert conn.execute("SELECT count(*) FROM bullet_versions").fetchone()[0] == 1
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='acceptances'").fetchone() is None
        assert [tuple(r) for r in conn.execute("SELECT * FROM events")] == events
        assert [tuple(r) for r in conn.execute("SELECT * FROM bullets")] == bodies
        assert {u: s["accepted"] for u, s in rendering_states(conn).items() if s["accepted"] != "no"} == {"u0003": "yes"}
        conn.close()


def old_store(tmp_path, name: str) -> Path:
    path = tmp_path / "old.sqlite"
    path.write_bytes(gzip.decompress((Path(__file__).parent / f"fixtures/upgrade/{name}.sqlite.gz").read_bytes()))
    return path


def test_upgrade_of_a_half_migrated_database(tmp_path):
    """Both tables are there: the acceptance event has its version already, and gets no second one."""
    path = old_store(tmp_path, "before_versions")
    connect(path).close()
    first = [tuple(r) for r in connect(path).execute("SELECT * FROM bullet_versions")]
    before = sqlite3.connect(":memory:")
    before.deserialize(gzip.decompress((Path(__file__).parent / "fixtures/upgrade/before_versions.sqlite.gz").read_bytes()))
    schema = before.execute("SELECT sql FROM sqlite_master WHERE name='acceptances'").fetchone()[0]
    rows = before.execute("SELECT * FROM acceptances").fetchall()

    def with_old_table(rows):
        conn = sqlite3.connect(path)
        conn.execute("DROP TABLE IF EXISTS acceptances")
        conn.execute(schema)
        conn.executemany(f"INSERT INTO acceptances VALUES({', '.join('?' * len(rows[0]))})", rows)
        conn.commit()
        conn.close()
    with_old_table(rows)
    conn = connect(path)
    assert [tuple(r) for r in conn.execute("SELECT * FROM bullet_versions")] == first
    names = [r[1] for r in before.execute("PRAGMA table_info(acceptances)")]
    seq = names.index("accepted_seq")
    with_old_table([(*r[:seq], 99999, *r[seq + 1:]) for r in rows])   # no such event: stop, and lose nothing
    with pytest.raises(ValueError, match="no matching event"):
        connect(path)
    kept = sqlite3.connect(path)
    assert kept.execute("SELECT count(*) FROM acceptances").fetchone()[0] == len(rows)
    assert kept.execute("SELECT count(*) FROM bullet_versions").fetchone()[0] == len(first)


def test_upgrade_of_a_database_from_before_the_baselines(tmp_path):
    """tests/fixtures/upgrade/before_baselines.sqlite.gz was written by the code from before the exact source base. Its
    pending edits have the old hash as base, an acceptance has no source text, and one record has a failed review."""
    path = old_store(tmp_path, "before_baselines")
    old = sqlite3.connect(path)
    versions = old.execute("SELECT unit_id, version, body, digest, sha, seq FROM bullet_versions ORDER BY seq").fetchall()
    events = old.execute("SELECT count(*) FROM events").fetchone()[0]
    pending = [r[0] for r in old.execute("SELECT id FROM edits WHERE status='pending' ORDER BY id")]
    old.close()
    assert pending == ["e0003", "e0004"]
    for _ in range(2):
        conn = connect(path)
        assert [tuple(r) for r in conn.execute("SELECT unit_id, version, body, digest, sha, seq FROM bullet_versions ORDER BY seq")] == versions
        assert [tuple(r) for r in conn.execute("SELECT id, status, reason FROM edits WHERE id IN ('e0003', 'e0004') ORDER BY id")] == \
            [(i, "conflict", OLD_BASE) for i in pending]
        assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == events + 2   # both decisions are in the log, once
        conn.close()
    s = rendering_states(connect(path))
    assert not any(x["replaceable"] for x in s.values())
    assert s["u0013"]["state"] == "missing" and "no-baseline" in s["u0013"]["reasons"]   # the failed review counts for nothing
    assert "no-baseline" in s["u0024"]["reasons"] and "conflict" in s["u0024"]["refused"]
    assert s["u0015"]["rendering"]["edit_id"] == "e0001" and "evidence-not-read" in s["u0015"]["refused"]
    conn = connect(path)
    assert execute(conn, AcceptBullets("u0013", bullet_versions(conn, "u0013")[-1]["digest"]), "author", "cli").status == "applied"
    assert "no-baseline" not in rendering_state(conn, "u0013")["reasons"]


def test_vault_of_an_older_version_keeps_its_bullet_edits(built):
    """A note written before the exact digest holds the old hash as its base; an edit in it is no conflict."""
    u, body = uid(built, PEP), "- one\n- two"
    run(built, SetBullets(u, body, None))
    sync_paper(built, "MINI")
    p = note(built, u)
    old = re.sub(r"^(rendering|style):.*\n", "", p.read_text(), flags=re.M).replace(exact_digest(body), text_hash(body))
    p.write_text(old.replace("- two", "- three"))
    sync_paper(built, "MINI")
    assert db(built).execute("SELECT body FROM bullets").fetchone()[0] == "- one\n- three"


# ---------------------------------------------------------------- where it is shown

def test_state_command_and_report(one, capsys):
    cfg, u = one
    capsys.readouterr()
    assert cli(cfg, "state", "MINI", "--json") == 0
    units = json.loads(capsys.readouterr().out)["units"]
    live = {r[0] for r in db(cfg).execute("SELECT id FROM units WHERE kind IN ('paragraph', 'abstract') AND retired_snapshot IS NULL")}
    assert {x["unit"] for x in units} == live and [x["unit"] for x in units if x["state"] != "missing"] == [u]
    assert cli(cfg, "state", "MINI", "--unit", u, "--style", "lively", "--json") == 0
    d = json.loads(capsys.readouterr().out)
    assert d["units"][0]["reasons"] == ["style-changed"] and d["bullet_versions"][0]["body"] == OLD
    assert cli(cfg, "state", "MINI", "--unit", u) == 0
    assert f"{u} rendering current, style plain, bullets accepted: yes (version 1), may be replaced: yes" in capsys.readouterr().out
    assert cli(cfg, "state", "MINI", "--unit", "u9999") == 1
    text = report(cfg, "renderings")
    assert text.count("[[wiki/paragraphs/") == len(live) and f"- Prose: {len(live) - 1} missing, 1 current" in text
    assert f"- Bullets: {len(live) - 1} none, 1 accepted" in text
    head = note(cfg, u).read_text().split("\n---\n")[0]
    assert "\nrendering: current" in head and "\nstyle: plain" in head and "\nbullets: accepted" in head
    assert "\nrendering: missing" in note(cfg, uid(cfg, CAT)).read_text().split("\n---\n")[0]


def test_removed_paragraph_has_no_state(one, repos):
    cfg, u = one
    run(cfg, SetNote(u, "keep me", None))
    source(cfg, repos, PROSE, "")
    with pytest.raises(LookupError):
        rendering_state(db(cfg), u)
    assert "\nrendering:\n" in note(cfg, u).read_text()


def test_an_edit_without_a_record_is_the_author(one):
    cfg, u = one
    propose(cfg, u, "Peptides \\TODO{cite data} form clusters.")
    assert build_paper(cfg, "MINI").code == 0
    assert state(cfg, u) == ("manual", ["author-edit"], False)
