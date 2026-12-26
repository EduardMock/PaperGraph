import json

from papergraph.build import build_paper
from papergraph.cli import main
from papergraph.commands import AcceptBullets, DecideEdit, ProposeEdit, SetBullets, WithdrawEdit, execute
from papergraph.db import exact_digest
from papergraph.gitmirror import Mirror
from papergraph.invariants import check_invariants
from papergraph.sync import sync_paper
from papergraph.textnorm import text_hash
from papergraph.vault.render import read_regions
from gitutil import commit_file, git
from roundtrip import CAT, PEP, db, edit, note, propose, report, uid, work

NEW = "Peptides form \\TODO{cite data} clean clusters."


def cli(cfg, *args):
    return main(["--config", str(cfg.root / "config.toml"), *args])


def change(path, old, new):
    text = path.read_text()
    assert text.count(old) == 1, (old, text)
    path.write_text(text.replace(old, new))


def edits(cfg):
    return [tuple(r) for r in db(cfg).execute("SELECT id, new_tex, origin, status FROM edits ORDER BY id")]


def test_text_region_round_trip(built):
    u = uid(built, PEP)
    p = note(built, u)
    assert read_regions(p.read_text()) == ({"text": (text_hash(PEP), PEP), "bullets": ("none", "")}, [])
    change(p, PEP, NEW)
    sync_paper(built, "MINI")
    assert edits(built) == [("e0001", NEW, "vault", "pending")]
    assert "pending edit e0001" in p.read_text() and NEW in p.read_text() and "e0001" in report(built)
    r = sync_paper(built, "MINI")                              # a second pull: no duplicate, nothing rewritten
    assert len(edits(built)) == 1 and r.write.written == []
    p.write_text(p.read_text() + "a remark\n")                 # a note edit leaves the pending text alone
    sync_paper(built, "MINI")
    assert len(edits(built)) == 1 and NEW in p.read_text() and "a remark" in p.read_text()
    assert check_invariants(db(built), built.vault_path("MINI"), Mirror(built.mirror_path("MINI")),
                            built.papers["MINI"], built.state_dir) == []
    change(p, NEW, "Peptides \\TODO{cite data} differ.")       # a newer edit replaces it
    sync_paper(built, "MINI")
    assert [e[3] for e in edits(built)] == ["withdrawn", "pending"]
    change(p, "Peptides \\TODO{cite data} differ.", PEP)       # the source text again withdraws it
    sync_paper(built, "MINI")
    assert [e[3] for e in edits(built)] == ["withdrawn", "withdrawn"] and "in sync" in p.read_text()


def test_pending_text_survives_a_new_version_elsewhere(built, repos, mini_dir):
    u = uid(built, PEP)
    change(note(built, u), PEP, NEW)
    commit_file(repos, "main.tex", (mini_dir / "main.tex").read_text().replace("614", "612"))
    sync_paper(built, "MINI")
    assert edits(built)[0][3] == "pending" and NEW in note(built, u).read_text()


def test_edit_made_elsewhere_is_not_undone_by_a_note_edit(built, monkeypatch):
    """The note shows the source while another surface queues an edit; saving a remark must not withdraw it."""
    u = uid(built, PEP)
    propose(built, u, NEW)                                     # the note still shows the source
    p = note(built, u)
    p.write_text(p.read_text() + "a remark\n")
    sync_paper(built, "MINI")
    assert edits(built)[0][3] == "pending" and NEW in p.read_text() and "a remark" in p.read_text()


def test_damaged_marker_yields_no_command(built):
    u = uid(built, PEP)
    p = note(built, u)
    good = p.read_text()
    for marker in ("<!-- papergraph:text:end -->\n", "````latex\n", "papergraph:text:begin "):
        p.write_text(good.replace(PEP, NEW).replace(marker, ""))
        kept = p.read_text()
        sync_paper(built, "MINI")
        sync_paper(built, "MINI")
        assert edits(built) == [] and p.read_text() == kept    # the user's text is not overwritten either
        assert f"wiki/paragraphs/{u}.md: the markers of text are damaged" in report(built)
    p.write_text(good.replace(PEP, NEW))                       # repaired
    sync_paper(built, "MINI")
    assert edits(built)[0][1:] == (NEW, "vault", "pending") and "are damaged" not in report(built)
    p.write_text(good.replace("<!-- papergraph:bullets:end -->\n", ""))
    p.unlink()                                                 # or deleted: it comes back
    sync_paper(built, "MINI")
    assert NEW in p.read_text()


