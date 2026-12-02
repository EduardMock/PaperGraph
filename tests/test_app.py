"""The vault view, static files and the Zotero reader behind the web app."""
import json
import sqlite3
import threading
import urllib.error
import urllib.request

import pytest

from papergraph.literature import Library
from papergraph.serve import make_server, web_actions
from papergraph.sync import sync_paper
from papergraph.vaultview import list_vault, read_note, safe_path, save_own_note


def test_safe_path(tmp_path):
    (tmp_path / "notes").mkdir()
    assert safe_path(tmp_path, "notes/a.md") == tmp_path.resolve() / "notes" / "a.md"
    for bad in ("../x.md", "/etc/passwd.md", "notes/../../x.md", ".obsidian/a.md", "notes/.hidden.md", "notes/a.txt", ""):
        assert safe_path(tmp_path, bad) is None, bad
    (tmp_path / "evil").symlink_to(tmp_path.parent)
    assert safe_path(tmp_path, "evil/x.md") is None


def test_own_notes_roundtrip(tmp_path):
    assert save_own_note(tmp_path, "notes/Idea one.md", "# Idea one\n\nsee [[sections/intro]]", None) == ("applied", None)
    note = read_note(tmp_path, "notes/Idea one.md")
    assert note["content"].endswith("[[sections/intro]]\n")
    assert save_own_note(tmp_path, "notes/Idea one.md", "x", None)[0] == "rejected"            # exists already
    assert save_own_note(tmp_path, "notes/Idea one.md", "changed", "0" * 64)[0] == "rejected"   # stale base
    assert save_own_note(tmp_path, "notes/Idea one.md", "changed", note["sha"]) == ("applied", None)
    assert save_own_note(tmp_path, "notes/Idea one.md", "changed", read_note(tmp_path, "notes/Idea one.md")["sha"]) == ("noop", None)
    with pytest.raises(ValueError):
        save_own_note(tmp_path, "sections/intro.md", "x", None)       # generated notes are not written here
    with pytest.raises(ValueError):
        save_own_note(tmp_path, "notes/../../x.md", "x", None)
    assert not list(tmp_path.rglob(".pg-tmp-*"))


def test_list_vault_links(tmp_path):
    (tmp_path / "sections").mkdir()
    (tmp_path / "sections/intro.md").write_text("---\ntype: paper-section\n---\n# Introduction\n[[paragraphs/u0001|u0001]]\n")
    (tmp_path / "paragraphs").mkdir()
    (tmp_path / "paragraphs/u0001.md").write_text("# ¶ First words\nSection: [[sections/intro|Introduction]] and [[missing/note]]\n")
    (tmp_path / ".obsidian").mkdir()
    (tmp_path / ".obsidian/x.md").write_text("hidden")
    files = {f["path"]: f for f in list_vault(tmp_path, {"sections/intro.md": "u0002"})["files"]}
    assert set(files) == {"sections/intro.md", "paragraphs/u0001.md"}
    assert files["sections/intro.md"]["title"] == "Introduction" and files["sections/intro.md"]["owner"] == "u0002"
    assert files["paragraphs/u0001.md"]["links"] == ["sections/intro.md"] and files["sections/intro.md"]["links"] == ["paragraphs/u0001.md"]


