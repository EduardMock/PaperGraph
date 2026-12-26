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


def test_table_rows_parsed():
    from papergraph.preview import table_rows
    tex = ("\\begin{table}\\caption{T}\n\\begin{tabular}{l r}\n\\toprule\nToken & Count \\\\\n\\midrule\n"
           "\\texttt{a\\_b} & 3 \\\\[2pt]\n\\multicolumn{2}{l}{R\\&D total} \\\\\n\\bottomrule\n\\end{tabular}\\end{table}")
    assert table_rows(tex) == [["Token", "Count"], ["a_b", "3"], ["R&D total"]]
    assert table_rows("no table here") == []


def test_resolve_graphic():
    from papergraph.preview import resolve_graphic
    tree = ["main.tex", "figures/pep.pdf", "figures/pep.png", "old/pep.pdf", "figures/map.pdf"]
    assert resolve_graphic("pep", tree) == "figures/pep.png"
    assert resolve_graphic("figures/map", tree) == "figures/map.pdf"
    assert resolve_graphic("figures/pep.pdf", tree) == "figures/pep.pdf"
    assert resolve_graphic("missing", tree) is None


def test_unit_and_image_endpoints(cfg):
    from papergraph.db import connect
    from papergraph.gitmirror import Mirror
    from papergraph.serve import image_data, panel_data
    from papergraph.sync import sync_paper
    sync_paper(cfg, "MINI")
    conn = connect(cfg.db_path("MINI"))
    mirror, paper = Mirror(cfg.mirror_path("MINI")), cfg.papers["MINI"]
    fig = [u for u in current_units(conn, "figure") if u["file"] == "main.tex"][0]
    para = [u for u in current_units(conn, "paragraph") if u["file"] == "main.tex"][0]
    u = panel_data(conn, paper, fig["id"], mirror)
    assert u["caption"] == "Peptide map. Colours mark clusters." and u["images"] == 1 and u["src"] == "a/plot.py"
    assert "We show two results" in panel_data(conn, paper, para["id"], mirror)["text"]
    assert panel_data(conn, paper, "nope", mirror) is None
    assert image_data(conn, fig["id"], 0, mirror, None) is None          # figures/pep.pdf is not in the repo
    assert image_data(conn, fig["id"], 5, mirror, None) is None
    conn.close()


