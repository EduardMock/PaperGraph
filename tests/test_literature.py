"""Literature review notes: the form, `ingest`, `literature`, the vault notes and the way back. All papers are invented."""
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from papergraph.cli import main
from papergraph.config import load_config
from papergraph.invariants import check_invariants
from papergraph.gitmirror import Mirror
from papergraph.literature import Library, lookup, normal_doi, read_review, reviews
from papergraph.query import literature_data, positioning_data
from papergraph.sync import ingest_reviews, sync_paper
from papergraph.vault.render import NOTES_MARKER
from gitutil import git
from roundtrip import db
from test_app import _zotero

FIXTURE = Path(__file__).parent / "fixtures" / "literature"
HEAD = "---\ntype: literature-review\n---\n"
PAPER = "## Paper: Kim 2020\n- key: kim2020\n- title: T\n- scope: water\n### Claim 1\n- statement: S.\n- source: full text\n"


@pytest.fixture
def folder(tmp_path):
    shutil.copytree(FIXTURE, tmp_path / "review")
    return tmp_path / "review"


@pytest.fixture
def ingested(synced_cfg, folder):
    status, lines = ingest_reviews(synced_cfg, "MINI", folder, "cli")
    assert status == "applied", lines
    return synced_cfg


def run(cfg, *args):
    return main(["--config", str(cfg.root / "config.toml"), *map(str, args)])


def notes(cfg):
    return cfg.vault_path("MINI") / "wiki/literature"


def give(cfg, tmp_path, text, name="x.md", **how):
    f = tmp_path / name
    f.write_text(text)
    return ingest_reviews(cfg, "MINI", f, "cli", **how)


def test_the_form(folder):
    papers, findings, problems = read_review((folder / "A_clusters.md").read_text())
    assert not problems and [p["name"] for p in papers] == ["Kim 2020", "Adler 2031"] and len(findings) == 1
    kim, claim = papers[0], papers[0]["claims"][0]
    assert kim["doi"] == "10.1000/kim.2020" and claim["scope"] == "water, 298 K" and claim["line"] == 18
    assert claim["statement"].endswith("frames, and no number of clusters is given.") and claim["quote"].startswith("the number")
    assert papers[0]["claims"][1]["scope"] == "water, 320 K"
    assert not read_review((folder / "A_clusters.md").read_text().replace("\n", "\r\n"))[2]
    assert [normal_doi(x) for x in ("doi:10.1/x", "https://doi.org/10.1000/A.b.", None)] == ["", "10.1000/a.b", ""]


@pytest.mark.parametrize("change, reason", [
    (lambda t: t.removeprefix(HEAD), "not a review note"),
    (lambda t: t.replace("- source: full text\n", ""), "claim 1: without source"),
    (lambda t: t.replace("full text", "read it"), "source is 'read it', expected one of: full text, full text in part, abstract only, secondary"),
    (lambda t: t.replace("- scope: water\n", ""), "claim 1: without scope"),
    (lambda t: t + "- quote: " + "word " * 41, "the quote has 41 words"),
    (lambda t: t + "- colour: red\n", "unknown field 'colour'"),
    (lambda t: t + "- source: secondary\n", "source is given twice"),
    (lambda t: t + "Loose text.\n", "neither a field"),
    (lambda t: t + "## Summary\n", "unknown heading '## Summary'"),
    (lambda t: t + "### Claim 1\n- statement: S.\n- source: full text\n", "the number is used twice"),
    (lambda t: t.replace("kim2020", "nokey"), "unknown key nokey, it is not in the .bib or Zotero"),
    (lambda t: t.replace("- key: kim2020\n", ""), "without doi and key"),
    (lambda t: t.replace("- key: kim2020", "- doi: 11.5/x"), "'11.5/x' is no DOI"),
    (lambda t: t.replace("full text", "record only"), "nobody read anything for this statement"),
    (lambda t: t + t.removeprefix(HEAD), "the paper has two entries in this file"),
    (lambda t: t + "## Finding 1\n- kind: gap\n- statement: S.\n- rests on: smith1999\n", "rests on smith1999, which has no entry"),
    (lambda t: t + "## Finding 1\n- kind: gap\n- statement: S.\n- rests on: kim2020#7\n", "claim 7 of kim2020, which does not exist"),
    (lambda t: t + "## Finding 1\n- kind: hunch\n- statement: S.\n- rests on: all\n", "kind is 'hunch'"),
])
def test_refusals(synced_cfg, tmp_path, change, reason):
    status, lines = give(synced_cfg, tmp_path, change(HEAD + PAPER))
    assert status == "rejected" and reason in lines[0] and "x.md:" in lines[0], lines
    assert reviews(db(synced_cfg)) == ([], []) and not notes(synced_cfg).exists()


