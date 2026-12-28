"""The MCP server gives the answers and the refusals of the command line."""
import asyncio
import json

import pytest

pytest.importorskip("mcp")

from papergraph import corpus
from papergraph.commands import ProposeEdit, execute
from papergraph.db import exact_digest
from papergraph.mcp_server import make_server
from papergraph.query import unit_data
from papergraph.store import unit_raw
from roundtrip import CAT, PEP, db, uid
from test_permission import record
from test_phrases import SOURCE, ask, ponds   # noqa: F401  `ponds` is a fixture
from test_state import NEW, OLD, PROSE, accept, state


def caller(cfg):
    server = make_server(cfg)

    def call(tool, **args):
        r = asyncio.run(server.call_tool(tool, {"paper": "MINI", **args}))
        return "\n".join(c.text for c in getattr(r, "content", r))
    return call


def test_every_tool_is_there(built):
    names = {t.name for t in asyncio.run(make_server(built).list_tools())}
    assert names == {"papers", "map", "unit", "context", "state", "writer", "phrases", "corpus_find", "refs", "literature",
                     "positioning", "ingest", "changes", "edits",
                     "annotate", "bullets", "edit", "build", "sync"}


def test_the_answers_are_those_of_the_command_line(ponds, capsys, monkeypatch):
    monkeypatch.setattr(corpus, "PLUGIN", None)                       # an order without the plugin is the same everywhere
    call, u, draft = caller(ponds), uid(ponds, SOURCE), uid(ponds, "twelve ponds")
    same = lambda got, *args: got.strip() == ask(ponds, capsys, *args).strip()
    assert same(call("state"), "state", "MINI") and same(call("state", unit=u, style="x"), "state", "MINI", "--unit", u, "--style", "x")
    assert same(call("phrases"), "phrases", "MINI") and same(call("phrases", unit=u), "phrases", "MINI", u)
    assert same(call("map"), "map", "MINI") and same(call("refs"), "refs", "MINI")
    assert same(call("writer", unit=draft), "context", "MINI", draft, "--for-writer", "--no-exemplars")
    assert same(call("writer", unit=draft, part="methods", samples=2, exclude_papers=["alder_2030"]),
                "context", "MINI", draft, "--for-writer", "--part", "methods", "--exclude-paper", "alder_2030")
    assert same(call("corpus_find", part="methods", exclude_papers=["alder_2030"]),
                "corpus", "find", "--paper", "MINI", "--part", "methods", "--exclude-paper", "alder_2030")


def test_the_refusals_are_those_of_the_command_line(ponds, capsys, monkeypatch):
    monkeypatch.setattr(corpus, "PLUGIN", None)
    call, u = caller(ponds), uid(ponds, SOURCE)
    for tool, args, cli in (
            ("state", {"unit": "u9999"}, ["state", "MINI", "--unit", "u9999"]),
            ("phrases", {"unit": "u9999"}, ["phrases", "MINI", "u9999"]),
            ("phrases", {"style": "city"}, ["phrases", "MINI", "--style", "city"]),
            ("writer", {"unit": u, "move": "jump"}, ["context", "MINI", u, "--for-writer", "--move", "jump"]),
            ("writer", {"unit": u, "exclude_papers": ["alder"]}, ["context", "MINI", u, "--for-writer", "--exclude-paper", "alder"]),
            ("corpus_find", {"move": "jump"}, ["corpus", "find", "--paper", "MINI", "--move", "jump"])):
        with pytest.raises(Exception) as e:
            call(tool, **args)
        said = str(e.value).partition("Error: ")[2]
        assert said and said.strip() in ask(ponds, capsys, *cli, code=1), (tool, str(e.value))


def test_the_writer_never_sees_the_present_wording(built):
    call, u = caller(built), uid(built, PEP)
    accept(built, u, OLD)
    call("annotate", unit=u, action="note", text="Peptides are nice")
    call("edit", unit=u, action="propose", text=PROSE, base=unit_data(db(built), built.papers["MINI"], u)["base"])
    text = call("writer", unit=u)
    assert "the peptides cluster" in text and exact_digest(OLD) in text and "accepted" in text
    for present in ("Peptides cluster cleanly", "clean clusters", "Peptides are nice"):
        assert present not in text
    assert "Peptides cluster cleanly" in call("context", unit=u)       # this one is for a revision


def test_round_trip_with_a_review_record(built):
    call, u, free = caller(built), uid(built, PEP), uid(built, CAT)
    call("bullets", unit=u, action="set", body=OLD, base="none")
    base = unit_data(db(built), built.papers["MINI"], u)["base"]
    call("edit", unit=u, action="propose", text=PROSE, base=base)
    assert "permission: bullets-not-accepted" in call("build", action="dry_run")
    call("bullets", unit=u, action="accept", base=exact_digest(OLD))
    with pytest.raises(Exception, match="a review record is a JSON object"):
        call("edit", unit=u, action="propose", text=PROSE, base=base, record={"style": "plain"})
    call("edit", unit=u, action="propose", text=PROSE, base=base, record=vars(record()))
    assert json.loads(call("build", action="build", message="Try the server"))["code"] == 0
    assert state(built, u) == ("current", [], True) and "style plain" in call("state", unit=u)
    assert json.loads(call("build", action="undo"))["code"] == 0 and PEP in unit_raw(db(built), u)
    accept(built, u, NEW)
    call("edit", unit=u, action="propose", text=PROSE, base=base, record=vars(record()))
    assert "written from other bullets" in call("build", action="build") and CAT in unit_raw(db(built), free)


def test_an_agent_leaves_the_open_edit_of_the_author_alone(built):
    call, u = caller(built), uid(built, PEP)
    base = unit_data(db(built), built.papers["MINI"], u)["base"]
    call("edit", unit=u, action="propose", text=PROSE, base=base)
    call("edit", unit=u, action="withdraw")                            # its own edit it may take back
    execute(db(built), ProposeEdit(u, PROSE, base, "vault"), "author", "vault")
    for args in ({"action": "withdraw"}, {"action": "propose", "text": "Other words.", "base": base}):
        with pytest.raises(Exception, match="the author made in the vault"):
            call("edit", unit=u, **args)
    assert [e["origin"] for e in json.loads(call("edits"))["edits"] if e["status"] == "pending"] == ["vault"]
