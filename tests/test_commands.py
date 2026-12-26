import pytest

from papergraph.commands import (
    HANDLERS, STALE_MARKER, DismissFinding, SetNote, SetSectionMode, SetWordTarget, execute,
)
from papergraph.textnorm import text_hash


def test_one_event_per_command(conn):
    r = execute(conn, SetNote("u0001", "my note", None), "author", "cli")
    rows = conn.execute("SELECT command, result, surface FROM events").fetchall()
    assert r.status == "applied" and [tuple(x) for x in rows] == [("SetNote", "applied", "cli")]
    assert conn.execute("SELECT body FROM notes WHERE owner_id='u0001'").fetchone()[0] == "my note"


def test_same_note_is_noop(conn):
    execute(conn, SetNote("u0001", "a", None), "author", "cli")
    assert execute(conn, SetNote("u0001", "a", None), "author", "cli").status == "noop"


def test_stale_note_keeps_both(conn):
    execute(conn, SetNote("u0001", "first", None), "author", "web")
    execute(conn, SetNote("u0001", "second", text_hash("something else")), "author", "vault")
    assert conn.execute("SELECT body FROM notes").fetchone()[0] == "second" + STALE_MARKER + "first"


def test_unknown_fp_rejected(conn):
    r = execute(conn, DismissFinding("nope", "x"), "author", "cli")
    assert r.status == "rejected" and conn.execute("SELECT result FROM events").fetchone()[0] == "rejected"


def test_dismiss(conn):
    conn.execute("INSERT INTO findings(fp,rule,severity,message,status) VALUES('f1','r','warn','m','open')")
    conn.commit()
    r = execute(conn, DismissFinding("f1", "known"), "author", "cli")
    assert tuple(conn.execute("SELECT status, dismissed_seq FROM findings").fetchone()) == ("dismissed", r.seq)


def test_bad_mode_rejected(conn):
    assert execute(conn, SetSectionMode("u0001", "auto"), "author", "cli").status == "rejected"


def test_word_target(conn):
    execute(conn, SetWordTarget("u0001", 900), "author", "cli")
    assert conn.execute("SELECT word_target FROM section_settings WHERE section_id='u0001'").fetchone()[0] == 900


def test_handler_error_rolls_back(conn, monkeypatch):
    monkeypatch.setitem(HANDLERS, SetWordTarget, lambda c, cmd, seq: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        execute(conn, SetWordTarget("u0001", 1), "author", "cli")
    assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == 0


def test_open_transaction_is_refused_and_untouched(conn):
    conn.execute("INSERT INTO meta(key, value) VALUES('k','v')")
    with pytest.raises(RuntimeError):
        execute(conn, SetWordTarget("u0001", 1), "author", "cli")
    assert conn.in_transaction
    assert conn.execute("SELECT count(*) FROM meta").fetchone()[0] == 1
    conn.rollback()
    assert conn.execute("SELECT count(*) FROM meta").fetchone()[0] == 0


def test_note_payload_has_no_body(conn):
    execute(conn, SetNote("u0001", "secret paper text", None), "author", "cli")
    payload = conn.execute("SELECT payload FROM events").fetchone()[0]
    assert "secret paper text" not in payload and "u0001" in payload


def test_unknown_command_type(conn):
    with pytest.raises(TypeError):
        execute(conn, object(), "author", "cli")
    assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == 0


def test_mode_and_target_keep_both_columns(conn):
    execute(conn, SetSectionMode("u0001", "live"), "author", "cli")
    execute(conn, SetWordTarget("u0001", 500), "author", "cli")
    row = conn.execute("SELECT mode, word_target FROM section_settings").fetchone()
    assert tuple(row) == ("live", 500)


def test_stale_note_reason(conn):
    execute(conn, SetNote("u0001", "first", None), "author", "web")
    r = execute(conn, SetNote("u0001", "second", text_hash("other")), "author", "vault")
    assert (r.status, r.reason) == ("applied", "stale-base")


def test_next_id_joins_handler_transaction(conn, monkeypatch):
    from papergraph.db import next_id

    def handler(c, cmd, seq):
        next_id(c, "u")
        raise ZeroDivisionError

    monkeypatch.setitem(HANDLERS, SetWordTarget, handler)
    with pytest.raises(ZeroDivisionError):
        execute(conn, SetWordTarget("u0001", 1), "author", "cli")
    assert conn.execute("SELECT count(*) FROM id_seq").fetchone()[0] == 0