def test_a_doi_that_is_not_the_one_of_the_key(cfg, repos, tmp_path):
    bib = repos.source / "references.bib"
    bib.write_text(bib.read_text().replace("title = {Density", "doi = {10.1000/kim.2020},\n  title = {Density"))
    git(repos.source, "commit", "-qam", "doi")
    git(repos.source, "push", "-q", "origin", "main")
    sync_paper(cfg, "MINI")
    wrong = HEAD + PAPER.replace("- title", "- doi: 10.1000/other\n- title")
    status, lines = give(cfg, tmp_path, wrong)
    assert status == "rejected" and "the DOI 10.1000/other is not the one of kim2020 in the .bib, 10.1000/kim.2020" in lines[0]
    # with the DOI alone, the key comes from the .bib
    assert give(cfg, tmp_path, HEAD + PAPER.replace("key: kim2020", "doi: 10.1000/KIM.2020"))[0] == "applied"
    assert reviews(db(cfg))[0][0]["key"] == "kim2020" and (notes(cfg) / "kim2020.md").is_file()


def test_the_doi_of_the_zotero_item(synced_cfg, tmp_path):
    lib = _zotero(tmp_path)
    con = sqlite3.connect(lib.zotero)
    con.execute("UPDATE itemDataValues SET value='10.1000/zot' WHERE valueID=6")
    con.commit()
    con.close()
    path = synced_cfg.root / "config.toml"
    path.write_text(f"zotero_dir = {json.dumps(str(lib.zotero_dir))}\n" + path.read_text())
    status, lines = give(load_config(path), tmp_path, HEAD + PAPER.replace("- title", "- doi: 10.1000/other\n- title"))
    assert status == "rejected" and "is not the one of kim2020 in Zotero, 10.1000/zot" in lines[0]


def test_one_bad_file_stops_all(synced_cfg, folder):
    (folder / "C_bad.md").write_text(HEAD + PAPER.replace("full text", "guess"))
    status, lines = ingest_reviews(synced_cfg, "MINI", folder, "cli")
    assert status == "rejected" and "C_bad.md:8:" in lines[0] and reviews(db(synced_cfg)) == ([], [])


def test_again_changed_and_removed(ingested, folder, capsys):
    head = lambda: git(ingested.vault_path("MINI"), f"--git-dir={ingested.vault_git_path('MINI')}", "rev-parse", "HEAD")
    before = head()
    status, lines = ingest_reviews(ingested, "MINI", folder, "cli")
    assert status == "noop" and head() == before and lines[-1] == "left out, no `type: literature-review`: raw_search_log.md"
    a = folder / "A_clusters.md"
    a.write_text(a.read_text().replace("scaled by 1.2", "scaled by 1.3"))
    assert ingest_reviews(ingested, "MINI", a, "cli")[0] == "applied"
    assert "scaled by 1.3" in (notes(ingested) / "kim2020.md").read_text()
    # B rests on an entry of A, so A cannot go alone
    status, lines = ingest_reviews(ingested, "MINI", a, "cli", remove=True)
    assert status == "rejected" and "rests on kim2020, which has no entry" in lines[0]
    (folder / "B_more.md").unlink()
    assert "still stored" in "\n".join(ingest_reviews(ingested, "MINI", folder, "cli")[1])
    assert run(ingested, "ingest", "MINI", folder, "--remove") == 0
    assert reviews(db(ingested)) == ([], []) and not list(notes(ingested).glob("*.md"))
    assert run(ingested, "ingest", "MINI", folder, "--remove") == 1 and "no stored review note" in capsys.readouterr().err


def test_check_stores_nothing(synced_cfg, folder, capsys):
    events = lambda: db(synced_cfg).execute("SELECT count(*) FROM events").fetchone()[0]
    n = events()
    assert run(synced_cfg, "ingest", "MINI", folder, "--check") == 0
    assert "2 files: 3 entries, 4 claims (2 full text, 0 full text in part, 1 abstract only, 1 secondary), 3 findings" in capsys.readouterr().out
    (folder / "A_clusters.md").write_text(HEAD + PAPER.replace("kim2020", "zz"))
    assert run(synced_cfg, "ingest", "MINI", folder, "--check") == 1 and "unknown key zz" in capsys.readouterr().err
    assert events() == n and reviews(db(synced_cfg)) == ([], [])


