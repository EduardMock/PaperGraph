# PaperGraph design

Written 2026-12-02. Drafted by a two-agent team: a user agent who worked through a real manuscript and ranked the features a writer needs, and an architect who designed against that list. The build order is in [ROADMAP.md](ROADMAP.md).

## What it is

PaperGraph keeps a graph of a LaTeX paper next to the paper. Every atomic idea of the paper is one node. The user rearranges, flags, replaces, chains and groups nodes in a local web editor, and writes notes and links in an Obsidian vault. Depending on the mode, those edits stay local, appear in Overleaf as suggestions, or are applied to the paper automatically.

## Decisions

| Topic | Decision |
|---|---|
| Language and env | Python 3.12, one conda/micromamba environment (`environment.yml`) |
| Code, state, logs | The repository; `state/`, `logs/`, `local/` and `config.toml` are git-ignored |
| Reading the paper | PaperGraph owns a bare mirror at `state/clones/<overleaf id>.git`. It reads the remote URL from the user's working clone with `git config --get` and never touches that clone otherwise |
| Parsing | Own lexer and block parser that survive damaged LaTeX. `pylatexenc` is a helper for LaTeX-to-plain-text inside one block, never for document structure |
| State | One SQLite file per paper, `state/<KEY>.sqlite`, WAL mode |
| Write path | Every state change is a command. `commands.execute` appends one event and updates the tables in one transaction. The event log is append-only |
| Surfaces | Web graph editor and Obsidian vault are projections of SQLite. Vault edits are detected by comparing each file with the hash PaperGraph last wrote |
| Vault | One per paper at `<vaults_root>/PaperGraph-<KEY>/`, outside any cloud-synced folder; other machines mount `vaults_root` with `scripts/mount-vaults.sh`. Its git directory is `state/vault-git/<KEY>.git` |
| Vault content | No raw LaTeX, no `- [ ]` lines, no sync time. The commit SHA appears only in the index note, so an Overleaf edit rewrites few files |
| Paper text in the vault | Phase 1 notes carry only the first 8 words of each paragraph. Full plain text stays in SQLite. Idea statements in phase 2 will go into the vault; the user confirms that before phase 2 |
| Real manuscripts in the repo | Never. Tests use synthetic `.tex` fixtures and the made-up paper in `examples/demo`. `scripts/export_fixture.py` exports a real tree into the git-ignored `state/fixtures/` for local checks |
| LLM | Headless `claude -p --model claude-sonnet-5-5 --output-format json --json-schema`, from phase 2 on |
| Literature | ZotPilot index and Zotero databases, read-only, phase 6 |

## Atomic ideas and identity

- A **block** is a paragraph, a caption or the abstract. A **sentence** is a span inside one block. Sentence spans tile the block: no overlap and no uncovered text.
- A display equation is an atom inside its sentence. The sentence ends after the equation only if the equation body ends with a full stop.
- An **idea** (phase 2) is one statement backed by a contiguous run of whole sentences in one block. Every sentence belongs to exactly one idea or is marked connective. A sentence that carries two assertions stays one idea with a second line in `facets`.
- Ids are a prefix plus a counter (`u0042` unit, `s00317` sentence, `i0123` idea, `a017` action). An id is assigned once and never reused.
- Ids are carried across paper versions by exact text hash first, then by fuzzy match at ratio 85 or higher, one-to-one. A typo fix or a move keeps the id.
- Each sentence stores a text-quote anchor (`exact`, `prefix`, `suffix`) and the hash of its text. An action records the hash it was made against and is not applied when the hash has changed.

## Modes

| Mode | Effect on Overleaf |
|---|---|
| `observe` | none |
| `suggest` | an approved action lands as a `\todo` through git, at most 3 open `PG-` todos per section |
| `live` | an approved action is applied after a quiet period, one revertible commit per action |

- The mode is set per paper and can be overridden per section.
- The quiet period defaults to 10 minutes. It is measured as polls with an unchanged SHA spanning that time. Any commit touching the same file resets it.
- A move is one commit in every mode. In `suggest` it writes two markers, `PG-n move` at the source and `PG-n lands here` at the target.
- In `live`, mechanical actions and text the user typed apply automatically. LLM-drafted text needs one click. A diff hunk outside the anchored span is rejected.
- Suggestions go through a `Channel` interface. The first channel is git plus `\todo`. Overleaf tracked changes can be a later channel.

## Features

Priorities come from the user agent. The phase column is the architect's assignment.

