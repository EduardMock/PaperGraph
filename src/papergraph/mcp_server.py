"""`papergraph mcp`: the paper graph and the round trip as MCP tools for a writing agent, over stdio.

A thin layer: questions go to papergraph.query, annotations and edits through the command layer under the
sync lock (sync.run_command), builds through build_paper with all its gates. Needs the extra `mcp`.
"""
from __future__ import annotations

import functools
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from papergraph.build import build_paper
from papergraph.changes import change_lines, snapshot_changes
from papergraph.commands import AcceptBullets, AddLink, ProposeEdit, SetBullets, SetFlag, WithdrawEdit, review_record
from papergraph.config import Config, PaperConfig
from papergraph.corpus import allowed_papers, find, found_lines
from papergraph.db import connect
from papergraph.phrases import load_profile, phrases_data, phrases_lines, style_of
from papergraph.literature import Library
from papergraph.query import (context_data, edits_data, like_text, literature_data, literature_lines, map_data, map_lines,
                              positioning_data, positioning_lines, refs_data, refs_lines, state_data,
                              state_lines, unit_data, writer_data, writer_lines)
from papergraph.store import current_snapshot
from papergraph.sync import Locked, append_note, ingest_reviews, run_command, sync_paper
from papergraph.vault.render import REPORTED_SNAPSHOTS
from papergraph.vault.writer import index_problem

INSTRUCTIONS = """A LaTeX paper as units (sections, paragraphs, figures, tables, equations) with stable ids.
Find a unit with `map` and ask `state` whether its prose may be replaced. To write from accepted bullets take
`writer`, which never shows the present wording, else `context`. Propose the new raw LaTeX with `edit` and the
`base` you were given, then `build` with dry_run. Only `build` changes the paper, as a commit on a local branch."""


