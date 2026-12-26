import json
import shutil
from pathlib import Path

import pytest

from papergraph import corpus
from papergraph.cli import main
from papergraph.commands import AcceptBullets, SetBullets
from papergraph.phrases import analyse, deviations, make_profile, measures, paper_text, part_of, phrases_data, target_lines
from papergraph.query import relations, statements
from papergraph.store import exact_digest
from papergraph.sync import sync_paper
from corpus_fixture import write_papers
from gitutil import git
from roundtrip import db, uid, with_paper
from test_state import run

FIXTURE = Path(__file__).parent / "fixtures/phrases"
SOURCE = "Ponds change their colour"


# ---------------------------------------------------------------- the measures

def one(sentence):
    return analyse(sentence)[0]


@pytest.mark.parametrize("sentence, opener", [
    ("The pond is green.", "the"), ("However, the pond is green.", "connector"), ("In spring, the pond is green.", "fronted phrase"),
    ("This shows the pond.", "demonstrative"), ("We see the pond.", "we"), ("While it rains, the pond is green.", "subordinate clause"),
    ("Ponds are green.", "other noun")])
def test_opener(sentence, opener):
    assert one(sentence)["opener"] == opener


def test_what_a_sentence_is_made_of():
    s = one("The water was found to be clear in the shade, indicating that the trees matter, which is shown in Fig. 3.")
    assert s["passive"] and s["which"] and s["participles"] == ["indicating"] and s["words"] == 21 and len(s["pointers"]) == 1
    assert not one("We see the pond.")["passive"]
    assert one("The pond, however, is green.")["inside"] == ["however"]
    assert [x["words"] for x in analyse("The pond is green, see Fig. 2. It is deep.")] == [7, 3]


def test_pointer_woven_or_bare():
    m = measures([analyse("As is shown in Fig. 3, the pond is green. The pond is deep (Fig. 4).")])
    assert (m["pointer_woven_share"], m["pointer_bare_share"]) == (0.5, 0.5)


def test_latex_reads_as_print():
    assert paper_text(r"The rate $R_1$ is 3~s (Fig.~\ref{fig:a}b, Eq.~\eqref{eq:b}).") == "The rate Q is 3 s (Fig. 1b, Eq. 1)."


@pytest.mark.parametrize("titles, part", [
    (["Theoretical background"], "theory"), (["Background"], "introduction"), (["Results and discussion", "Simulated rates"], "results"),
    (["From box to rate", "method"], "methods"), (["Conclusions"], "conclusion"), (["Ponds"], "unknown")])
def test_part_from_titles(titles, part):
    assert part_of(titles) == part


def test_deviations_in_plain_words():
    style = make_profile([analyse("The water was taken with a glass jar from the shaded side of the old pond. " * 5)] * 8)
    d = deviations([analyse("We see the old pond. " * 6)], style)
    assert len(d) == 3 and all(x["clear"] for x in d)
    assert "all 6 sentences open with 'We', the style has almost none" in [x["text"] for x in d]
    assert not deviations([analyse("The water was taken with a glass jar from the shaded side of the old pond. " * 5)], style)
    assert len(target_lines(style)) == 5


# ---------------------------------------------------------------- a paper

@pytest.fixture
def ponds(cfg, repos, tmp_path, monkeypatch):
    """The invented paper, synced with an invented style."""
    monkeypatch.setattr(corpus, "index", lambda c: None)
    monkeypatch.setattr(corpus, "_ranking", lambda c, like: {})
    corpus.build(write_papers(tmp_path / "papers"), tmp_path / "corpus", "village")
    git(repos.source, "rm", "-q", "SI.tex")
    for name in ("main.tex", "si.tex"):
        shutil.copy(FIXTURE / name, repos.source / name)
    git(repos.source, "add", ".")
    git(repos.source, "commit", "-qm", "ponds")
    git(repos.source, "push", "-q", "origin", "main")
    path = tmp_path / "config.toml"
    path.write_text(path.read_text().replace('"SI.tex"', '"si.tex"') + 'style_corpus = "' + str(tmp_path / "corpus") + '"\n')
    cfg = with_paper(cfg, si="si.tex", style_corpus=tmp_path / "corpus", abstract_macro=None)
    sync_paper(cfg, "MINI")
    return cfg


def ask(ponds, capsys, *args, code=0):
    assert main(["--config", str(ponds.root / "config.toml"), *args]) == code
    out = capsys.readouterr()
    return out.err if code else out.out


def test_the_paper_paragraph_by_paragraph(ponds, capsys):
    data = json.loads(ask(ponds, capsys, "phrases", "MINI", "--json"))
    assert data["style"] == "village"
    # prose of the main text only: no bullets, no thanks, no SI that the main file includes
    assert {(u["part"], u["sentences"]) for u in data["units"]} == {("introduction", 5), ("results", 6), ("results", 2)}
    scores = [sum(d["score"] for d in u["deviations"]) for u in data["units"]]
    assert scores == sorted(scores, reverse=True) and all(len(u["deviations"]) <= 3 for u in data["units"])
    text = ask(ponds, capsys, "phrases", "MINI")
    assert "## Parts, all paragraphs together" in text and "! " in text and "the style has" in text


