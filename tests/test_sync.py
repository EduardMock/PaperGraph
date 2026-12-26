import fcntl

import pytest

from papergraph.cli import main
from papergraph.db import connect
from papergraph.sync import Locked, sync_paper
from gitutil import commit_file, git


def test_sync_writes_vault(cfg):
    r = sync_paper(cfg, "MINI")
    assert r.changed and (cfg.vault_path("MINI") / "wiki/index.md").exists() and r.findings_open == 3

def test_second_sync_zero_writes(cfg):
    sync_paper(cfg, "MINI"); r = sync_paper(cfg, "MINI")
    assert not r.changed and r.write.written == [] and r.stats is None

def test_unchanged_sha_no_snapshot(cfg):
    sync_paper(cfg, "MINI"); sync_paper(cfg, "MINI")
    assert connect(cfg.db_path("MINI")).execute("SELECT count(*) FROM snapshots").fetchone()[0] == 1

def test_new_commit_updates(cfg, repos, mini_dir):
    sync_paper(cfg, "MINI")
    commit_file(repos, "main.tex", (mini_dir / "main.tex").read_text().replace("614", "612"))
    r = sync_paper(cfg, "MINI")
    assert r.changed and r.stats.sentences_retired == 0 and r.write.written != []

def test_no_push_and_source_untouched(cfg, repos):
    refs = git(repos.remote, "for-each-ref"); head = git(repos.source, "rev-parse", "HEAD")
    sync_paper(cfg, "MINI")
    assert git(repos.remote, "for-each-ref") == refs and git(repos.source, "rev-parse", "HEAD") == head
    assert git(repos.source, "status", "--porcelain") == ""

def test_lock(cfg):
    with open(cfg.lock_path("MINI"), "w") as fh:          # parent dir created by the fixture
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(Locked): sync_paper(cfg, "MINI")
        assert main(["--config", str(cfg.root / "config.toml"), "sync", "--paper", "MINI"]) == 75

def test_config_settings_applied_once(cfg, capsys):
    path = cfg.root / "config.toml"
    path.write_text(path.read_text() + "[paper.word_targets]\nsec-pep = 5\nnosuch = 9\n"
                    "[paper.section_modes]\nintroduction = \"suggest\"\n")
    c = ["--config", str(path)]
    assert main(c + ["sync", "--paper", "MINI"]) == 0 and "nosuch" in capsys.readouterr().err
    assert main(c + ["sync", "--paper", "MINI", "--force"]) == 0
    db = connect(cfg.db_path("MINI"))
    assert db.execute("SELECT count(*) FROM events WHERE command IN ('SetWordTarget','SetSectionMode')").fetchone()[0] == 2
    assert db.execute("SELECT count(*) FROM findings WHERE rule='word-budget'").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM sync_runs WHERE status='ok'").fetchone()[0] == 2

def test_lint_failure_is_retried(cfg, monkeypatch):
    import papergraph.sync as sync_mod
    real = sync_mod.record_findings
    def boom(*a, **k): raise RuntimeError("lint store failed")
    monkeypatch.setattr(sync_mod, "record_findings", boom)
    with pytest.raises(RuntimeError, match="lint store failed"): sync_paper(cfg, "MINI")
    db = connect(cfg.db_path("MINI"))
    assert db.execute("SELECT status FROM sync_runs").fetchall()[-1][0] == "error"
    assert db.execute("SELECT count(*) FROM findings").fetchone()[0] == 0
    monkeypatch.setattr(sync_mod, "record_findings", real)
    r = sync_paper(cfg, "MINI")
    assert not r.changed and r.findings_open == 3
    assert db.execute("SELECT count(*) FROM snapshots").fetchone()[0] == 1

def test_fetch_failure_records_error_run(cfg, repos, monkeypatch):
    from papergraph.gitmirror import Mirror
    def boom(self): raise RuntimeError("git fetch failed: auth")
    monkeypatch.setattr(Mirror, "fetch", boom)
    with pytest.raises(RuntimeError, match="auth"): sync_paper(cfg, "MINI")
    assert main(["--config", str(cfg.root / "config.toml"), "sync", "--paper", "MINI"]) == 1
    rows = connect(cfg.db_path("MINI")).execute("SELECT status, sha FROM sync_runs").fetchall()
    assert [tuple(r) for r in rows] == [("error", None), ("error", None)]

