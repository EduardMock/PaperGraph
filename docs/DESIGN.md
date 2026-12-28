# PaperGraph design

The rules that the code follows, and why. The round trip from the vault to the paper has its own page:
[ROUNDTRIP.md](ROUNDTRIP.md). What is planned is in [ROADMAP.md](ROADMAP.md).

## What it is

PaperGraph keeps a graph of a LaTeX paper next to the paper. Sections, paragraphs, figures, tables and labelled equations are
nodes with stable ids. The user marks, links and rewrites them in a web app, in an Obsidian vault, on the command line or
with an agent. Text changes reach the paper only through `papergraph build`, as commits in a local repository.

## Decisions

| Topic | Decision |
|---|---|
| Language and env | Python 3.12 or newer. Two packages: `pylatexenc`, `rapidfuzz`. The agent server is an extra (`mcp`) |
| Code, state, logs | The repository; `state/`, `logs/`, `local/` and `config.toml` are git-ignored |
| Reading the paper | PaperGraph owns a bare mirror at `state/clones/<overleaf id>.git`. It reads the remote URL from the user's working clone with `git config --get` and never touches that clone otherwise |
| Parsing | Own lexer and block parser that survive damaged LaTeX. `pylatexenc` is a helper for LaTeX-to-plain-text inside one block, never for document structure |
| State | One SQLite file per paper, `state/<KEY>.sqlite`, WAL mode |
| Write path | Every state change is a command. `commands.execute` appends one event and updates the tables in one transaction. The event log is append-only |
| Surfaces | The web app, the vault, the command line and the agent server (`mcp_server.py`) share the functions of `query.py`, `commands.py` and `build.py`. App and vault are projections of SQLite. Vault edits are detected by comparing each file with the hash PaperGraph last wrote |
| Vault | One per paper at `<vaults_root>/PaperGraph-<KEY>/`, outside any cloud-synced folder; other machines mount `vaults_root` with `scripts/mount-vaults.sh`. Its git directory is `state/vault-git/<KEY>.git` |
| Vault content | No raw LaTeX outside the editable regions of paragraph notes ([ROUNDTRIP.md](ROUNDTRIP.md)), no `- [ ]` lines, no sync time. The commit SHA appears only in the index note and `wiki/reports/changes.md`, so an Overleaf edit rewrites few files |
| Paper text in the vault | A paragraph note holds the raw text of its paragraph. Other notes show its first 8 words |
| State of the prose | Computed from the store on every question, never stored (`dependencies.rendering_state`). The build asks the same function for its permission |
| Real manuscripts in the repo | Never. Tests use synthetic `.tex` fixtures and the made-up paper in `examples/demo`. `scripts/export_fixture.py` exports a real tree into the git-ignored `state/fixtures/` for local checks |
| LLM | None is called. A writing agent uses the command line or the agent server from outside |
| Literature | Zotero databases and ZotPilot index, read-only |
| Literature review notes | Files of the author or an agent in a strict form ([LITERATURE.md](LITERATURE.md)). The text is stored whole and read on every question, so there is no second copy that can differ. A claim carries its source level in every answer and is never called a passage |

## Units and identity

- A **block** is a paragraph, a caption or the abstract. A **sentence** is a span inside one block. Sentence spans tile the block: no overlap and no uncovered text.
- A display equation is an atom inside its sentence. The sentence ends after the equation only if the equation body ends with a full stop.
- Ids are a prefix plus a counter (`u0042` unit, `s00317` sentence, `e0001` edit). An id is assigned once and never reused.
- Ids are carried across paper versions by exact text hash first, then by fuzzy match at ratio 85 or higher, one-to-one. A typo fix or a move keeps the id.
- Each sentence stores a text-quote anchor (`exact`, `prefix`, `suffix`) and the hash of its text. An edit records the digest of the text it started from and is not applied when the text has changed.

## Invariants checked by `papergraph check`

Violations set the exit code. Paper findings (damage, lint) are listed and change the exit code only with `--strict`.

| Code | Invariant |
|---|---|
| I1 | Sentence spans tile each block |
| I2 | No id on two live rows; `id_seq.next` exceeds every issued id |
| I3 | Each live sentence's stored hash equals the hash recomputed from the mirror at the snapshot SHA |
| I4 | Each live sentence's anchor resolves to exactly its own span |
| I5 | `events.seq` is gap-free; UPDATE and DELETE on `events` are blocked by triggers |
| I6 | Every rendered file is in `vault_files`; a differing disk hash is a pending user edit, not a violation |
| I7 | No vault file contains `- [ ]`, `\begin{`, `\cite{` or `\ref{` outside the editable regions |
| I8 | No `.git` inside the vault; mirror, database and vault git resolve under `state/` |
| I10 | A dismissed finding is never `open` |
| I11 | In observe mode the remote branch has no commit whose message starts with `papergraph:` |

## Data model

| Group | Tables |
|---|---|
| Core | `meta`, `id_seq`, `events`, `snapshots`, `units`, `sentences`, `unit_history`, `refs`, `todos`, `dormant`, `findings`, `notes`, `section_settings`, `vault_files`, `sync_runs`, full-text table `fts` |
| Annotations | `flags`, `user_links` |
| Round trip | `unit_raw`, `bullets`, `bullet_versions`, `renderings`, `evidence_values`, `unit_content`, `splits`, `prepared_files`, `edits`, `identity_hints`, `build_baselines` ([ROUNDTRIP.md](ROUNDTRIP.md), "Store") |
| Literature | `literature_notes`, `literature_refs` |

`db.connect` upgrades an older store when it opens it. Two stores of older versions are in `tests/fixtures/upgrade/`.

Event payloads hold ids, SHAs and counts, never paper text.

## What a checker of a living paper meets

- Damage can be older than the previous commit, so every check works on one snapshot. Example: two paragraphs spliced in the
  middle of a word, with a lost heading and a lost `\cite{`. What stays is a bare citation key and a stray `}`.
- An abstract can be the argument of a macro instead of an `abstract` environment (`abstract_macro`).
- The editor of Overleaf commits as committer `node`, so git cannot tell co-authors apart.
- Todos come in three forms: live `\todo` or `\TODO`, commented-out ones, and plain `% TODO` comments.

## Open points

- **Lost headings.** The checker finds a splice through its brace and citation damage. It does not say which heading was lost.
- **Co-authors.** Who changed what needs the history of Overleaf, not git.
- **Web app.** It binds to `127.0.0.1` and has no login. It does not check the `Host` header, so do not open it to a network
  that you do not trust.