def test_one_paragraph(ponds, capsys):
    u = uid(ponds, SOURCE)
    text = ask(ponds, capsys, "phrases", "MINI", u)
    assert "style village, target of: introduction" in text and "openers: other noun, the, the, the, the" in text
    assert "has no prose" in ask(ponds, capsys, "phrases", "MINI", uid(ponds, "twelve ponds"), code=1)


def test_another_style_or_none(ponds, tmp_path, capsys):
    data = phrases_data(db(ponds), ponds.papers["MINI"])
    assert data["style"] is None and all(u["deviations"] == [] for u in data["units"])
    assert "nowhere" in ask(ponds, capsys, "phrases", "MINI", "--corpus", str(tmp_path / "nowhere"), code=1)
    assert "city" in ask(ponds, capsys, "phrases", "MINI", "--style", "city", code=1)


def test_vault_note_and_properties(ponds):
    vault, u = ponds.vault_path("MINI"), uid(ponds, SOURCE)
    report = (vault / "wiki/reports/phrases.md").read_text()
    assert f"[[wiki/paragraphs/{u}\\|{u}]]" in report and "`village`" in report
    note = (vault / f"wiki/paragraphs/{u}.md").read_text()
    assert "sentences: 5\nwords_median: 5\nlong_share: 0\npassive_share: 20\nopener_the_share: 80\n" in note
    assert "words_median" not in (vault / f"wiki/paragraphs/{uid(ponds, 'twelve ponds')}.md").read_text()
    assert "[[wiki/reports/phrases|" in (vault / "wiki/index.md").read_text()


def test_a_corpus_that_is_away_does_not_stop_a_sync(ponds, tmp_path):
    shutil.rmtree(tmp_path / "corpus")
    sync_paper(ponds, "MINI", force=True)
    assert "| introduction |" in (ponds.vault_path("MINI") / "wiki/reports/phrases.md").read_text()


# ---------------------------------------------------------------- the pack for a writer

def test_bullets_one_by_one_and_their_relations():
    b = statements("\\begin{itemize}\n  \\item It is small because it is old. % why\n  \\item The pond is deep.\n\\end{itemize}")
    assert b == ["It is small because it is old.", "The pond is deep."]
    assert statements("- one\n- two\n  more") == ["one", "two more"]
    assert relations(b) == [{"bullet": 1, "relation": "cause", "cue": "because"}]
    assert [r["relation"] for r in relations(["However, it holds only if it rains.", "Rain, thus mud."])] == ["contrast", "condition", "consequence"]


def pack(ponds, capsys, u, *more):
    return ask(ponds, capsys, "context", "MINI", u, "--for-writer", *more)


def test_the_pack_of_a_draft(ponds, capsys):
    text = pack(ponds, capsys, uid(ponds, "twelve ponds"))
    assert "1. We visited twelve ponds every week.\n2. The jar was small because" in text
    assert "NOT ACCEPTED, do not convert, from the source text" in text
    assert "- bullet 2: cause ('because')" in text and "- bullet 3: contrast ('however')" in text and "consequence ('so that')" in text
    assert "Ponds change their colour. The colour follows" in text                                      # the paragraph before
    assert "its first statement\n\nThe open ponds are greener (Fig" in text and "stale remark" not in text
    assert "The shaded ponds stay clear." not in text


def test_the_pack_of_a_written_paragraph_keeps_its_wording_back(ponds, capsys):
    u = uid(ponds, "zebra")
    bullets = "- open water is warm\n- it cools at night"
    run(ponds, SetBullets(u, bullets, None))
    run(ponds, AcceptBullets(u, exact_digest(bullets)))
    text = pack(ponds, capsys, u)
    assert "zebra" not in text                                                                          # present wording: numbers only
    assert "the only content (accepted, base " in text and "1. open water is warm\n2. it cools at night" in text
    assert "## Present prose, numbers only\n\n2 sentences" in text
    assert "## Target: village, results (3 paragraphs)" in text
    assert "Colour of the ponds over the year" not in text and "Job:" not in text


def test_what_a_paragraph_points_to_and_its_job(ponds, capsys):
    text = pack(ponds, capsys, uid(ponds, "The open ponds are greener"))
    assert "Colour of the ponds over the year." in text
    assert "Job: why ponds are watched" in pack(ponds, capsys, uid(ponds, SOURCE))


def test_samples_and_their_hygiene(ponds, capsys, tmp_path):
    u = uid(ponds, "twelve ponds")
    text = pack(ponds, capsys, u, "--part", "methods")
    assert "### alder_2030 · methods" in text and "### birch_2031 · methods" in text       # one sample per paper first
    assert text.count("eight shared words in a row with a sample is refused") == 2
    text = pack(ponds, capsys, u, "--part", "methods", "--exclude-paper", "alder_2030")
    assert "alder_2030" not in text and "methods (1 paragraphs)" in text                   # its numbers are gone too
    text = pack(ponds, capsys, u, "--part", "methods", "--no-exemplars")
    assert "## Samples" not in text and "## Target: village, methods" in text
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"train": ["birch_2031"], "test": ["alder_2030"]}))
    text = pack(ponds, capsys, u, "--part", "methods", "--split-plan", str(plan), "--allow", "train")
    assert "birch_2031" in text and "alder_2030" not in text
    assert "not in the corpus" in ask(ponds, capsys, "context", "MINI", u, "--for-writer", "--exclude-paper", "alder", code=1)
