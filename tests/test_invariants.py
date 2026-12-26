from papergraph.cli import main
from papergraph.db import connect
from papergraph.gitmirror import Mirror
from papergraph.invariants import check_invariants
from papergraph.store import current_sentences
from papergraph.sync import sync_paper
from gitutil import commit_file


def run(cfg):
    return check_invariants(connect(cfg.db_path("MINI")), cfg.vault_path("MINI"), Mirror(cfg.mirror_path("MINI")), cfg.papers["MINI"], cfg.state_dir)

def test_clean_passes(synced_cfg):
    assert run(synced_cfg) == []

def test_overlap_detected(synced_cfg):
    c = connect(synced_cfg.db_path("MINI")); s = current_sentences(c)[1]
    c.execute("UPDATE sentences SET start_off = start_off - 5 WHERE id=?", (s["id"],)); c.commit()
    assert "I1" in {v.code for v in run(synced_cfg)}

def test_hash_drift_detected(synced_cfg):
    c = connect(synced_cfg.db_path("MINI")); c.execute("UPDATE sentences SET text_hash='x' WHERE ord=0"); c.commit()
    assert "I3" in {v.code for v in run(synced_cfg)}

def test_missing_vault_file(synced_cfg):
    (synced_cfg.vault_path("MINI") / "wiki/reports/words.md").unlink()
    assert [v.code for v in run(synced_cfg)] == ["I6"]

def test_git_dir_in_vault(synced_cfg):
    (synced_cfg.vault_path("MINI") / ".git").mkdir()
    assert "I8" in {v.code for v in run(synced_cfg)}

def test_papergraph_commit_in_observe(synced_cfg, repos):
    commit_file(repos, "main.tex", "x", message="papergraph: MINI: test"); sync_paper(synced_cfg, "MINI")
    assert "I11" in {v.code for v in run(synced_cfg)}

def test_findings_do_not_fail(cfg, repos, mini_dir):
    commit_file(repos, "main.tex", (mini_dir / "spliced.tex").read_text()); sync_paper(cfg, "MINI")
    c = ["--config", str(cfg.root / "config.toml")]
    assert main(c + ["check", "MINI"]) == 0 and main(c + ["check", "MINI", "--strict"]) == 1

def test_forbidden_string_only_in_generated_part(synced_cfg):
    p = synced_cfg.vault_path("MINI") / "wiki/sections/introduction.md"
    original = p.read_text()
    p.write_text(original + "- [ ] my own task \\cite{x}\n")
    assert run(synced_cfg) == []
    p.write_text("- [ ] generated\n" + original)
    assert [v.code for v in run(synced_cfg)] == ["I7"]
