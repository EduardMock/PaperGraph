import pytest

from papergraph.commands import (
    HANDLERS, STALE_MARKER, DismissFinding, SetNote, SetSectionMode, SetWordTarget, execute,
)
from papergraph.textnorm import text_hash


def test_one_event_per_command(conn):
    r = execute(conn, SetNote("u0001", "my note", None), "edm", "cli")
    rows = conn.execute("SELECT command, result, surface FROM events").fetchall()
    assert r.status == "applied" and [tuple(x) for x in rows] == [("SetNote", "applied", "cli")]
    assert conn.execute("SELECT body FROM notes WHERE owner_id='u0001'").fetchone()[0] == "my note"


def test_same_note_is_noop(conn):
    execute(conn, SetNote("u0001", "a", None), "edm", "cli")
    assert execute(conn, SetNote("u0001", "a", None), "edm", "cli").status == "noop"


def test_stale_note_keeps_both(conn):
    execute(conn, SetNote("u0001", "first", None), "edm", "web")
    execute(conn, SetNote("u0001", "second", text_hash("something else")), "edm", "vault")
    assert conn.execute("SELECT body FROM notes").fetchone()[0] == "second" + STALE_MARKER + "first"


def test_unknown_fp_rejected(conn):
    r = execute(conn, DismissFinding("nope", "x"), "edm", "cli")
    assert r.status == "rejected" and conn.execute("SELECT result FROM events").fetchone()[0] == "rejected"


def test_dismiss(conn):
    conn.execute("INSERT INTO findings(fp,rule,severity,message,status) VALUES('f1','r','warn','m','open')")
    r = execute(conn, DismissFinding("f1", "known"), "edm", "cli")
    assert tuple(conn.execute("SELECT status, dismissed_seq FROM findings").fetchone()) == ("dismissed", r.seq)


def test_bad_mode_rejected(conn):
    assert execute(conn, SetSectionMode("u0001", "auto"), "edm", "cli").status == "rejected"


def test_word_target(conn):
    execute(conn, SetWordTarget("u0001", 900), "edm", "cli")
    assert conn.execute("SELECT word_target FROM section_settings WHERE section_id='u0001'").fetchone()[0] == 900


def test_handler_error_rolls_back(conn, monkeypatch):
    monkeypatch.setitem(HANDLERS, SetWordTarget, lambda c, cmd, seq: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        execute(conn, SetWordTarget("u0001", 1), "edm", "cli")
    assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == 0
