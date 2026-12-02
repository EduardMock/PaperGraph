from papergraph.cli import main


def test_cli_todos_search_show(cfg, capsys):
    c = ["--config", str(cfg.root / "config.toml")]
    assert main(c + ["sync", "--paper", "MINI"]) == 0
    assert main(c + ["todos", "MINI"]) == 0 and "grant number" in capsys.readouterr().out
    assert main(c + ["search", "MINI", "isomers"]) == 0 and main(c + ["search", "MINI", "zzzz"]) == 1
    capsys.readouterr()
    assert main(c + ["show", "MINI", "main.tex:26"]) == 0 and "s0" in capsys.readouterr().out

def test_unknown_paper(cfg):
    assert main(["--config", str(cfg.root / "config.toml"), "sync", "--paper", "NOPE"]) == 2
