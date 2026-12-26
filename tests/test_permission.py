"""A build replaces prose only with the permission of its state, and records what an agent's text was made from."""
import hashlib
import json

import pytest

from papergraph.build import build_paper
from papergraph.commands import ProposeEdit, ReviewRecord, SetBullets, WithdrawEdit, raw_hash
from papergraph.db import connect, exact_digest
from papergraph.gitmirror import WorkClone
from papergraph.store import unit_raw
from roundtrip import CAT, PEP, db, edit, propose, state as everything, uid, work
from test_state import NEW, OLD, PROSE, accept, cli, one, run, source, state   # noqa: F401  `one` is a fixture

SECOND = "Peptides build \\TODO{cite data} clean clusters."


def record(bullets=OLD, **changes) -> ReviewRecord:
    return ReviewRecord(**{**dict(bullets=exact_digest(bullets), style="plain", style_digest="s1", procedure_digest="p1",
                                  reviewer="agent", review="passed"), **changes})


def offer(cfg, unit, text, rec=None, origin="mcp"):
    """An agent proposes a text; returns the id of the edit."""
    assert run(cfg, ProposeEdit(unit, text, raw_hash(unit_raw(db(cfg), unit)), origin, False, rec)) == ("applied", None)
    return db(cfg).execute("SELECT id FROM edits ORDER BY created_seq DESC LIMIT 1").fetchone()[0]


def renderings(cfg):
    return [tuple(r) for r in db(cfg).execute("SELECT unit_id, edit_id, bullet_version, style, reviewer FROM renderings ORDER BY seq")]


def test_prose_that_the_author_changed_is_not_replaced(one, repos):
    cfg, u = one
    source(cfg, repos, "clean clusters", "very clean clusters")
    e = offer(cfg, u, SECOND, record())
    dry = build_paper(cfg, "MINI", dry_run=True)
    assert f"{e} {u} refused: permission: author-edit" in dry.lines and edit(cfg, e)["status"] == "pending"
    r = build_paper(cfg, "MINI")
    assert r.code == 1 and f"{e} {u} refused: permission: author-edit" in r.lines
    assert edit(cfg, e)["status"] == "rejected" and "very clean clusters" in unit_raw(db(cfg), u)
    assert accept(cfg, u, NEW)[0] == "applied" and not state(cfg, u)[2]      # new bullets say nothing about the correction
    assert accept(cfg, u, OLD)[0] == "applied" and not state(cfg, u)[2]
    assert accept(cfg, u, OLD)[0] == "applied"                               # the same ones again: the way back
    assert state(cfg, u) == ("manual", ["author-edit"], True) and accept(cfg, u, OLD)[0] == "noop"
    source(cfg, repos, "very clean clusters", "rather clean clusters")       # it holds for the text of that moment only
    assert not state(cfg, u)[2] and accept(cfg, u, OLD)[0] == "applied"
    offer(cfg, u, SECOND, record())
    assert build_paper(cfg, "MINI").code == 0 and state(cfg, u) == ("current", [], True)


def test_bullets_that_are_not_accepted_stop_only_their_own_edit(built):
    u, other = uid(built, PEP), uid(built, CAT)
    run(built, SetBullets(u, OLD, None))
    e, free = offer(built, u, PROSE), offer(built, other, CAT.replace("two", "three"))   # `other` never had bullets
    r = build_paper(built, "MINI")
    assert f"{e} {u} refused: permission: bullets-not-accepted" in r.lines
    assert (edit(built, e)["status"], edit(built, free)["status"]) == ("rejected", "applied")


def test_a_text_from_older_bullets_is_refused(built):
    u = uid(built, PEP)
    accept(built, u, OLD)
    e = offer(built, u, PROSE, record(OLD))
    accept(built, u, NEW)
    assert f"{e} {u} refused: permission: written from other bullets than the accepted ones" in build_paper(built, "MINI").lines


def test_the_author_may_always_edit_and_an_agent_never_takes_that_edit_back(one, repos):
    cfg, u = one
    source(cfg, repos, "clean clusters", "very clean clusters")
    mine = offer(cfg, u, "My own \\TODO{cite data} text.", origin="vault")
    raw = raw_hash(unit_raw(db(cfg), u))
    for origin in ("mcp", "cli"):
        status, reason = run(cfg, ProposeEdit(u, SECOND, raw, origin, False, record()))
        assert status == "rejected" and reason.startswith(f"{mine} is an open edit that the author made")
    assert build_paper(cfg, "MINI").code == 0 and edit(cfg, mine)["status"] == "applied"
    assert len(renderings(cfg)) == 1 and state(cfg, u)[0] == "manual"      # no record for a text of the author


def test_the_open_edit_of_the_author_can_be_withdrawn_on_purpose(built):
    u = uid(built, PEP)
    offer(built, u, PROSE, origin="vault")
    assert run(built, WithdrawEdit(u)) == ("applied", None)
    offer(built, u, SECOND)


