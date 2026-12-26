import json
import shutil
import subprocess
import sys

import pytest

from papergraph import corpus
from papergraph.cli import main
from corpus_fixture import pdf, write_papers

needs_plugin = pytest.mark.skipif(corpus.no_plugin() is not None, reason=str(corpus.no_plugin()))
needs_pdftotext = pytest.mark.skipif(shutil.which("pdftotext") is None, reason="no pdftotext")


@pytest.fixture
def no_index(monkeypatch):
    monkeypatch.setattr(corpus, "index", lambda c: None)


@pytest.fixture
def built(tmp_path, no_index):
    out = tmp_path / "corpus"
    corpus.build(write_papers(tmp_path / "papers"), out, "village")
    return out


def notes(out):
    return {n["path"].rsplit("/", 1)[1][:-3]: n for n in corpus.read_notes(out)}


def test_one_note_per_paragraph_with_part_move_and_build(built):
    n = notes(built)
    assert [k for k in n if k.startswith("alder")] == [f"alder_2030-{i:03d}" for i in range(1, 6)]     # no caption, no thanks
    assert [n[f"alder_2030-{i:03d}"]["part"] for i in range(1, 6)] == ["introduction", "introduction", "methods", "results", "conclusion"]
    assert n["alder_2030-002"]["move"] == "aim"
    assert n["birch_2031-004"]["move"] == "comparison with experiment"
    text = (built / "wiki/paragraphs/alder_2030/alder_2030-004.md").read_text()
    assert "sentences: 3\n" in text and 'pointers: ["woven, first third", "woven, later"]' in text
    assert "1. opens with a noun or name, 11 words, pointer woven, first third." in text
    assert "3. opens with a connector (in contrast), " in text
    assert not [k for k in n if "erratum" in k]


def test_index_notes_profile_and_readme(built):
    for p in ("index", "hot", "papers/alder_2030", "papers/birch_2031", "parts/results"):
        assert (built / f"wiki/{p}.md").is_file()
    readme = (built / "README.md").read_text()
    assert "stays on this machine" in readme and "erratum_birch_2031" in readme
    profile = json.loads((built / "profiles/village.json").read_text())
    assert profile["papers"] == ["alder_2030", "birch_2031"]
    assert profile["parts"]["results"]["paragraphs"] == 3 and profile["parts"]["all"]["paragraphs"] == 9
    assert 0 < profile["parts"]["methods"]["measures"]["passive_share"]["value"] <= 1


def test_a_corpus_stays_out_of_git(tmp_path, no_index):
    papers = write_papers(tmp_path / "papers")
    subprocess.run(["git", "init", "-q", str(tmp_path / "repo")], check=True)
    with pytest.raises(ValueError, match="stays out of git"):
        corpus.build(papers, tmp_path / "repo/deep/corpus", "village")
    assert not (tmp_path / "repo/deep").exists()


def test_a_new_build_replaces_its_own_files_only(built, tmp_path):
    (built / "wiki/own.md").write_text("mine")
    (tmp_path / "papers/birch_2031.txt").unlink()
    corpus.build(tmp_path / "papers", built, "village")
    assert (built / "wiki/own.md").read_text() == "mine"
    assert {n["paper"] for n in corpus.read_notes(built)} == {"alder_2030"}
    assert not (built / "wiki/papers/birch_2031.md").exists()
    other = tmp_path / "other"
    other.mkdir()
    (other / "x").write_text("x")
    with pytest.raises(ValueError, match="not empty"):
        corpus.build(tmp_path / "papers", other, "village")


def test_exclusion_and_split(built, tmp_path):
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"train": ["alder_2030", "not_in_corpus"], "test": ["birch_2031"], "manifest": {"train": {}}}))
    assert corpus.allowed_papers(built, ["birch_2031"]) == {"alder_2030"}
    assert corpus.allowed_papers(built, [], plan, ["train"]) == {"alder_2030"}
    assert corpus.allowed_papers(built, ["alder_2030"], plan, ["train"]) == set()
    with pytest.raises(LookupError, match="alder_203 "):
        corpus.allowed_papers(built, ["alder_203"])                    # a typing mistake opens nothing
    with pytest.raises(LookupError, match="no split val"):
        corpus.allowed_papers(built, [], plan, ["val"])
    with pytest.raises(ValueError, match="belong together"):
        corpus.allowed_papers(built, [], plan)
    plan.write_text(json.dumps({"train": ["alder_2030", "birch_2031"], "test": ["birch_2031"]}))
    assert corpus.allowed_papers(built, [], plan, ["train"]) == {"alder_2030"}     # in two splits: not clean
    assert {f["paper"] for f in corpus.find(built, papers={"alder_2030"}, n=99)} == {"alder_2030"}
    assert corpus.profile_without(built, {"alder_2030"}, "village")["parts"]["all"]["paragraphs"] == 5
    assert corpus.found_lines(corpus.find(built, papers=set())) == ["nothing fits: no paragraph of an allowed paper in this part"]