def test_no_bibliography_skips_cite_unknown_key(cfg, repos, mini_dir):
    text = (mini_dir / "main.tex").read_text().replace("used density.", "used density \\cite{nosuch2020}.")
    commit_file(repos, "main.tex", text)
    git(repos.source, "rm", "-q", "references.bib"); git(repos.source, "commit", "-qm", "drop bib")
    git(repos.source, "push", "-q", "origin", "main")
    sync_paper(cfg, "MINI")
    db = connect(cfg.db_path("MINI"))
    assert db.execute("SELECT count(*) FROM findings WHERE rule='cite-unknown-key'").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM refs WHERE kind='cite'").fetchone()[0] > 0

def test_dismissed_block_finding_survives_paragraph_edit(cfg, repos, mini_dir):
    base = (mini_dir / "main.tex").read_text()
    old = "Peptides cluster cleanly \\TODO{cite data}."
    para = ("Peptides cluster {cleanly in every run we made. The second sentence stays the same in all versions. "
            "The third sentence is TAIL.")
    commit_file(repos, "main.tex", base.replace(old, para.replace("TAIL", "short")))
    sync_paper(cfg, "MINI")
    db = connect(cfg.db_path("MINI"))
    fp, uid = db.execute("SELECT fp, unit_id FROM findings WHERE rule='brace-unbalanced'").fetchone()
    assert uid is not None and db.execute("SELECT kind FROM units WHERE id=?", (uid,)).fetchone()[0] == "paragraph"
    assert main(["--config", str(cfg.root / "config.toml"), "dismiss", "MINI", fp, "--reason", "known"]) == 0
    commit_file(repos, "main.tex", "\n\n" + base.replace(old, para.replace("TAIL", "a little longer now")))
    sync_paper(cfg, "MINI")
    rows = db.execute("SELECT fp, status FROM findings WHERE rule='brace-unbalanced'").fetchall()
    assert [tuple(r) for r in rows] == [(fp, "dismissed")]
    commit_file(repos, "main.tex", base.replace(old, para.replace("TAIL", "short").replace("{cleanly", "cleanly")))
    sync_paper(cfg, "MINI")
    assert db.execute("SELECT count(*) FROM findings WHERE rule='brace-unbalanced' AND status='open'").fetchone()[0] == 0
    assert db.execute("SELECT status FROM findings WHERE fp=?", (fp,)).fetchone()[0] == "dismissed"

def test_open_block_finding_resolves_when_fixed(cfg, repos, mini_dir):
    base = (mini_dir / "main.tex").read_text()
    old = "Peptides cluster cleanly \\TODO{cite data}."
    commit_file(repos, "main.tex", base.replace(old, "Peptides cluster {cleanly in every run we made."))
    sync_paper(cfg, "MINI")
    db = connect(cfg.db_path("MINI"))
    fp = db.execute("SELECT fp FROM findings WHERE rule='brace-unbalanced'").fetchone()[0]
    commit_file(repos, "main.tex", base.replace(old, "Peptides cluster cleanly in every run we made."))
    sync_paper(cfg, "MINI")
    assert db.execute("SELECT status FROM findings WHERE fp=?", (fp,)).fetchone()[0] == "resolved"

def test_edit_between_ingest_and_write_survives_sync(cfg, repos, mini_dir, monkeypatch):
    import papergraph.sync as sync_mod
    sync_paper(cfg, "MINI")
    p = cfg.vault_path("MINI") / "wiki/sections/introduction.md"
    commit_file(repos, "main.tex", (mini_dir / "main.tex").read_text().replace("groups similar frames", "groups related frames"))
    real = sync_mod.apply_user_edits
    def late_edit(*a, **k):
        out = real(*a, **k)
        p.write_text(p.read_text() + "saved during sync\n")
        return out
    monkeypatch.setattr(sync_mod, "apply_user_edits", late_edit)
    r = sync_paper(cfg, "MINI")
    assert r.write.skipped == ["wiki/sections/introduction.md"] and p.read_text().endswith("saved during sync\n")
    monkeypatch.setattr(sync_mod, "apply_user_edits", real)
    r = sync_paper(cfg, "MINI")
    assert r.write.skipped == [] and "groups related frames" in p.read_text() and p.read_text().endswith("saved during sync\n")


