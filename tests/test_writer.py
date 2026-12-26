from papergraph.commands import SetNote, execute
from papergraph.vault.render import NOTES_MARKER, render_vault, split_notes
from papergraph.vault.writer import apply_user_edits, commit_vault, write_vault
from helpers import snap


def roundtrip(conn, paper, vault):
    apply_user_edits(conn, vault, main=paper.main, actor="author")
    return write_vault(conn, vault, render_vault(conn, paper), main=paper.main)

def test_first_write_then_zero(synced, paper, tmp_path):
    v = tmp_path / "v"; first = roundtrip(synced, paper, v)
    mt = {p: (v / p).stat().st_mtime_ns for p in first.written}
    second = roundtrip(synced, paper, v)
    assert len(first.written) >= 12 and second.written == [] and second.unchanged == len(first.written)
    assert {p: (v / p).stat().st_mtime_ns for p in first.written} == mt

def test_user_note_survives(synced, paper, tmp_path):
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "wiki/sections/introduction.md"
    p.write_text(p.read_text() + "LDA is unused, cut?\n")
    roundtrip(synced, paper, v)
    assert p.read_text().rstrip().endswith("LDA is unused, cut?")
    assert synced.execute("SELECT surface FROM events ORDER BY seq DESC LIMIT 1").fetchone()[0] == "vault"

def test_marker_deleted_keeps_text(synced, paper, tmp_path):                 # Review Focus 4
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "wiki/sections/introduction.md"
    p.write_text("my whole new text without marker\n")
    roundtrip(synced, paper, v)
    assert "my whole new text without marker" in p.read_text() and NOTES_MARKER in p.read_text()

def test_crlf_is_not_a_user_edit(synced, paper, tmp_path):                   # Review Focus 4
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "wiki/sections/introduction.md"
    p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
    assert apply_user_edits(synced, v, main=paper.main, actor="author") == 0

def test_conflict_copy_ignored(synced, paper, tmp_path):                     # Review Focus 4
    v = tmp_path / "v"; roundtrip(synced, paper, v)
    (v / "wiki/sections/introduction-PC-conflict.md").write_text("x"); (v / "my-own-note.md").write_text("y")
    r = roundtrip(synced, paper, v)
    assert r.deleted == [] and (v / "my-own-note.md").read_text() == "y" and (v / "wiki/sections/introduction-PC-conflict.md").exists()

def test_stale_file_deleted(synced, paper, tmp_path, mini_dir):
    v = tmp_path / "v"; roundtrip(synced, paper, v)
    snap(synced, (mini_dir / "main.tex").read_text().replace("\\subsection{Catalyst}\n", ""), "a2", "a1")
    assert roundtrip(synced, paper, v).deleted == ["wiki/sections/catalyst.md"]

def test_commit_outside_vault(synced, paper, tmp_path):
    v = tmp_path / "v"; g = tmp_path / "state" / "vault-git" / "MINI.git"; roundtrip(synced, paper, v)
    assert commit_vault(v, g, "papergraph: MINI: a1") is not None and commit_vault(v, g, "papergraph: MINI: a1") is None
    assert not (v / ".git").exists()

def test_no_open_transaction_and_tmp_excluded(synced, paper, tmp_path):
    v = tmp_path / "v"; roundtrip(synced, paper, v)
    assert not synced.in_transaction
    p = v / "wiki/sections/introduction.md"; p.write_text(p.read_text() + "note\n")
    assert apply_user_edits(synced, v, main=paper.main, actor="author") == 1 and not synced.in_transaction
    assert not list(v.rglob(".pg-tmp-*"))

def test_edit_to_generated_part_only_is_not_a_note(synced, paper, tmp_path):
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "wiki/sections/introduction.md"
    p.write_text("scribble\n" + p.read_text())
    assert apply_user_edits(synced, v, main=paper.main, actor="author") == 0
    assert "wiki/sections/introduction.md" in roundtrip(synced, paper, v).written

def test_deleted_tracked_file_is_rewritten(synced, paper, tmp_path):
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "wiki/sections/introduction.md"
    p.unlink()
    assert apply_user_edits(synced, v, main=paper.main, actor="author") == 0 and roundtrip(synced, paper, v).written == ["wiki/sections/introduction.md"]