| # | Feature | Priority | Phase |
|---|---|---|---|
| 1 | Paper never damaged: an edit between approve and apply orphans the action, no write | MUST | 1 anchors and hashes, 3 guard at apply |
| 2 | Notes survive text change | MUST | 1 for section and figure notes, 2 for idea notes |
| 3 | Storyline chains: promise, method, result, conclusion, with breaks marked | MUST | 2 as a report, 4 as a graph view |
| 4 | Abstract and Conclusion coverage table | MUST | 2 |
| 5 | Review queue with before and after per action | MUST | 3 |
| 6 | Per-action undo | MUST | 3 for todos, 5 for live edits |
| 7 | Introduced-before-used and defined-but-unused terms | MUST | 2 |
| 8 | Damage and lint detector | MUST | 1, typos in 2 |
| 9 | Co-author safety: todo cap of 3 per section | MUST | 3 |
| 10 | Mode per section | SHOULD | 1 setting, effective in 3 and 5 |
| 11 | Todo inventory split into live, dormant and plain comments | MUST | 1 |
| 12 | Dormant text indexed and searchable, never counted as paper | SHOULD | 1 |
| 13 | Figure-to-claim tracing with the `% src:` script | SHOULD | 1 per paragraph, 2 per idea |
| 14 | Numbers consistency across the paper | SHOULD | 2 |
| 15 | Word budget per section against a target the user sets | SHOULD | 1 |
| 16 | Plan against paper: `storyline.tex` bullets marked done, partial or absent | SHOULD | 2 |
| 17 | Literature evidence per cited claim, with page and supported/unclear mark | SHOULD | 6 |
| 18 | Search by words, term, cite key or figure | SHOULD | 1, ideas and terms in 2 |
| 19 | Change digest in ideas, not lines | SHOULD | 2 |
| 20 | Groups and duplicate merge | SHOULD | 4, merge applies in 5 |
| 21 | Export | COULD | the vault is the Markdown export; PDF deferred |
| 22 | Reviewer-response support | COULD | deferred; no paper is in review |
| 23 | Style-rule checks | COULD | 2 for mechanical rules only |

Behaviours the user rejects: unapproved Overleaf edits, edits outside the shown span, rewriting prose that was not selected, ids that change on a typo fix, `\todo` clutter, a graph of 400 nodes as the default view, dismissed warnings that return, paper text sent beyond the configured LLM, a half-written vault, mass OneDrive uploads.

## Phases

The original phase plan (core, ideas, suggest, graph editor, live, literature) was re-cut during the build: the
viewer, annotations and the read-only literature layer came first, because they need no write path and no LLM.
The current order is in [ROADMAP.md](ROADMAP.md).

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
| I7 | No vault file contains `- [ ]`, `\begin{`, `\cite{` or `\ref{` |
| I8 | No `.git` inside the vault; mirror, database and vault git resolve under `state/` |
| I10 | A dismissed finding is never `open` |
| I11 | In observe mode the remote branch has no commit whose message starts with `papergraph:` |
| I12 | (phase 2) Every sentence is in exactly one idea or connective; idea spans are contiguous |
| I13 | (phase 3) One commit per in-paper action; open `PG-` todos per section within the cap; no action applied on a mismatched hash |

## Data model

Phase 1 tables: `meta`, `id_seq`, `events`, `snapshots`, `units`, `sentences`, `unit_history`, `refs`, `todos`, `dormant`, `findings`, `notes`, `section_settings`, `vault_files`, `sync_runs`, and the FTS5 table `fts`. The DDL is in the phase 1 plan, Task 1.

Later tables: `ideas`, `edges`, `terms`, `idea_terms`, `quantities`, `llm_cache`, `embeddings` (phase 2); `actions` (phase 3); `groups`, `group_members`, `layout` (phase 4); `lit_items`, `evidence` (phase 6).

Event payloads hold ids, SHAs and counts, never paper text.

## Lessons from the first real paper

The first manuscript showed which damage a checker must catch on a single snapshot, because it can be older than the previous commit: two paragraphs spliced mid-word with a `\subsection` heading and a `\cite{` lost, which leaves a bare bib key and a stray `}`. It also showed that an abstract can live in a macro argument instead of an `abstract` environment (`abstract_macro`), that Overleaf's editor commits as committer `node` (git cannot tell co-authors apart), and that todos come in three forms: live `\todo`/`\TODO`, commented-out ones, and plain `% TODO` comments.

## Open points

- **Paper text in OneDrive from phase 2 on.** Idea statements are plain-text paper content and would sync to Microsoft. Needs the user's yes before phase 2.
- **Order of phases 3 and 4.** The user asked for the graph editor; the architect put suggest mode first.
- **Word counts.** The 5% agreement with `texcount` cannot be tested until `texcount` is installed.
- **Lost headings.** Finding which heading a splice destroyed needs a walk through history and is not in phase 1. The splice itself is found through its brace and cite-key damage.
- **Co-author attribution.** Needs Overleaf's history API, a later adapter.