def test_link_lines(built):
    a, b = uid(built, PEP), uid(built, CAT)
    p = note(built, a)
    p.write_text(p.read_text() + f"link:: [[wiki/paragraphs/{b}|the catalyst]] same method\n- link:: [[sec-pep]] by name\n"
                                 "link:: [[nowhere]] lost\n")
    sync_paper(built, "MINI")
    p.write_text(p.read_text() + "more\n")
    sync_paper(built, "MINI")
    pep = db(built).execute("SELECT id FROM units WHERE slug='sec-pep'").fetchone()[0]
    links = [tuple(r) for r in db(built).execute("SELECT src, dst, label FROM user_links")]
    assert links == [(a, b, "same method"), (a, pep, "by name")]
    assert "`nowhere`" in report(built).split("## Unknown link targets")[1]
    p.write_text(p.read_text().replace(f"link:: [[wiki/paragraphs/{b}|the catalyst]] same method\n", ""))
    sync_paper(built, "MINI")
    assert db(built).execute("SELECT count(*) FROM user_links").fetchone()[0] == 2


def test_bullets_region_and_acceptance(built, capsys):
    u = uid(built, PEP)
    p = note(built, u)
    end = "<!-- papergraph:bullets:end -->"
    change(p, end, "- first point\n  - \\cite{kim2020} detail\n" + end)
    sync_paper(built, "MINI")
    body = "- first point\n  - \\cite{kim2020} detail"
    assert db(built).execute("SELECT body FROM bullets").fetchone()[0] == body and body in p.read_text()
    assert "accepted=no" in p.read_text() and f"{u}]]: no" in report(built)
    sync_paper(built, "MINI")
    assert db(built).execute("SELECT count(*) FROM events WHERE command='SetBullets'").fetchone()[0] == 1
    assert cli(built, "bullets", "MINI", u, "--accept", "--base", exact_digest(body)) == 0 and "accepted=yes" in p.read_text()
    row = db(built).execute("SELECT * FROM bullet_versions").fetchone()
    assert (row["body"], row["digest"], row["sha"]) == (body, exact_digest(body), git(work(built), "rev-parse", "HEAD"))
    change(p, "first point", "another point")
    sync_paper(built, "MINI")
    assert "accepted=stale" in p.read_text() and f"{u}]]: stale" in report(built)


def test_stale_bullets_keep_both(built):
    u = uid(built, PEP)
    p = note(built, u)
    end = "<!-- papergraph:bullets:end -->"
    change(p, end, "- mine\n" + end)
    execute(db(built), SetBullets(u, "- theirs", None), "author", "cli")     # the note was written before this
    sync_paper(built, "MINI")
    body = db(built).execute("SELECT body FROM bullets").fetchone()[0]
    assert body.startswith("- mine") and body.endswith("- theirs")


def test_untouched_empty_bullets_do_not_clear_new_ones(built):
    u = uid(built, PEP)
    execute(db(built), SetBullets(u, "- theirs", None), "author", "cli")
    p = note(built, u)
    p.write_text(p.read_text() + "a remark\n")
    sync_paper(built, "MINI")
    assert db(built).execute("SELECT body FROM bullets").fetchone()[0] == "- theirs"


def test_allow_line_is_used_once(built):
    u = uid(built, PEP)
    p = note(built, u)
    change(p, PEP, "Peptides cluster cleanly \\cite{kim2020}.")
    sync_paper(built, "MINI")
    p.write_text(p.read_text() + "remark\nallow:: anchors\n")             # added after the edit was queued
    r = build_paper(built, "MINI")
    assert r.code == 0, r.lines
    assert [e[3] for e in edits(built)] == ["withdrawn", "applied"]
    assert "allow::" not in p.read_text() and p.read_text().endswith("remark\n")


def test_old_store_gains_raw_texts_and_regions(built):
    """A store and a vault from before the round trip: tables are added, the commit is parsed again,
    and an old note with a user edit is upgraded without being taken for a damaged one."""
    conn, u = db(built), uid(built, PEP)
    for t in ("unit_raw", "bullets", "bullet_versions", "renderings", "evidence_values", "unit_content", "splits", "edits", "identity_hints", "build_baselines"):
        conn.execute(f"DROP TABLE {t}")
    conn.commit()
    conn.close()
    p = note(built, u)
    head, _, rest = p.read_text().partition("\n## Text\n")
    p.write_text(head + "\n## Notes\n" + rest.partition("## Notes\n")[2] + "old remark\n")
    ids = [r[0] for r in db(built).execute("SELECT id FROM units ORDER BY id")]
    r = sync_paper(built, "MINI")
    assert r.changed and uid(built, PEP) == u and [x[0] for x in db(built).execute("SELECT id FROM units ORDER BY id")] == ids
    assert PEP in p.read_text() and "old remark" in p.read_text() and "are damaged" not in report(built)
    assert not sync_paper(built, "MINI").changed


