from collections import Counter

from papergraph.commands import DismissFinding, execute
from papergraph.commands import SyncSnapshot
from papergraph.gitmirror import CommitInfo
from papergraph.lint import BLOCK_KEY, SECTION_KEY, bind_units, fingerprint, lint_docs, record_findings
from papergraph.texparse import parse_tex

BIB = frozenset({"kim2020", "fisher1936", "unused2001"})


def test_mini_findings(mini_dir):
    d = parse_tex((mini_dir / "main.tex").read_text(), "main.tex", abstract_macro="normalsize")
    si = parse_tex((mini_dir / "SI.tex").read_text(), "SI.tex")
    assert Counter(f.rule for f in lint_docs([d, si], BIB)) == {"abstract-empty": 1, "section-unlabelled": 2}


def test_splice_detected(mini_dir):
    d = parse_tex((mini_dir / "spliced.tex").read_text(), "spliced.tex")
    got = {(f.rule, f.line) for f in lint_docs([d], BIB)}
    assert {("brace-unbalanced", 6), ("cite-key-outside-cite", 6), ("para-truncated", 4), ("word-repeated", 6)} <= got


def test_dormant_ref_silent(mini_dir):
    d = parse_tex((mini_dir / "main.tex").read_text(), "main.tex", abstract_macro="normalsize")
    assert not [f for f in lint_docs([d], BIB) if f.rule == "ref-unknown-label"]      # \ref{fig:old} is commented


def test_unknown_cite_and_ref():
    d = parse_tex("\\section{A}\\label{a}\nSee \\cite{nokey} and \\ref{nolabel}.\n", "m.tex")
    assert {f.rule for f in lint_docs([d], BIB)} == {"cite-unknown-key", "ref-unknown-label"}


def test_word_budget():
    d = parse_tex("\\section{A}\\label{sec:a}\nOne two three four five.\n", "m.tex")
    assert [f.rule for f in lint_docs([d], BIB, word_targets={"sec-a": 3})] == ["word-budget"]


def test_fp_stable_under_line_shift(conn, mini_dir):
    t = (mini_dir / "spliced.tex").read_text()

    def fps(src, sha):
        doc = parse_tex(src, "spliced.tex")
        execute(conn, SyncSnapshot(CommitInfo(sha, None, "a", "node", "2026-12-02T10:00:00Z", "m"), (doc,), BIB),
                "system", "system")
        found = bind_units(conn, lint_docs([doc], BIB))
        assert not [f.key for f in found if f.key.startswith((BLOCK_KEY, SECTION_KEY))]
        return {fingerprint(f) for f in found}
    assert fps(t, "a1") == fps(t.replace("\\begin{document}", "\\begin{document}\n\n"), "a2")


def test_word_budget_counts_subsections():
    d = parse_tex("\\section{A}\\label{sec:a}\n\\subsection{B}\\label{b}\nOne two three four five.\n", "m.tex")
    assert [f.rule for f in lint_docs([d], BIB, word_targets={"sec-a": 3})] == ["word-budget"]


def test_dismissed_stays_and_resolved(conn, mini_dir):
    fs = lint_docs([parse_tex((mini_dir / "spliced.tex").read_text(), "spliced.tex")], BIB)
    record_findings(conn, 1, fs)
    fp0 = fingerprint(fs[0]); execute(conn, DismissFinding(fp0, "known"), "edm", "cli")
    record_findings(conn, 2, fs)
    assert conn.execute("SELECT status FROM findings WHERE fp=?", (fp0,)).fetchone()[0] == "dismissed"
    record_findings(conn, 3, [])
    assert conn.execute("SELECT count(*) FROM findings WHERE status='open'").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM findings WHERE fp=?", (fp0,)).fetchone()[0] == "dismissed"


import pytest

from papergraph.lint import lint_docs as _lint

_NEG = [
    "We use it \\cite{kim2020}.",
    "We have\n\\begin{equation}\nx = 1\n\\end{equation}",
    "We list:\n\\begin{itemize}\n\\item a\n\\end{itemize}",
    "Text.\\footnote{Note.}",
    "(see above.)",
    "He said ``go.''",
    "See \\url{http://x.org/smith2020/p}.",
    "See \\href{http://x.org/smith2020}{the page}.",
]


@pytest.mark.parametrize("para", _NEG)
def test_negative_damage_rules(para):
    d = parse_tex("\\section{A}\\label{a}\n" + para + "\n", "m.tex")
    bad = {"para-truncated", "cite-key-outside-cite"}
    assert not [f for f in _lint([d], BIB | {"smith2020"}) if f.rule in bad]


def test_glued_key_in_two_paragraphs_gives_two_findings():
    d = parse_tex("\\section{A}\\label{a}\nWe saw simulkim2020}. Done.\n\nAnd again simulkim2020}. Done.\n", "m.tex")
    assert sum(f.rule == "cite-key-outside-cite" for f in _lint([d], BIB)) == 2


def test_multi_file_lint():
    from test_texparse import _project
    docs = _project()
    found = {(f.rule, f.file, f.line) for f in lint_docs(docs, BIB)}
    assert ("input-missing", "main.tex", 12) in found
    assert not [f for f in found if f[0] in ("ref-unknown-label", "section-empty")]   # labels and sections span files
