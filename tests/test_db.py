import sqlite3

import pytest

from papergraph.db import PHASE1_TABLES, next_id


def test_schema_tables(conn):
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert PHASE1_TABLES <= names
    assert {"meta", "id_seq", "events", "snapshots", "units", "sentences", "unit_history", "refs", "todos",
            "dormant", "findings", "notes", "section_settings", "vault_files", "sync_runs", "fts"} == set(PHASE1_TABLES)


def test_next_id_never_reuses(conn):
    assert [next_id(conn, "u"), next_id(conn, "u")] == ["u0001", "u0002"]
    conn.execute("DELETE FROM units")
    assert next_id(conn, "u") == "u0003"
    assert next_id(conn, "s", width=5) == "s00001"


def test_next_id_inside_transaction(conn):
    conn.execute("BEGIN")
    assert next_id(conn, "u") == "u0001"
    conn.rollback()
    assert next_id(conn, "u") == "u0001"


def test_events_append_only(conn):
    conn.execute("INSERT INTO events(ts,actor,surface,command,payload,result) VALUES('t','a','cli','X','{}','applied')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE events SET actor='b'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM events")