def test_cli_unit_edit_edits(built, capsys, tmp_path):
    u, f = uid(built, PEP), tmp_path / "new.tex"
    capsys.readouterr()
    assert cli(built, "unit", "MINI", u, "--json") == 0
    info = json.loads(capsys.readouterr().out)
    assert (info["raw"], info["file"], info["section"], info["accepted"], info["edit"]) == (PEP, "main.tex", "Conclusion", "no", None)
    f.write_text(NEW + "\n")
    assert cli(built, "edit", "MINI", u, "--file", str(f), "--base", info["base"]) == 0
    assert NEW in note(built, u).read_text() and edits(built) == [("e0001", NEW, "cli", "pending")]
    capsys.readouterr()
    assert cli(built, "edits", "MINI") == 0 and capsys.readouterr().out == f"e0001 {u} pending cli\n"
    assert cli(built, "edit", "MINI", u, "--file", str(f), "--base", "0" * 64) == 0
    assert edits(built)[-1][3] == "conflict"                     # a stale base is kept, not dropped
    f.write_text(PEP)
    assert cli(built, "edit", "MINI", u, "--file", str(f)) == 0 and edits(built)[-1][3] == "withdrawn"
    f.write_bytes(b"caf\xe9")
    assert cli(built, "edit", "MINI", u, "--file", str(f)) == 1
    sec = db(built).execute("SELECT id FROM units WHERE kind='section'").fetchone()[0]
    f.write_text("x")
    assert cli(built, "edit", "MINI", sec, "--file", str(f)) == 1 and cli(built, "unit", "MINI", "u9999") == 1
    assert cli(built, "bullets", "MINI", u, "--from-text") == 0
    capsys.readouterr()
    assert cli(built, "bullets", "MINI", u, "--show") == 0 and capsys.readouterr().out == PEP + "\n"
    payloads = " ".join(r[0] for r in db(built).execute("SELECT payload FROM events"))
    assert "clusters" not in payloads and "cleanly" not in payloads   # events never hold paper text


def test_commands_reject(built):
    conn, u = db(built), uid(built, PEP)
    caption = conn.execute("SELECT id FROM units WHERE kind='caption'").fetchone()[0]
    run = lambda cmd: (lambda r: (r.status, r.reason))(execute(conn, cmd, "author", "cli"))
    assert run(SetBullets("u9999", "x", None)) == ("rejected", "unknown unit")
    assert run(AcceptBullets(u, "h")) == ("rejected", "the unit has no bullets")
    run(SetBullets(u, "- a", None))
    assert run(AcceptBullets(u, "h"))[0] == "rejected" and run(AcceptBullets(u, text_hash("- a")))[0] == "applied"
    assert run(ProposeEdit("u9999", "x", "h", "cli"))[0] == run(ProposeEdit(caption, "x", "h", "cli"))[0] == "rejected"
    assert run(WithdrawEdit(u)) == ("rejected", "no pending edit")
    e = propose(built, u, NEW)
    assert run(ProposeEdit(u, NEW + "\n", text_hash(PEP), "cli")) == ("noop", "already queued as e0001")
    assert run(WithdrawEdit(u))[0] == "applied" and edit(built, e)["status"] == "withdrawn"
    assert run(DecideEdit("e9999", "applied"))[0] == run(DecideEdit(e, "pending"))[0] == "rejected"


def test_changes(built, repos, mini_dir, capsys):
    u, cat = uid(built, PEP), uid(built, CAT)
    change(note(built, u), PEP, NEW)
    build_paper(built, "MINI")
    first = git(work(built), "rev-parse", "HEAD^")
    text = (work(built) / "main.tex").read_text().replace(CAT + "\n", "A wholly new thought about zinc.\n")
    git(repos.source, "pull", "-q", "--ff-only")
    commit_file(repos, "main.tex", text)
    sync_paper(built, "MINI")
    new = uid(built, "zinc")
    capsys.readouterr()
    assert cli(built, "changes", "MINI", "--json") == 0
    co, build, init = [c for c in json.loads(capsys.readouterr().out) if c["sha"]]
    assert (co["origin"], build["origin"], init["origin"], init["first"]) == ("overleaf", "build", "git", True)
    assert [x["id"] for x in build["changed"]] == [u] and build["added"] == build["retired"] == []
    assert build["changed"][0]["section"] == "Conclusion" and build["commands"] == {"edits proposed": 1}
    assert ([x["id"] for x in co["added"]], [x["id"] for x in co["retired"]], co["changed"]) == ([new], [cat], [])
    assert co["commands"] == {"edits applied": 1}
    assert cli(built, "changes", "MINI", "--since", first[:8]) == 0
    out = capsys.readouterr().out
    assert out.count("Conclusion") == 1 and "first snapshot" not in out and f"changed {u} paragraph in Conclusion" in out
    assert cli(built, "changes", "MINI", "--last", "1") == 0 and "papergraph build" not in capsys.readouterr().out
    assert cli(built, "changes", "MINI", "--since", "ffff") == 1
    assert f"changed {u} paragraph" in report(built, "changes") and "papergraph build: 1 units" in report(built, "changes")
