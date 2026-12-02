from papergraph.commands import execute
from papergraph.vault.render import NOTES_MARKER, render_vault
from papergraph.vault.writer import commit_vault, ingest_user_edits, write_vault
from helpers import snap


def roundtrip(conn, paper, vault):
    for cmd in ingest_user_edits(conn, vault): execute(conn, cmd, "edm", "vault")
    return write_vault(conn, vault, render_vault(conn, paper), main=paper.main)

def test_first_write_then_zero(synced, paper, tmp_path):
    v = tmp_path / "v"; first = roundtrip(synced, paper, v)
    mt = {p: (v / p).stat().st_mtime_ns for p in first.written}
    second = roundtrip(synced, paper, v)
    assert len(first.written) >= 12 and second.written == [] and second.unchanged == len(first.written)
    assert {p: (v / p).stat().st_mtime_ns for p in first.written} == mt

def test_user_note_survives(synced, paper, tmp_path):
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "sections/introduction.md"
    p.write_text(p.read_text() + "LDA is unused, cut?\n")
    roundtrip(synced, paper, v)
    assert p.read_text().rstrip().endswith("LDA is unused, cut?")
    assert synced.execute("SELECT surface FROM events ORDER BY seq DESC LIMIT 1").fetchone()[0] == "vault"

def test_marker_deleted_keeps_text(synced, paper, tmp_path):                 # Review Focus 4
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "sections/introduction.md"
    p.write_text("my whole new text without marker\n")
    roundtrip(synced, paper, v)
    assert "my whole new text without marker" in p.read_text() and NOTES_MARKER in p.read_text()

def test_crlf_is_not_a_user_edit(synced, paper, tmp_path):                   # Review Focus 4
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "sections/introduction.md"
    p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
    assert ingest_user_edits(synced, v) == []

def test_conflict_copy_ignored(synced, paper, tmp_path):                     # Review Focus 4
    v = tmp_path / "v"; roundtrip(synced, paper, v)
    (v / "sections/introduction-PC-conflict.md").write_text("x"); (v / "my-own-note.md").write_text("y")
    r = roundtrip(synced, paper, v)
    assert r.deleted == [] and (v / "my-own-note.md").read_text() == "y" and (v / "sections/introduction-PC-conflict.md").exists()

def test_stale_file_deleted(synced, paper, tmp_path, mini_dir):
    v = tmp_path / "v"; roundtrip(synced, paper, v)
    snap(synced, (mini_dir / "main.tex").read_text().replace("\\subsection{Catalyst}\n", ""), "a2", "a1")
    assert roundtrip(synced, paper, v).deleted == ["sections/catalyst.md"]

def test_commit_outside_vault(synced, paper, tmp_path):
    v = tmp_path / "v"; g = tmp_path / "state" / "vault-git" / "MINI.git"; roundtrip(synced, paper, v)
    assert commit_vault(v, g, "papergraph: MINI: a1") is not None and commit_vault(v, g, "papergraph: MINI: a1") is None
    assert not (v / ".git").exists()

def test_no_open_transaction_and_tmp_excluded(synced, paper, tmp_path):
    v = tmp_path / "v"; roundtrip(synced, paper, v)
    assert not synced.in_transaction
    p = v / "sections/introduction.md"; p.write_text(p.read_text() + "note\n")
    assert len(ingest_user_edits(synced, v)) == 1 and not synced.in_transaction
    assert not list(v.rglob(".pg-tmp-*"))

def test_edit_to_generated_part_only_is_not_a_note(synced, paper, tmp_path):
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "sections/introduction.md"
    p.write_text("scribble\n" + p.read_text())
    assert ingest_user_edits(synced, v) == []
    assert "sections/introduction.md" in roundtrip(synced, paper, v).written

def test_deleted_tracked_file_is_rewritten(synced, paper, tmp_path):
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "sections/introduction.md"
    p.unlink()
    assert ingest_user_edits(synced, v) == [] and roundtrip(synced, paper, v).written == ["sections/introduction.md"]