def test_find_takes_the_move_first_and_says_what_fits(built):
    found = corpus.find(built, part="results", move="comparison with experiment", n=3)
    assert [f["fits"] for f in found] == ["part and move", "part only", "part only"]
    text = "\n".join(corpus.found_lines(found[:1]))
    assert "do not reuse its wording: eight shared words in a row with a sample is refused" in text and "How it is built:" in text


def test_without_the_plugin_only_the_order_by_a_text_is_missing(built, monkeypatch):
    monkeypatch.setattr(corpus, "PLUGIN", None)
    assert "CLAUDE_OBSIDIAN" in corpus.no_plugin() and len(corpus.find(built, part="results")) == 2
    with pytest.raises(LookupError, match="CLAUDE_OBSIDIAN"):
        corpus.find(built, like="ponds")


def test_text_from_a_symbol_font():
    assert corpus._line_text([(0, 0, 10, 10, "di\ufb00usion"), (13, 0, 20, 10, "r\x026")]) == "diffusion r-6"


def column(x, y, lines, size=10):
    return [(x, y + 12 * i, size, t) for i, t in enumerate(lines)]


@needs_pdftotext
def test_two_columns_of_a_pdf(tmp_path):
    left = [(50, 80, 13, "1. Introduction"),
            *column(50, 104, ["The mill at the river turns slowly in the dry", "summer months, and the miller waits for the", "autumn rain, which fills the river and the pond",
                              "above the mill within a few days of the year."]),
            *column(62, 152, ["However, the wheel was damaged in the flood"]),
            *column(50, 164, ["of last spring, and its repair takes more wood", "than the forest of the village can give in one", "year. We ask for how long the old wheel can hy-"]),
            (50, 230, 8, "Figure 1. The wheel of the mill in small letters below"), (50, 240, 8, "a drawing, which is no part of the text.")]
    right = [*column(320, 80, ["phenate its work with the new wheel beside it."]),
             (320, 116, 13, "2. Results"),
             *column(320, 140, ["Figure 1 shows the wheel after the repair. The", "new boards are found to turn faster than the", "old boards, and the mill grinds a full sack in",
                                "less than an hour when the river is high."]),
             (320, 212, 13, "References"),
             *column(320, 236, ["1 A book that nobody wrote, about a mill that", "nobody saw, in a year that is not over yet, by", "an author who is not known to the miller."])]
    got = corpus.paper_paragraphs(pdf(tmp_path / "mill_2032.pdf", [left + right]))
    assert [(g["part"], g["section"]) for g in got] == [("introduction", "Introduction"), ("introduction", "Introduction"), ("results", "Results")]
    assert got[0]["text"].startswith("The mill at") and got[0]["text"].endswith("days of the year.")
    assert got[1]["text"].endswith("the old wheel can hyphenate its work with the new wheel beside it.")
    assert "drawing" not in " ".join(g["text"] for g in got) and "book" not in " ".join(g["text"] for g in got)


@needs_plugin
def test_the_plugin_reads_the_corpus(tmp_path, capsys):
    out = tmp_path / "corpus"
    assert main(["corpus", "build", "--style", "village", "--papers", str(write_papers(tmp_path / "papers")), "--out", str(out)]) == 0
    assert "9 paragraphs" in capsys.readouterr().out
    r = subprocess.run([sys.executable, "-B", str(corpus.PLUGIN / "scripts/claude-obsidian.py"), "lint", "--vault", str(out), "--as-of", "2026-12-26"],
                       capture_output=True, text=True, timeout=60)
    summary = json.loads(r.stdout)["summary"]
    assert summary["issues_found"] == 0 and summary["unsupported_frontmatter_values"] == 0 and summary["pages_scanned"] == 17       # 9 notes, 2 papers, 4 parts, index, hot
    base = ["corpus", "find", "--corpus", str(out), "--json", "-n", "1"]
    assert main([*base, "--like", "dough and the weight of a loaf in the oven"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["paper"] == "birch_2031"
    assert main([*base, "--like", "dough and the weight of a loaf in the oven", "--exclude-paper", "birch_2031"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["paper"] == "alder_2030"
    assert main([*base, "--exclude-paper", "birch"]) == 1
    assert "not in the corpus" in capsys.readouterr().err
