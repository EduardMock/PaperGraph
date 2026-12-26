"""papergraph.query and the commands that show it: map, refs, unit, context."""
import json

import pytest

from papergraph.cli import main
from papergraph.query import context_data, map_data, refs_data, unit_data
from papergraph.store import current_units, unit_raw
from helpers import snap

SRC = """\\begin{document}
\\section{Theory}\\label{sec:t}
Both works agree \\cite{a1,b2}.
\\begin{equation}x = y \\label{eq:x}\\end{equation}

\\subsection{Detail}\\label{sec:d}
See Eq.~\\eqref{eq:x} and \\ref{nolabel} \\cite{b2}.

\\begin{table}
\\caption{Values.}\\label{tab:v}
\\begin{tabular}{ll}
A & \\cite{c3} \\\\
\\end{tabular}
\\end{table}

\\section{Results}
Table~\\ref{tab:v} lists them \\cite{b2,d4}. Alone \\cite{e5}.
\\end{document}
"""


@pytest.fixture
def q(conn):
    snap(conn, SRC, "a1")
    return conn


def _id(conn, text):
    return next(u["id"] for u in current_units(conn) if text in (u["label"] or "") or
                u["kind"] == "paragraph" and text in u["text_plain"])


def test_map(q, paper):
    units = {u["id"]: u for u in map_data(q, paper)["units"]}
    eq, detail, tab = _id(q, "eq:x"), _id(q, "See Eq"), _id(q, "tab:v")
    assert list(units) == [u["id"] for u in current_units(q) if u["kind"] != "caption"]       # reading order
    assert units[detail]["points_to"] == [{"kind": "ref", "target": "eq:x", "id": eq}, {"kind": "ref", "target": "nolabel", "id": None}]
    assert units[eq]["pointed_from"] == [detail] and units[detail]["path"] == ["Theory", "Detail"]
    assert units[tab]["pointed_from"] == [_id(q, "lists them")] and units[tab]["cites"] == ["c3"]


@pytest.mark.parametrize("rx, n", [("detail", 3), ("sec:t", 6), ("^results$", 2), ("nothing", 0)])
def test_map_section(q, paper, rx, n):
    assert len(map_data(q, paper, rx)["units"]) == n      # a section, all in it and in its subsections


def test_refs(q, paper):
    d = refs_data(q, paper)
    assert list(d["keys"]) == ["a1", "b2", "c3", "d4", "e5"] and d["groups"] == [["a1", "b2", "d4"]]
    assert d["bridges"] == ["b2"] and d["once"] == ["a1", "c3", "d4", "e5"]
    assert {tuple(t["keys"]): (t["sentences"], t["units"]) for t in d["together"]} == {
        ("a1", "b2"): (1, 1), ("b2", "d4"): (1, 1), ("b2", "e5"): (0, 1), ("d4", "e5"): (0, 1)}
    c3 = d["keys"]["c3"]["contexts"]
    assert [(c["kind"], c["unit"], c["sentence_id"]) for c in c3] == [("table", _id(q, "tab:v"), None)]


def test_refs_of_one_key(q, paper):
    d = refs_data(q, paper, "b2")
    assert d["sections"] == ["Theory", "Results"] and len(d["contexts"]) == 3
    assert {t["key"] for t in d["together"]} == {"a1", "d4", "e5"}
    with pytest.raises(LookupError):
        refs_data(q, paper, "zz")


def test_unit(q, paper):
    p = unit_data(q, paper, _id(q, "Both works"))
    assert p["raw"] == unit_raw(q, p["id"]) and p["base"] and [x["id"] for x in p["pointed_from"]] == [_id(q, "See Eq")]
    e = unit_data(q, paper, _id(q, "eq:x"))
    assert e["base"] is None and e["labels"] == ["eq:x"] and e["raw"].startswith("\\begin{equation}")
    assert unit_data(q, paper, _id(q, "tab:v"))["caption"] == "Values."
    with pytest.raises(LookupError):
        unit_data(q, paper, "u9999")


def test_context(q, paper):
    c = context_data(q, paper, _id(q, "See Eq"))
    assert c["before"]["id"] == _id(q, "Both works") and c["after"]["id"] == _id(q, "lists them")
    assert {x["unit"] for x in c["cited_elsewhere"]["b2"]} == {_id(q, "Both works"), _id(q, "lists them")}
    with pytest.raises(ValueError):
        context_data(q, paper, _id(q, "eq:x"))


def test_commands(synced_cfg, capsys):
    run = lambda *a: main(["--config", str(synced_cfg.root / "config.toml"), *a])
    assert run("map", "MINI", "--section", "methods") == 0
    out = capsys.readouterr().out
    assert "## Methods  [" in out and "eq:d" in out and "Results" not in out
    assert run("map", "MINI", "--json") == 0 and json.loads(capsys.readouterr().out)["units"]
    assert run("refs", "MINI") == 0 and "## Cited once" in capsys.readouterr().out
    assert run("refs", "MINI", "--key", "kim2020") == 0 and "cited 2x in Introduction, Methods" in capsys.readouterr().out
    assert run("refs", "MINI", "--key", "nokey") == 1 and "not cited" in capsys.readouterr().err
    assert run("map", "MINI", "--section", "(") != 0