def test_crash_before_tracking_owner_change_keeps_note(synced, paper, tmp_path, mini_dir):   # review fix 1
    v = tmp_path / "v"; text = (mini_dir / "main.tex").read_text()
    cat = synced.execute("SELECT id FROM units WHERE slug='catalyst' AND retired_snapshot IS NULL").fetchone()[0]
    execute(synced, SetNote(cat, "OLD CAT NOTE", None), "author", "vault")
    snap(synced, text.replace("\\subsection{Catalyst}\n", ""), "a2", "a1")
    roundtrip(synced, paper, v)
    assert synced.execute("SELECT owner_id FROM vault_files WHERE path='wiki/sections/catalyst.md'").fetchone()[0] == cat
    snap(synced, text, "a3", "a2")
    new = synced.execute("SELECT id FROM units WHERE slug='catalyst' AND retired_snapshot IS NULL").fetchone()[0]
    assert new != cat
    # crash: rendered file written to disk, vault_files not updated
    (v / "wiki/sections/catalyst.md").write_text(render_vault(synced, paper)["wiki/sections/catalyst.md"])
    roundtrip(synced, paper, v)
    assert synced.execute("SELECT body FROM notes WHERE owner_id=?", (cat,)).fetchone()[0] == "OLD CAT NOTE"

def test_non_utf8_file_does_not_abort(synced, paper, tmp_path):
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "wiki/sections/introduction.md"
    p.write_bytes(p.read_bytes() + b"caf\xe9\n")
    apply_user_edits(synced, v, main=paper.main, actor="author")
    assert [r[0] for r in synced.execute("SELECT body FROM notes")] == ["caf\ufffd"]


def test_edit_saved_after_ingest_is_not_overwritten(synced, paper, tmp_path, mini_dir):
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "wiki/sections/introduction.md"
    snap(synced, (mini_dir / "main.tex").read_text().replace("groups similar frames", "groups related frames"), "a2", "a1")
    p.write_text(p.read_text() + "late edit\n")          # saved between ingest and write
    r = write_vault(synced, v, render_vault(synced, paper), main=paper.main)
    assert r.skipped == ["wiki/sections/introduction.md"] and "wiki/sections/introduction.md" not in r.written
    assert p.read_text().endswith("late edit\n")
    r = roundtrip(synced, paper, v)                       # next sync ingests it, then rewrites the file
    assert r.skipped == [] and "wiki/sections/introduction.md" in r.written
    assert split_notes(p.read_text())[1] == "late edit" and "groups related frames" in p.read_text()


def test_edited_file_is_not_deleted_before_ingest(synced, paper, tmp_path, mini_dir):
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "wiki/sections/catalyst.md"
    snap(synced, (mini_dir / "main.tex").read_text().replace("\\subsection{Catalyst}\n", ""), "a2", "a1")
    p.write_text(p.read_text() + "keep this\n")
    r = write_vault(synced, v, render_vault(synced, paper), main=paper.main)
    assert r.skipped == ["wiki/sections/catalyst.md"] and r.deleted == [] and p.exists()
    r = roundtrip(synced, paper, v)
    assert r.deleted == [] and "status: removed" in p.read_text() and split_notes(p.read_text())[1] == "keep this"


def test_deliberate_note_clear(synced, paper, tmp_path):
    v = tmp_path / "v"; roundtrip(synced, paper, v); p = v / "wiki/sections/introduction.md"
    p.write_text(p.read_text() + "temporary thought\n"); roundtrip(synced, paper, v)
    uid = synced.execute("SELECT owner_id FROM vault_files WHERE path='wiki/sections/introduction.md'").fetchone()[0]
    assert synced.execute("SELECT body FROM notes WHERE owner_id=?", (uid,)).fetchone()[0] == "temporary thought"
    gen, _ = split_notes(p.read_text()); p.write_text(gen)
    roundtrip(synced, paper, v)
    assert synced.execute("SELECT body FROM notes WHERE owner_id=?", (uid,)).fetchone()[0] == ""
    assert split_notes(p.read_text())[1] == ""


def test_obsidian_config_written_once(tmp_path):
    import json
    from papergraph.vault.writer import ensure_obsidian_config
    v = tmp_path / "v"
    v.mkdir()
    assert ensure_obsidian_config(v) is True
    graph = json.loads((v / ".obsidian/graph.json").read_text())
    assert graph["colorGroups"][0] == {"query": "tag:#flag/key", "color": {"a": 1, "rgb": 0xB98300}}
    (v / ".obsidian/graph.json").write_text("{}")                      # the user, or Obsidian, changed it
    assert ensure_obsidian_config(v) is False and (v / ".obsidian/graph.json").read_text() == "{}"