def test_multi_file_paper_end_to_end(cfg, repos):
    from papergraph.gitmirror import Mirror
    from papergraph.invariants import check_invariants
    from papergraph.serve import graph_data
    commit_file(repos, "sections/intro.tex", "\\section{Intro}\nThe first file speaks. See Section~\\ref{sec:b}.\n")
    commit_file(repos, "appendix/intro.tex", "\\section{Intro}\\label{sec:b}\nThe second file speaks.\n\n"
                                             "\\input{appendix/more}\n")
    commit_file(repos, "appendix/more.tex", "\\subsection{More}\nMore text here.\n")
    commit_file(repos, "main.tex", "\\documentclass{article}\n\\begin{document}\n\\input{sections/intro}\n"
                                   "\\include{appendix/intro}\n\\input{gone}\n\\end{document}\n")
    sync_paper(cfg, "MINI")
    db = connect(cfg.db_path("MINI"))
    secs = db.execute("SELECT title, file, parent_id FROM units WHERE kind='section' AND retired_snapshot IS NULL "
                      "ORDER BY ord").fetchall()
    assert [(r["title"], r["file"]) for r in secs] == [("Intro", "sections/intro.tex"), ("Intro", "appendix/intro.tex"),
                                                       ("More", "appendix/more.tex"), ("Extra figures", "SI.tex")]
    vault = cfg.vault_path("MINI")
    assert (vault / "wiki/sections/sections-intro-intro.md").is_file() and (vault / "wiki/sections/appendix-intro-sec-b.md").is_file()
    assert (vault / "wiki/sections/appendix-more-more.md").is_file()
    assert db.execute("SELECT resolved FROM refs WHERE target='sec:b'").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM findings WHERE rule='input-missing' AND status='open'").fetchone()[0] == 1
    paper = cfg.papers["MINI"]
    assert check_invariants(db, vault, Mirror(cfg.mirror_path("MINI")), paper, cfg.state_dir) == []
    g = graph_data(db, paper)
    assert {n["file"] for n in g["nodes"] if n["main"]} == {"sections/intro.tex", "appendix/intro.tex", "appendix/more.tex"}
    # an edit in an included file reaches the paragraph
    commit_file(repos, "appendix/more.tex", "\\subsection{More}\nMore text here, now edited.\n")
    assert sync_paper(cfg, "MINI").changed
    assert db.execute("SELECT count(*) FROM units WHERE kind='paragraph' AND retired_snapshot IS NULL "
                      "AND text_plain LIKE '%now edited%'").fetchone()[0] == 1


def test_newer_parser_reparses_the_same_commit(cfg):
    """When the parser or text rules change, the stored commit is parsed again in place: ids stay,
    hashes and offsets follow the new parser, and check stays clean."""
    from papergraph.db import connect
    from papergraph.cli import main
    sync_paper(cfg, "MINI")
    conn = connect(cfg.db_path("MINI"))
    ids = sorted(r[0] for r in conn.execute("SELECT id FROM sentences WHERE retired_snapshot IS NULL"))
    conn.execute("UPDATE sentences SET text_hash='stale'")          # hashes from an older parser
    conn.execute("UPDATE meta SET value='0' WHERE key='text_version'")
    conn.commit()
    r = sync_paper(cfg, "MINI")
    assert r.changed and conn.execute("SELECT count(*) FROM snapshots").fetchone()[0] == 1
    assert sorted(r[0] for r in conn.execute("SELECT id FROM sentences WHERE retired_snapshot IS NULL")) == ids
    assert conn.execute("SELECT count(*) FROM sentences WHERE text_hash='stale'").fetchone()[0] == 0
    conn.close()
    assert main(["--config", str(cfg.root / "config.toml"), "check", "MINI"]) == 0
    assert not sync_paper(cfg, "MINI").changed