def _zotero(tmp_path):
    """A Zotero database with the few tables the reader uses, one article with a linked PDF."""
    z = tmp_path / "Zotero"
    z.mkdir()
    base = tmp_path / "pdfs"
    base.mkdir()
    (base / "kim.pdf").write_bytes(b"%PDF-1.4 fake")
    db = sqlite3.connect(z / "zotero.sqlite")
    db.executescript("""
    CREATE TABLE items(itemID INTEGER PRIMARY KEY, itemTypeID INT, dateAdded TEXT, libraryID INT, key TEXT);
    CREATE TABLE itemTypes(itemTypeID INTEGER PRIMARY KEY, typeName TEXT);
    CREATE TABLE fields(fieldID INTEGER PRIMARY KEY, fieldName TEXT);
    CREATE TABLE itemDataValues(valueID INTEGER PRIMARY KEY, value TEXT);
    CREATE TABLE itemData(itemID INT, fieldID INT, valueID INT);
    CREATE TABLE creators(creatorID INTEGER PRIMARY KEY, firstName TEXT, lastName TEXT);
    CREATE TABLE itemCreators(itemID INT, creatorID INT, orderIndex INT);
    CREATE TABLE collections(collectionID INTEGER PRIMARY KEY, collectionName TEXT, parentCollectionID INT, libraryID INT);
    CREATE TABLE collectionItems(collectionID INT, itemID INT);
    CREATE TABLE tags(tagID INTEGER PRIMARY KEY, name TEXT);
    CREATE TABLE itemTags(itemID INT, tagID INT);
    CREATE TABLE itemAttachments(itemID INT, parentItemID INT, linkMode INT, contentType TEXT, path TEXT);
    CREATE TABLE itemNotes(itemID INT, parentItemID INT, note TEXT);
    CREATE TABLE itemAnnotations(itemID INT, parentItemID INT, text TEXT, comment TEXT, color TEXT, pageLabel TEXT, sortIndex TEXT);
    CREATE TABLE deletedItems(itemID INT);
    CREATE TABLE groups(groupID INT, libraryID INT, name TEXT);
    INSERT INTO itemTypes VALUES(1,'journalArticle'),(2,'attachment'),(3,'note'),(4,'annotation');
    INSERT INTO fields VALUES(1,'title'),(2,'date'),(3,'publicationTitle'),(4,'citationKey'),(5,'abstractNote'),(6,'DOI');
    INSERT INTO items VALUES(1,1,'2026-01-02 10:00:00',1,'AAAA1111'),(2,2,'2026-01-02',1,'PDFKEY01'),(3,3,'2026-01-03',1,'NOTE0001'),
                            (4,4,'2026-01-03',1,'ANNO0001'),(5,1,'2026-01-04',1,'GONE0001'),(6,2,'2026-01-04',1,'PDFKEY02');
    INSERT INTO itemDataValues VALUES(1,'Clustering conformers'),(2,'2020-05-01'),(3,'J. Chem.'),(4,'kim2020'),(5,'We cluster things.'),(6,'10.1/x'),(7,'Deleted paper');
    INSERT INTO itemData VALUES(1,1,1),(1,2,2),(1,3,3),(1,4,4),(1,5,5),(1,6,6),(5,1,7);
    INSERT INTO creators VALUES(1,'Hye','Kim'),(2,'Ann','Lee');
    INSERT INTO itemCreators VALUES(1,1,0),(1,2,1);
    INSERT INTO collections VALUES(1,'Clustering',NULL,1);
    INSERT INTO collectionItems VALUES(1,1);
    INSERT INTO tags VALUES(1,'method');
    INSERT INTO itemTags VALUES(1,1);
    INSERT INTO itemAttachments VALUES(2,1,2,'application/pdf','attachments:kim.pdf'),(6,1,2,'application/pdf','attachments:../../secret.pdf');
    INSERT INTO itemNotes VALUES(3,1,'<p>Read <b>section 2</b></p>');
    INSERT INTO itemAnnotations VALUES(4,2,'a highlighted line','why it matters','#ffd400','3','00002|000100|00100');
    INSERT INTO deletedItems VALUES(5);
    """)
    db.commit()
    db.close()
    (tmp_path / "secret.pdf").write_bytes(b"no")
    return Library(z, None, base)


def test_zotero_catalog_item_and_file(tmp_path):
    lib = _zotero(tmp_path)
    cat = lib.catalog()
    assert cat["available"] and [i["key"] for i in cat["items"]] == ["AAAA1111"]           # the deleted item is gone
    it = cat["items"][0]
    assert (it["title"], it["year"], it["venue"], it["authors"], it["citekey"], it["has_pdf"]) == \
        ("Clustering conformers", "2020", "J. Chem.", "Kim and Lee", "kim2020", True)
    assert it["collections"] == [1] and it["tags"] == ["method"] and cat["collections"][0]["name"] == "Clustering"
    d = lib.item("AAAA1111")
    assert d["abstract"] == "We cluster things." and d["creators"] == ["Hye Kim", "Ann Lee"] and d["notes"] == ["Read section 2"]
    assert d["annotations"] == [{"text": "a highlighted line", "comment": "why it matters", "color": "#ffd400", "page": "3"}]
    assert {a["key"]: a["available"] for a in d["attachments"]} == {"PDFKEY01": True, "PDFKEY02": False}
    assert d["fields"]["DOI"] == "10.1/x" and d["uri"] == "zotero://select/library/items/AAAA1111"
    f, ctype = lib.attachment_file("PDFKEY01")
    assert f.read_bytes().startswith(b"%PDF") and ctype == "application/pdf"
    assert lib.attachment_file("PDFKEY02") is None        # a path that leaves the attachment folder is never served
    assert lib.attachment_file("nope") is None and lib.item("nope") is None
    assert lib.items({"kim2020"})["kim2020"]["zotero_key"] == "AAAA1111"