def test_vault_notes(ingested):
    assert sorted(p.name for p in notes(ingested).iterdir()) == ["doi-10.1000-adler.2031.md", "findings.md", "fisher1936.md", "kim2020.md"]
    kim = (notes(ingested) / "kim2020.md").read_text()
    assert "**full text, p. 4** The clusters come" in kim
    assert "**SECONDARY SOURCE, not read in this paper, taken from Fisher 1936** The populations" in kim
    assert "A_clusters.md:26 (Kim 2020, claim 2)" in kim and "- Introduction · [[wiki/paragraphs/" in kim
    assert "[[wiki/literature/fisher1936|" in kim.partition("## Cited together with")[2]
    assert "ABSTRACT ONLY" in (notes(ingested) / "doi-10.1000-adler.2031.md").read_text()
    found = (notes(ingested) / "findings.md").read_text()
    assert "CAUTION: rests on a SECONDARY SOURCE" in found and "Rests on all 1 entries of its file, 0 of them" in found
    cites = [p for p in (ingested.vault_path("MINI") / "wiki/paragraphs").iterdir() if "[[wiki/literature/kim2020|" in p.read_text()]
    assert len(cites) == 2 and "findings and list" in (ingested.vault_path("MINI") / "wiki/index.md").read_text()
    assert check_invariants(db(ingested), ingested.vault_path("MINI"), Mirror(ingested.mirror_path("MINI")), ingested.papers["MINI"],
                            ingested.state_dir) == []


def test_the_author_keeps_the_text_below_the_marker(ingested, folder):
    kim, found = notes(ingested) / "kim2020.md", notes(ingested) / "findings.md"
    own = notes(ingested) / "my own.md"
    own.write_text("mine")
    for f in (kim, found):
        f.write_text(f.read_text() + f"My words on {f.stem}.\nlink:: [[wiki/sections/introduction]] why\n")
    assert ingest_reviews(ingested, "MINI", folder, "cli", remove=True)[0] == "applied"
    assert "Not current" in kim.read_text() and "My words on kim2020." in kim.read_text() and "My words on findings." in found.read_text()
    a = folder / "A_clusters.md"
    a.write_text(a.read_text().replace("- key: kim2020\n", ""))        # now under its DOI
    (folder / "B_more.md").unlink()
    a.write_text(a.read_text().replace("kim2020#2", "10.1000/kim.2020#2"))
    assert ingest_reviews(ingested, "MINI", folder, "cli")[0] == "applied"
    moved = notes(ingested) / "doi-10.1000-kim.2020.md"
    text = (moved if moved.exists() else kim).read_text()
    assert text.partition(NOTES_MARKER)[2].strip().startswith("My words on kim2020.") and "Not current" not in text
    sync_paper(ingested, "MINI")
    assert own.read_text() == "mine"


def test_a_paper_that_nobody_read(synced_cfg, tmp_path, capsys):
    text = HEAD + PAPER.partition("### Claim")[0] + "- remark: The title says it.\n" + \
        "## Finding 1\n- kind: novelty\n- statement: S.\n- rests on: kim2020\n- remark: Read Kim first.\n"
    assert give(synced_cfg, tmp_path, text)[0] == "applied"
    kim = (notes(synced_cfg) / "kim2020.md").read_text()
    assert "**NOT READ.**" in kim and "No statements of the paper.\n\n- The title says it." in kim
    assert literature_data(db(synced_cfg), synced_cfg.papers["MINI"], Library())["unread"] == ["fisher1936", "kim2020"]
    assert run(synced_cfg, "literature", "MINI", "--findings") == 0
    out = capsys.readouterr().out
    assert "NOT READ: the review note" in out and "rests on kim2020 (NOT READ)" in out and "remark: Read Kim first." in out


def test_no_review_notes_no_change(synced_cfg):
    assert not notes(synced_cfg).exists() and "## Literature" not in (synced_cfg.vault_path("MINI") / "wiki/index.md").read_text()


