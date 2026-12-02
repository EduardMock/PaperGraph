import pytest

from papergraph.config import load_config

SAMPLE = """
state_dir = "state"
vaults_root = "/tmp/vaults"

[[paper]]
key = "MINI"
overleaf_id = "abc"
branch = "main"
main = "main.tex"
si = "SI.tex"
source_clone = "/tmp/clone"
abstract_macro = "normalsize"
default_mode = "observe"
[paper.word_targets]
[paper.section_modes]
"""


def test_paths(tmp_path):
    (tmp_path / "config.toml").write_text(SAMPLE)
    cfg = load_config(tmp_path / "config.toml")
    assert cfg.db_path("MINI") == tmp_path / "state" / "MINI.sqlite"
    assert cfg.mirror_path("MINI") == tmp_path / "state" / "clones" / "abc.git"
    assert cfg.vault_path("MINI").name == "PaperGraph-MINI"
    assert cfg.vault_git_path("MINI") == tmp_path / "state" / "vault-git" / "MINI.git"
    assert cfg.lock_path("MINI") == tmp_path / "state" / "MINI.lock"
    p = cfg.papers["MINI"]
    assert p.default_mode == "observe"
    assert p.word_targets == {} and p.section_modes == {}
    assert p.source_clone.name == "clone"


def test_unknown_mode_rejected(tmp_path):
    path_with_bad_mode = tmp_path / "config.toml"
    path_with_bad_mode.write_text(SAMPLE.replace('default_mode = "observe"', 'default_mode = "auto"'))
    with pytest.raises(ValueError):
        load_config(path_with_bad_mode)


def test_modes_defined_once():
    from papergraph import commands, config
    assert config.MODES is commands.MODES