def test_app_routes(cfg, tmp_path):
    sync_paper(cfg, "MINI")
    lib = _zotero(tmp_path)
    server = make_server(cfg.db_path("MINI"), cfg.papers["MINI"], "127.0.0.1", 0, None, None, cfg.vault_path("MINI").name,
                         web_actions(cfg, "MINI"), lib, cfg.vault_path("MINI"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    get = lambda path: urllib.request.urlopen(base + path)

    def status(path):
        try:
            return get(path).status
        except urllib.error.HTTPError as e:
            return e.code

    def post(route, payload):
        req = urllib.request.Request(f"{base}/api/{route}", data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req).read())

    try:
        page = get("/").read().decode()
        assert "<title>PaperGraph</title>" in page and 'id="root"' in page
        asset = page.split('src="./assets/')[1].split('"')[0]
        r = get("/assets/" + asset)
        assert r.headers["Content-Type"].startswith("text/javascript") and "immutable" in r.headers["Cache-Control"]
        assert get("/favicon.svg").headers["Content-Type"] == "image/svg+xml"
        assert [status(p) for p in ("/assets/../serve.py", "/../config.toml", "/assets/nope.js", "/serve.py")] == [404] * 4

        files = {f["path"]: f for f in json.loads(get("/api/vault").read())["files"]}
        assert "0_MINI.md" in files and files["sections/sec-methods.md"]["owner"]
        paragraphs = [p for p in files if p.startswith("paragraphs/")]
        assert len(paragraphs) == 8                                             # six paragraphs, the abstract, one in the SI
        assert any(any(x.startswith("sections/") for x in files[p]["links"]) for p in paragraphs)   # a paragraph links its section
        note = json.loads(get("/api/vault/note?path=sections/sec-methods.md").read())
        assert note["content"].startswith("---\ntype: paper-section")
        assert status("/api/vault/note?path=../config.toml") == 404 and status("/api/vault/note?path=nope.md") == 404

        assert post("vault/save", {"path": "notes/Plan.md", "content": "# Plan\n[[sections/sec-methods]]", "base_sha": None})["status"] == "applied"
        assert (cfg.vault_path("MINI") / "notes/Plan.md").read_text().startswith("# Plan")
        files = {f["path"]: f for f in json.loads(get("/api/vault").read())["files"]}
        assert files["notes/Plan.md"]["own"] and files["notes/Plan.md"]["links"] == ["sections/sec-methods.md"]
        sync_paper(cfg, "MINI")                                                 # a sync leaves the user's own note alone
        assert (cfg.vault_path("MINI") / "notes/Plan.md").exists()

        cat = json.loads(get("/api/zotero").read())
        assert cat["items"][0]["citekey"] == "kim2020"
        assert json.loads(get("/api/zotero/item?key=AAAA1111").read())["abstract"] == "We cluster things."
        pdf = get("/api/zotero/file?key=PDFKEY01")
        assert pdf.read().startswith(b"%PDF") and pdf.headers["Content-Type"] == "application/pdf"
        assert status("/api/zotero/file?key=PDFKEY02") == 404 and status("/api/zotero/item?key=zzz") == 404
        refs = json.loads(get("/api/refs").read())["refs"]
        assert refs["kim2020"]["zotero_key"] == "AAAA1111" and refs["kim2020"]["has_pdf"]
    finally:
        server.shutdown()
        server.server_close()
