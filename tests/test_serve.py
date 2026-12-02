import json
import threading
import urllib.request

from papergraph.serve import graph_data, make_server
from papergraph.store import current_units


def _node(g, **kw):
    return [n for n in g["nodes"] if all(n[k] == v for k, v in kw.items())]


def test_graph_nodes_and_edges(synced, paper):
    g = graph_data(synced, paper)
    kinds = {n["kind"] for n in g["nodes"]}
    assert {"section", "paragraph", "figure", "abstract"} <= kinds
    assert len(_node(g, kind="section")) == 7 and len(_node(g, kind="paragraph")) == 6
    fig = _node(g, kind="figure")[0]
    results = _node(g, kind="section", label="sec:results")[0]
    pep_para = [n for n in _node(g, kind="paragraph") if n["title"].startswith("The peptide set")][0]
    intro_para = _node(g, kind="paragraph")[0]
    pairs = {(e["source"], e["target"], e["kind"]) for e in g["edges"]}
    assert (pep_para["id"], fig["id"], "ref") in pairs
    assert (intro_para["id"], results["id"], "ref") in pairs
    assert "kim2020" in intro_para["cites"]
    peptides = _node(g, kind="section", label="sec:pep")[0]
    assert pep_para["parent"] == peptides["id"] and results["total_words"] >= peptides["total_words"]


def test_findings_and_todos_attached(synced, paper):
    g = graph_data(synced, paper)
    abstract = _node(g, kind="abstract")[0]
    assert [f["rule"] for f in abstract["findings"]] == ["abstract-empty"]
    unlabelled = {n["title"] for n in _node(g, kind="section") if any(f["rule"] == "section-unlabelled" for f in n["findings"])}
    assert unlabelled == {"Introduction", "Catalyst"}
    todos = [t["text"] for n in g["nodes"] for t in n["todos"]]
    assert "add DOI" in todos and "grant number" in todos


def test_no_raw_latex_in_payload(synced, paper):
    text = json.dumps(graph_data(synced, paper))
    for bad in ("\\begin{", "\\cite{", "\\ref{", "\\label{"):
        assert bad not in text


def test_server_serves_page_and_json(tmp_path, synced, paper):
    db = tmp_path / "copy.sqlite"
    synced.execute("VACUUM INTO ?", (str(db),))
    server = make_server(db, paper, "127.0.0.1", 0)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        page = urllib.request.urlopen(base + "/").read().decode()
        assert "<title>PaperGraph</title>" in page
        data = json.loads(urllib.request.urlopen(base + "/api/graph").read())
        assert data["paper"] == "MINI" and data["nodes"]
        try:
            urllib.request.urlopen(base + "/nope")
            raise AssertionError("expected 404")
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        server.shutdown()
        server.server_close()
    assert server.server_address[0] == "127.0.0.1"