def test_note_saved_through_page_reaches_vault(cfg):
    import urllib.error
    from papergraph.db import connect
    from papergraph.serve import web_actions
    from papergraph.sync import sync_paper
    sync_paper(cfg, "MINI")
    paper = cfg.papers["MINI"]
    server = make_server(cfg.db_path("MINI"), paper, "127.0.0.1", 0, None, None, cfg.vault_path("MINI").name,
                         web_actions(cfg, "MINI"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def post(payload, headers=None, route="note"):
        req = urllib.request.Request(base + "/api/" + route, data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json", **(headers or {})})
        return json.loads(urllib.request.urlopen(req).read())

    try:
        g = json.loads(urllib.request.urlopen(base + "/api/graph").read())
        assert g["editable"] and g["vault"] == "PaperGraph-MINI"
        sec = [n for n in g["nodes"] if n["label"] == "sec:methods"][0]
        para = [n for n in g["nodes"] if n["kind"] == "paragraph"][0]
        assert post({"id": sec["id"], "body": "cut LDA?", "base_hash": sec["note_hash"]}) == {"status": "applied", "reason": None}
        note_file = cfg.vault_path("MINI") / "wiki/sections/sec-methods.md"
        assert note_file.read_text().rstrip().endswith("cut LDA?")
        # a stale base keeps both texts
        assert post({"id": sec["id"], "body": "second", "base_hash": "0" * 64})["reason"] == "stale-base"
        assert "cut LDA?" in note_file.read_text() and "second" in note_file.read_text()
        # an edit made in Obsidian before the save is ingested, not overwritten
        note_file.write_text(note_file.read_text() + "typed in obsidian\n")
        g = json.loads(urllib.request.urlopen(base + "/api/graph").read())
        sec = [n for n in g["nodes"] if n["label"] == "sec:methods"][0]
        post({"id": sec["id"], "body": "third", "base_hash": sec["note_hash"]})
        assert "typed in obsidian" in note_file.read_text() and "third" in note_file.read_text()
        sync_paper(cfg, "MINI")                                 # a later sync must not undo the page edit
        assert "typed in obsidian" in note_file.read_text() and "third" in note_file.read_text()
        for bad, code in (({"id": "nope", "body": "x"}, 400), ({"id": 1}, 400)):
            try:
                post(bad); raise AssertionError("expected an error")
            except urllib.error.HTTPError as e:
                assert e.code == code
        try:
            post({"id": sec["id"], "body": "evil"}, {"Origin": "https://evil.example"}); raise AssertionError("expected 403")
        except urllib.error.HTTPError as e:
            assert e.code == 403
        # flags and links
        assert post({"id": para["id"], "flag": "weak"}, route="flag")["status"] == "applied"
        assert post({"id": para["id"], "flag": "sparkly"}, route="flag")["status"] == "rejected"
        assert post({"src": para["id"], "dst": sec["id"], "label": "needs this  definition"}, route="link")["status"] == "applied"
        assert post({"src": para["id"], "dst": para["id"]}, route="link")["status"] == "rejected"
        g = json.loads(urllib.request.urlopen(base + "/api/graph").read())
        assert [n["flag"] for n in g["nodes"] if n["id"] == para["id"]] == ["weak"]
        assert [(k["src"], k["dst"], k["label"]) for k in g["links"]] == [(para["id"], sec["id"], "needs this definition")]
        marks = (cfg.vault_path("MINI") / "wiki/reports/marks.md").read_text()
        assert "weak" in marks and "needs this definition" in marks
        assert post({"id": g["links"][0]["id"]}, route="unlink")["status"] == "applied"
        assert post({"id": para["id"], "flag": None}, route="flag")["status"] == "applied"
        g = json.loads(urllib.request.urlopen(base + "/api/graph").read())
        assert g["links"] == [] and all(n["flag"] is None for n in g["nodes"])
        # every graph node has a note: a paragraph note carries the flag as a tag and the link
        pnote = cfg.vault_path("MINI") / para["path"]
        assert para["path"] == f"wiki/paragraphs/{para['id']}.md" and "type: paper-paragraph" in pnote.read_text()
        post({"id": para["id"], "flag": "weak"}, route="flag"); post({"src": para["id"], "dst": sec["id"], "label": "why"}, route="link")
        assert "flag/weak" in pnote.read_text() and "[[wiki/sections/sec-methods|Methods]] · why" in pnote.read_text()
        assert post({"id": para["id"], "body": "my thought", "base_hash": None}) == {"status": "applied", "reason": None}
        assert pnote.read_text().rstrip().endswith("my thought")
        conn = connect(cfg.db_path("MINI"))
        assert conn.execute("SELECT count(*) FROM events WHERE surface='web'").fetchone()[0] == 12
        conn.close()
        # references: bib entries joined with where they are cited
        refs = json.loads(urllib.request.urlopen(base + "/api/refs").read())["refs"]
        assert set(refs) == {"kim2020", "fisher1936"} and not refs["kim2020"]["in_bib"]   # no mirror, so no .bib
    finally:
        server.shutdown(); server.server_close()


def test_read_only_server_refuses_notes(tmp_path, synced, paper):
    import urllib.error
    db = tmp_path / "copy.sqlite"
    synced.execute("VACUUM INTO ?", (str(db),))
    server = make_server(db, paper, "127.0.0.1", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        assert json.loads(urllib.request.urlopen(base + "/api/graph").read())["editable"] is False
        req = urllib.request.Request(base + "/api/note", data=b"{}", headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req); raise AssertionError("expected 404")
        except urllib.error.HTTPError as e:
            assert e.code == 404
    finally:
        server.shutdown(); server.server_close()


def test_references_data(cfg):
    from papergraph.db import connect
    from papergraph.gitmirror import Mirror
    from papergraph.serve import references_data
    from papergraph.sync import sync_paper
    sync_paper(cfg, "MINI")
    conn = connect(cfg.db_path("MINI"))
    refs = references_data(conn, cfg.papers["MINI"], Mirror(cfg.mirror_path("MINI")), None)["refs"]
    conn.close()
    assert set(refs) == {"kim2020", "fisher1936", "unused2001"}
    assert len(refs["kim2020"]["contexts"]) == 2 and refs["unused2001"]["contexts"] == []
    assert {c["section"] for c in refs["kim2020"]["contexts"]} == {"Introduction", "Methods"}
    assert refs["fisher1936"]["in_bib"] and not refs["fisher1936"]["zotero"]


def test_parse_bib_and_authors():
    from papergraph.literature import parse_bib, short_authors
    bib = parse_bib('% c\n@article{a1,\n title = {{GROMACS}: {High} speed},\n author = {Abraham, Mark and P{\\\'a}ll, S. and Lindahl, Erik},\n year = 2015,\n doi = {10.1/x_y}\n}\n@string{x = "y"}\n@book{b2, title = "Two", author = "Ann Lee"}')
    assert set(bib) == {"a1", "b2"} and bib["a1"]["title"] == "GROMACS: High speed" and bib["a1"]["year"] == "2015"
    assert bib["a1"]["doi"] == "10.1/x_y" and short_authors(bib["a1"]["author"]) == "Abraham et al."
    assert short_authors(bib["b2"]["author"]) == "Lee" and short_authors("") == ""


def test_stored_plain_text_is_not_converted_twice(conn):
    """A % in stored plain text is a percent sign, not the start of a LaTeX comment."""
    from papergraph.config import PaperConfig
    from pathlib import Path
    from papergraph.serve import panel_data
    from helpers import snap
    snap(conn, "\\section{A}\\label{a}\nIt puts 94\\% of them right. The rest is noise.\n", "a1")
    paper = PaperConfig("X", "x", "main", "main.tex", None, Path("/nonexistent"), None, "observe", {}, {})
    para = current_units(conn, "paragraph")[0]
    assert panel_data(conn, paper, para["id"])["text"] == "It puts 94% of them right. The rest is noise."


def test_references_from_named_bib_files_and_bibitems(cfg, repos, mini_dir):
    from papergraph.db import connect
    from papergraph.gitmirror import Mirror
    from papergraph.serve import references_data
    from papergraph.sync import sync_paper
    from gitutil import commit_file, git
    bib = (mini_dir / "references.bib").read_text()
    commit_file(repos, "lit/one.bib", bib)
    commit_file(repos, "two.bib", "@misc{extra2020, title = {Extra}}\n")
    git(repos.source, "rm", "-q", "references.bib"); git(repos.source, "commit", "-qm", "move bib")
    text = (mini_dir / "main.tex").read_text().replace(
        "\\end{document}", "See \\cite{extra2020,inline99}.\n\\bibliography{lit/one, two}\n"
        "\\begin{thebibliography}{9}\n\\bibitem[Ng(1999)]{inline99} A. Ng, \\emph{Inline}, 1999.\n"
        "\\end{thebibliography}\n\\end{document}")
    commit_file(repos, "main.tex", text)
    sync_paper(cfg, "MINI")
    conn = connect(cfg.db_path("MINI"))
    assert conn.execute("SELECT count(*) FROM refs WHERE kind='cite' AND resolved=0").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM findings WHERE rule='cite-unknown-key' AND status='open'").fetchone()[0] == 0
    refs = references_data(conn, cfg.papers["MINI"], Mirror(cfg.mirror_path("MINI")), None)["refs"]
    conn.close()
    assert refs["fisher1936"]["in_bib"] and refs["extra2020"]["title"] == "Extra"
    assert refs["inline99"]["in_bib"] and "Inline" in refs["inline99"]["title"]


def test_eps_and_more_graphics(tmp_path):
    import shutil
    from papergraph.preview import image, resolve_graphic
    tree = ["fig/a.eps", "fig/b.gif", "fig/c.webp", "fig/d.ps"]
    assert [resolve_graphic(n, tree) for n in ("a", "b", "c", "fig/d")] == tree
    eps = (b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 20 10\nnewpath 0 0 moveto 20 10 lineto stroke\n")   # no showpage, as in many EPS files
    data, ctype = image(eps, "fig/a.eps", tmp_path)
    if shutil.which("gs"):
        assert ctype == "image/png" and data.startswith(b"\x89PNG") and list(tmp_path.glob("*.png"))
    else:
        assert ctype == "application/postscript"
