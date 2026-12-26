"""Helpers of the round-trip tests: propose, build and look at the clones of the `built` fixture."""
from __future__ import annotations

import dataclasses
import sqlite3
from pathlib import Path

from papergraph.commands import ProposeEdit, execute, raw_hash
from papergraph.config import Config
from papergraph.db import connect
from papergraph.store import unit_raw
from papergraph.sync import sync_paper
from gitutil import Repos, git

PEP = "Peptides cluster cleanly \\TODO{cite data}."          # a paragraph with a project macro
CAT = "The catalyst run gives two states \\TODO{add DOI}."


def db(cfg: Config) -> sqlite3.Connection:
    return connect(cfg.db_path("MINI"))


def work(cfg: Config) -> Path:
    return cfg.papers["MINI"].work_clone


def uid(cfg: Config, text: str) -> str:
    rows = db(cfg).execute("SELECT unit_id FROM unit_raw WHERE instr(raw, ?)", (text,)).fetchall()
    assert len(rows) == 1, (text, len(rows))
    return rows[0][0]


def propose(cfg: Config, unit: str, new: str, allow: bool = False) -> str:
    conn = db(cfg)
    r = execute(conn, ProposeEdit(unit, new, raw_hash(unit_raw(conn, unit)), "cli", allow), "author", "cli")
    assert r.status == "applied"
    return conn.execute("SELECT id FROM edits ORDER BY created_seq DESC LIMIT 1").fetchone()[0]


def edit(cfg: Config, edit_id: str) -> sqlite3.Row:
    return db(cfg).execute("SELECT * FROM edits WHERE id=?", (edit_id,)).fetchone()


def commits(cfg: Config) -> int:
    return int(git(work(cfg), "rev-list", "--count", "HEAD"))


def state(cfg: Config, repos: Repos) -> tuple:
    """Everything a refused build must leave alone: work clone, hub, snapshots, units."""
    conn = db(cfg)
    return (git(work(cfg), "rev-parse", "HEAD"), git(work(cfg), "status", "--porcelain"),
            git(repos.remote, "rev-parse", "main"),
            [tuple(r) for r in conn.execute("SELECT sha FROM snapshots")],
            [tuple(r) for r in conn.execute("SELECT id, text_hash, start_off FROM units ORDER BY id")],
            [tuple(r) for r in conn.execute("SELECT id, status FROM edits ORDER BY id")],
            conn.execute("SELECT count(*) FROM identity_hints").fetchone()[0])


def with_paper(cfg: Config, **changes) -> Config:
    return dataclasses.replace(cfg, papers={"MINI": dataclasses.replace(cfg.papers["MINI"], **changes)})


def update(cfg: Config, repos: Repos, name: str, content: bytes) -> None:
    """Commit exact bytes on the hub, bring the work clone and the store in step."""
    (repos.source / name).parent.mkdir(parents=True, exist_ok=True)
    git(repos.source, "pull", "-q", "--ff-only", "origin", "main")
    (repos.source / name).write_bytes(content)
    git(repos.source, "add", name)
    git(repos.source, "commit", "-qm", "Update on Overleaf.")
    git(repos.source, "push", "-q", "origin", "main")
    git(work(cfg), "pull", "-q", "--ff-only")
    sync_paper(cfg, "MINI")


def note(cfg: Config, unit: str) -> Path:
    return cfg.vault_path("MINI") / f"wiki/paragraphs/{unit}.md"


def report(cfg: Config, name: str = "roundtrip") -> str:
    return (cfg.vault_path("MINI") / f"wiki/reports/{name}.md").read_text()