def test_literature_query(ingested, capsys):
    paper, conn = ingested.papers["MINI"], db(ingested)
    d = literature_data(conn, paper, Library())
    assert [p["key"] or p["doi"] for p in d["papers"]] == ["fisher1936", "kim2020", "10.1000/adler.2031"] and d["unread"] == []
    kim = literature_data(conn, paper, Library(), "10.1000/kim.2020")["papers"]
    assert len(kim) == 1 and kim[0]["sections"] == ["Introduction", "Methods"] and [c["secondary"] for c in kim[0]["claims"]] == [False, True]
    assert [p["key"] for p in literature_data(conn, paper, Library(), section="introduction")["papers"]] == ["kim2020"]
    with pytest.raises(LookupError):
        literature_data(conn, paper, Library(), "zz")
    assert run(ingested, "literature", "MINI", "--key", "kim2020", "--find", "scaled populations") == 0
    out = capsys.readouterr().out
    assert "SECONDARY SOURCE" in out.partition("## Found for")[2] and "not passages" in out
    assert run(ingested, "literature", "MINI", "--find", "x") == 1 and run(ingested, "literature", "MINI", "--key", "zz") == 1
    assert run(ingested, "literature", "MINI", "--json") == 0


def test_keys_that_nobody_has_read(synced_cfg, tmp_path):
    give(synced_cfg, tmp_path, HEAD + PAPER)
    assert literature_data(db(synced_cfg), synced_cfg.papers["MINI"], Library())["unread"] == ["fisher1936"]


def _index(tmp_path):
    (tmp_path / "chroma").mkdir()
    con = sqlite3.connect(tmp_path / "chroma/chroma.sqlite3")
    con.execute("CREATE TABLE embedding_metadata(id INT, key TEXT, string_value TEXT, int_value INT)")
    con.executemany("INSERT INTO embedding_metadata VALUES(1,?,?,?)", [
        ("citation_key", "kim2020", None), ("chroma:document", "The density of the frames gives clusters.", None), ("page_num", None, 3), ("chunk_index", None, 0)])
    con.commit()
    con.close()
    return Library(None, tmp_path / "chroma")


def test_a_review_claim_only_stands_in_for_a_passage(ingested, tmp_path):
    conn, lib = db(ingested), _index(tmp_path)
    assert [f["found"] for f in lookup(conn, lib, "kim2020", "density of frames")] == ["index"]
    claims = lookup(conn, lib, "kim2020", "populations scaled")            # indexed, but nothing on these words
    assert [(f["found"], f["source"]) for f in claims] == [("review note", "secondary"), ("review note", "full text")]
    assert all("text" not in f and f["level"] and f["origin"]["line"] for f in claims) and claims[0]["secondary"]
    assert lookup(conn, lib, "nobody", "anything") == []


def test_positioning(ingested, capsys):
    d = positioning_data(db(ingested), ingested.papers["MINI"])
    assert {p["key"] or p["doi"]: p["cited"] for p in d["closest"]} == {"kim2020": True, "10.1000/adler.2031": False}
    by_kind = {f["kind"]: f for f in d["findings"]}
    assert by_kind["novelty"]["secondary"] and not by_kind["reason"]["secondary"] and by_kind["pattern"]["whole_file"]
    assert run(ingested, "literature", "MINI", "--findings") == 0
    out = capsys.readouterr().out
    assert "CAUTION: rests on a SECONDARY SOURCE for kim2020" in out and "NOT CITED" in out and "A_clusters.md:" in out


def test_mcp(synced_cfg, folder, capsys):
    pytest.importorskip("mcp")
    from test_mcp import caller
    call = caller(synced_cfg)
    assert "3 entries" in call("ingest", path=str(folder), action="add")
    for tool, args, cli in (("literature", {}, []), ("literature", {"key": "kim2020", "find": "density"}, ["--key", "kim2020", "--find", "density"]),
                            ("positioning", {}, ["--findings"])):
        run(synced_cfg, "literature", "MINI", *cli)
        assert call(tool, **args).strip() == capsys.readouterr().out.strip()
    (folder / "B_more.md").write_text(HEAD + PAPER.replace("kim2020", "zz"))
    with pytest.raises(Exception, match="unknown key zz"):
        call("ingest", path=str(folder), action="add")


def test_the_example_of_the_docs_is_in_the_form():
    text = (Path(__file__).parents[1] / "docs/LITERATURE.md").read_text()
    papers, findings, problems = read_review(text.split("````markdown\n")[1].split("````")[0])
    assert not problems and len(papers[0]["claims"]) == 2 and len(findings) == 1


def test_papers_read_only_in_part(synced_cfg, tmp_path):
    weak = lambda: literature_data(db(synced_cfg), synced_cfg.papers["MINI"], Library())["weak"]
    give(synced_cfg, tmp_path, HEAD + PAPER.replace("full text", "abstract only"))
    assert weak() == ["kim2020"]
    give(synced_cfg, tmp_path, HEAD + PAPER)
    assert weak() == []