def test_build_records_the_review_and_undo_brings_the_state_back(built):
    u = uid(built, PEP)
    accept(built, u, OLD)
    before = state(built, u)
    assert before == ("missing", [], True)
    e = offer(built, u, PROSE, record())
    r = build_paper(built, "MINI")
    assert r.code == 0 and f"{e} {u} review recorded" in r.lines and state(built, u) == ("current", [], True)
    assert renderings(built) == [(u, e, 1, "plain", "agent")]
    order = [r[0] for r in db(built).execute("SELECT command FROM events ORDER BY seq DESC LIMIT 3")]
    assert order == ["DecideEdit", "RecordRendering", "SyncSnapshot"]
    assert build_paper(built, "MINI", undo=True).code == 0 and PEP in unit_raw(db(built), u)
    assert state(built, u) == before
    again = offer(built, u, PROSE, record())
    assert build_paper(built, "MINI").code == 0 and state(built, u)[0] == "current" and renderings(built)[1][1] == again


def test_an_agent_text_without_a_record_is_built_and_then_protected(built):
    u = uid(built, PEP)
    accept(built, u, OLD)
    e = offer(built, u, PROSE)
    r = build_paper(built, "MINI")
    assert r.code == 0 and any(x.startswith(f"{e} {u} has no review record") for x in r.lines) and not renderings(built)
    assert state(built, u) == ("missing", ["author-edit"], False)


@pytest.mark.parametrize("accepted_meanwhile", [False, True])
def test_interruption_between_record_and_decision(built, monkeypatch, accepted_meanwhile):
    u = uid(built, PEP)
    accept(built, u, OLD)
    e = offer(built, u, PROSE, record())

    def crash(self, *a, **k):
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr("papergraph.build._Run.decide", crash)
        with pytest.raises(KeyboardInterrupt):
            build_paper(built, "MINI")
    assert len(renderings(built)) == 1 and edit(built, e)["status"] == "pending"
    if accepted_meanwhile:
        accept(built, u, NEW)
    assert build_paper(built, "MINI").code == 0 and edit(built, e)["status"] == "applied"
    assert renderings(built) == [(u, e, 1, "plain", "agent")]
    assert state(built, u)[:2] == (("stale", ["bullets-changed"]) if accepted_meanwhile else ("current", []))


def test_new_bullets_after_a_crash_do_not_become_those_of_the_text(built, monkeypatch):
    u = uid(built, PEP)
    accept(built, u, OLD)
    offer(built, u, PROSE, record())

    def crash(*a, **k):
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr("papergraph.build._record", crash)
        with pytest.raises(KeyboardInterrupt):
            build_paper(built, "MINI")
    accept(built, u, NEW)
    accept(built, u, OLD)
    assert build_paper(built, "MINI").code == 0 and [r[2] for r in renderings(built)] == [1]


def test_hints_of_other_units_stay(built, repos, monkeypatch):
    u, other = uid(built, PEP), uid(built, CAT)
    conn = db(built)
    conn.execute("INSERT INTO identity_hints(text_hash, kind, unit_id) VALUES('h', 'paragraph', ?)", (other,))
    conn.commit()
    hints = lambda: [tuple(r) for r in db(built).execute("SELECT text_hash, unit_id FROM identity_hints")]
    propose(built, u, PROSE)

    def refuse(self, branch):
        raise RuntimeError("no")
    with monkeypatch.context() as m:
        m.setattr(WorkClone, "push", refuse)
        assert build_paper(built, "MINI").code == 1 and hints() == [("h", other)]
    assert build_paper(built, "MINI").code == 0 and hints() == [("h", other)]


def test_a_preparation_that_waits_is_a_refusal_and_no_crash(built, repos):
    u = uid(built, PEP)
    now = hashlib.sha256((work(built) / "main.tex").read_bytes()).hexdigest()
    conn = db(built)
    conn.execute("INSERT INTO prepared_files(prep_id, file, before, after, units) VALUES('p', 'main.tex', ?, 'x', '[]')", (now,))
    conn.commit()
    propose(built, u, PROSE)
    before = everything(built, repos)
    r = build_paper(built, "MINI")
    assert r.code == 1 and r.lines[-1].startswith("reassignment needed: main.tex")
    assert everything(built, repos) == before


def test_command_line_takes_the_record_as_json(built, tmp_path, capsys):
    u = uid(built, PEP)
    accept(built, u, OLD)
    text, rec = tmp_path / "new.tex", tmp_path / "record.json"
    text.write_text(PROSE)
    good = {"bullets": exact_digest(OLD), "style": "plain", "style_digest": "s", "procedure_digest": "p", "reviewer": "agent", "review": "passed"}
    for wrong, reason in (({**good, "review": "failed"}, "review passed"), ({**good, "style": " "}, "a review record is"),
                          ({k: v for k, v in good.items() if k != "reviewer"}, "a review record is"), ([], "a review record is")):
        rec.write_text(json.dumps(wrong))
        assert cli(built, "edit", "MINI", u, "--file", str(text), "--record", str(rec)) == 1 and reason in capsys.readouterr().err
    rec.write_text(json.dumps(good))
    assert cli(built, "edit", "MINI", u, "--file", str(text), "--record", str(rec)) == 0
    assert cli(built, "build", "MINI") == 0 and state(built, u) == ("current", [], True)


def test_a_store_from_before_the_record_opens(tmp_path):
    path = tmp_path / "old.sqlite"
    conn = connect(path)
    conn.execute("INSERT INTO edits(id, unit_id, base_hash, new_tex, origin, status, created_seq) VALUES('e1','u1','b','t','cli','applied',1)")
    conn.execute("ALTER TABLE edits DROP COLUMN record")
    conn.commit()
    conn.close()
    assert tuple(connect(path).execute("SELECT id, new_tex, record FROM edits").fetchone()) == ("e1", "t", None)