def make_server(cfg: Config) -> MCPServer:
    server = MCPServer("papergraph", instructions=INSTRUCTIONS)

    def tool(fn: Callable) -> Callable:
        """Register `fn`; a failure reaches the agent with its reason instead of as a crash."""
        @functools.wraps(fn)
        def run(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Locked as e:
                raise ToolError(f"{e}: another sync or build is running; try again") from None
            except Exception as e:
                raise ToolError(f"{type(e).__name__}: {e}") from e
        return server.tool(structured_output=False)(run)

    def folder(name: str) -> Path | None:
        return Path(name) if name else None

    def known(key: str) -> PaperConfig:
        if key not in cfg.papers:
            raise ValueError(f"unknown paper {key!r} (known: {', '.join(sorted(cfg.papers))})")
        return cfg.papers[key]

    def synced(key: str) -> PaperConfig:
        paper = known(key)
        if not cfg.db_path(key).is_file():
            raise ValueError(f"{key} has no database yet; run sync first")
        return paper

    @contextmanager
    def store(key: str) -> Iterator[tuple[sqlite3.Connection, PaperConfig]]:
        paper = synced(key)
        conn = connect(cfg.db_path(key))
        try:
            yield conn, paper
        finally:
            conn.close()

    def command(key: str, make: Callable[[sqlite3.Connection], object]) -> dict:
        synced(key)
        return outcome(*run_command(cfg, key, make, "mcp"))

    def outcome(status: str, reason: str | None) -> dict:
        if status == "rejected":
            raise ValueError(f"rejected: {reason}")
        return {"status": status, "reason": reason}

    @tool
    def papers() -> dict:
        """The configured papers and the commit each one was last read at (sha null: never synced)."""
        out = []
        for key, p in cfg.papers.items():
            snap = None
            if cfg.db_path(key).is_file():
                with store(key) as (conn, _):
                    snap = current_snapshot(conn)
            out.append({"key": key, "main": p.main, "si": p.si, "branch": p.branch, "sha": snap["sha"] if snap else None,
                        "committed_at": snap["committed_at"] if snap else None, "can_build": p.work_clone is not None})
        return {"papers": out}

    @tool
    def map(paper: str, section: str = "") -> str:
        """The paper in reading order, one line per unit: P paragraph, A abstract, F figure, T table, E equation,
        with id, file:lines, words and first words or label; `->` what it points to, `<-` what points to it.
        `section` is a regular expression on the title or label of any enclosing section."""
        with store(paper) as (conn, p):
            return "\n".join(map_lines(map_data(conn, p, section or None)))

    @tool
    def unit(paper: str, unit: str) -> dict:
        """One unit: place, raw LaTeX with its base hash, links in and out, citations, bullets, flag, note, open edit."""
        with store(paper) as (conn, p):
            return unit_data(conn, p, unit)

    @tool
    def context(paper: str, unit: str) -> dict:
        """Everything needed to revise the wording of one paragraph or the abstract: `unit` plus the raw text before and after,
        the other sentences that cite the same keys, and the open findings and todos on it."""
        with store(paper) as (conn, p):
            return context_data(conn, p, unit)

    @tool
    def state(paper: str, unit: str = "", style: str = "", style_digest: str = "") -> str:
        """Per paragraph: is the prose missing, current, stale or changed by the author, why, and whether it may be
        replaced. With `unit`, also the accepted versions of its bullets. `style` and `style_digest` are the ones you want."""
        with store(paper) as (conn, p):
            lines = state_lines(state_data(conn, p, unit or None, style=style or None, style_digest=style_digest or None))
            if (problem := index_problem(conn)) is not None:
                lines.append(f"the search index is out of date since {problem['first']['at']}: use file search")
            return "\n".join(lines)

    @tool
    def writer(paper: str, unit: str, style: str = "", corpus: str = "", part: str = "", move: str = "", samples: int = 0,
               exclude_papers: list[str] = []) -> str:
        """The input for writing one paragraph from its accepted bullets: bullets with their state and base, the relations
        they state, neighbours, what it points to, the targets of the style. The present wording is not in it. `corpus`
        is the folder of a style corpus (default: the one of the paper). `samples` adds published paragraphs of the
        style, to learn the build and never the wording, none from `exclude_papers`."""
        with store(paper) as (conn, p):
            return "\n".join(writer_lines(writer_data(
                conn, p, unit, corpus=folder(corpus), style=style or None, part=part or None, move=move or None, samples=samples,
                papers=allowed_papers(style_of(p, folder(corpus))[0], exclude_papers))))

    @tool
    def phrases(paper: str, unit: str = "", style: str = "", corpus: str = "") -> str:
        """How the sentences are built, next to the usual range of a style: of every prose paragraph, or of `unit`. `!`
        marks a clear deviation. It counts forms and judges no content."""
        with store(paper) as (conn, p):
            where, name = style_of(p, folder(corpus), style or None)
            return "\n".join(phrases_lines(phrases_data(conn, p, unit or None, load_profile(where, name) if where else None)))

    @tool
    def corpus_find(paper: str, part: str = "", move: str = "", like: str = "", corpus: str = "", n: int = 2,
                    exclude_papers: list[str] = []) -> str:
        """Published paragraphs that fit a `part` and a `move`, with how each sentence is built. `like` is a text, or a
        unit of the paper. Name the paper that is being written in `exclude_papers` if the corpus has it. Learn the build
        from them and never take their wording."""
        with store(paper) as (conn, p):
            where = style_of(p, folder(corpus))[0]
            if where is None:
                raise ValueError("name a corpus, or set style_corpus for the paper in the config")
            return "\n".join(found_lines(find(where, part=part or None, move=move or None, like=like_text(conn, like) if like else None,
                                              papers=allowed_papers(where, exclude_papers), n=n)))

    @tool
    def refs(paper: str, key: str = "") -> str:
        """Citation keys: cited together in a sentence, bridging sections, cited once, per section. With `key`,
        the sentences that cite this key and the keys cited beside it."""
        with store(paper) as (conn, p):
            return "\n".join(refs_lines(refs_data(conn, p, key or None)))

    @tool
    def literature(paper: str, key: str = "", section: str = "", find: str = "") -> str:
        """Cited papers with their Zotero item, whether their text is indexed, and the claims of literature review notes,
        each with its source level. `key` is one citation key or DOI, `section` a regular expression as in `map`.
        `find` (with `key`) gives the passages of the index for the words of a claim, and the review claims only when there
        is none. A review claim is no passage. One marked SECONDARY SOURCE or ABSTRACT ONLY was not read in the paper."""
        if key and section:
            raise ValueError("give a key or a section, not both")
        with store(paper) as (conn, p):
            return "\n".join(literature_lines(literature_data(
                conn, p, Library(cfg.zotero_dir, cfg.zotpilot_chroma), key or None, section or None, find or None)))

    @tool
    def positioning(paper: str) -> str:
        """Input for the positioning table: the closest papers with what they did, what none of them did, and what is known
        across the papers, each finding with the entries it rests on and their source levels."""
        with store(paper) as (conn, p):
            return "\n".join(positioning_lines(positioning_data(conn, p)))

    @tool
    def ingest(paper: str, path: str, action: Literal["add", "check", "remove"]) -> str:
        """Literature review notes in the form of docs/LITERATURE.md, a file or a folder. add: store them, or update the stored
        ones. check: only say what is wrong. remove: take the stored notes of this path out again. All files or none."""
        synced(paper)
        status, lines = ingest_reviews(cfg, paper, Path(path), "mcp", check=action == "check", remove=action == "remove")
        if status == "rejected":
            raise ValueError("\n".join(lines))
        return "\n".join(lines)

    @tool
    def changes(paper: str, since: str = "", last: int = REPORTED_SNAPSHOTS) -> str:
        """What each version changed, newest first, and the commands given in between. `since` is a synced commit."""
        with store(paper) as (conn, _):
            return "\n".join(change_lines(snapshot_changes(conn, last=last, since=since or None)))

    @tool
    def edits(paper: str) -> dict:
        """The pending and conflicting edits and those the last build refused, with the reason."""
        with store(paper) as (conn, _):
            return {"edits": edits_data(conn)}

    @tool
    def annotate(paper: str, unit: str, action: Literal["note", "flag", "link"], text: str = "", base: str = "",
                 to: str = "") -> dict:
        """Mark a unit. note: append `text` to its note; `base` is the unit's `note_base` ("" when null).
        flag: `text` is key, weak, unclear, cite, cut, move, done, or "" to clear it. link: to the unit `to`, `text` says why."""
        if action == "note":
            synced(paper)
            return outcome(*append_note(cfg, paper, unit, text, base or None, "mcp"))
        if action == "flag":
            return command(paper, lambda conn: SetFlag(unit, text or None))
        return command(paper, lambda conn: AddLink(unit, to, text))

    @tool
    def bullets(paper: str, unit: str, action: Literal["get", "set", "accept"], body: str = "", base: str = "") -> dict:
        """Draft bullets of a unit. get: the bullets and their `bullets_base`. set: replace them by `body`. accept:
        record that the author accepted them, only when the author said so. set and accept need `base`, the
        `bullets_base` you have read."""
        if action == "get":
            with store(paper) as (conn, p):
                d = unit_data(conn, p, unit)
            return {k: d[k] for k in ("bullets", "bullets_base", "accepted", "accepted_sha")}
        if not base:
            raise ValueError("base is missing; read the bullets first")
        return command(paper, lambda conn: SetBullets(unit, body, base) if action == "set" else AcceptBullets(unit, base))

    @tool
    def edit(paper: str, unit: str, action: Literal["propose", "withdraw"], text: str = "", base: str = "",
             allow_anchors: bool = False, record: dict | None = None) -> dict:
        """Queue a new raw LaTeX `text` for a paragraph or the abstract, or withdraw the open edit. `base` is the
        unit's `base` the text started from. The paper changes only at `build`. `allow_anchors` lets citations,
        references, labels, equations and macros change; use it only when the author asked for such a change.
        `record` belongs to a text that was written from accepted bullets and passed its review: bullets (the
        `bullets_base` it was written from), style, style_digest, procedure_digest, reviewer, review ("passed")."""
        if action == "withdraw":
            return command(paper, lambda conn: WithdrawEdit(unit, "mcp"))
        if not base:
            raise ValueError("base is missing; read the unit first")
        made_from = review_record(record) if record is not None else None
        return command(paper, lambda conn: ProposeEdit(unit, text, base, "mcp", allow_anchors, made_from))

    @tool
    def build(paper: str, action: Literal["dry_run", "build", "undo"], only: list[str] = [],
              message: str = "") -> dict:
        """dry_run: the diff and the edit gates, the paper stays as it is. build: check the pending edits, commit them on the
        local branch and sync. undo: revert the newest commit, which must be a build. `only` limits it to the
        edits of these units, `message` goes into the commit. `code` is 0 on success; `lines` says what each gate found."""
        synced(paper)
        if action == "undo" and only:
            raise ValueError("undo takes back the whole build; leave out `only`")
        return asdict(build_paper(cfg, paper, dry_run=action == "dry_run", only=tuple(only), message=message, undo=action == "undo"))

    @tool
    def sync(paper: str) -> dict:
        """Read the newest version of the paper and bring graph, findings and vault in step."""
        known(paper)
        r = sync_paper(cfg, paper)
        return {"sha": r.sha, "changed": r.changed, "findings_open": r.findings_open,
                "stats": asdict(r.stats) if r.stats else None}

    return server
