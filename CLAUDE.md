# PaperGraph

PaperGraph builds a paper from a vault. The vault holds what is known (sources), what was found (own results), what
follows from them (arguments) and in which order it is told (stories). The paragraphs of the paper are the last layer, and
text reaches the `.tex` files only through `papergraph build`. Every note names the notes it rests on, so an argument can be
followed down to a source that can be opened, and a change of a source reopens exactly the statements that depend on it.

An existing paper enters the same structure in the other direction: `prepare` and `map` decompose it into units, and the
upper layers are filled in afterwards. Both directions use the same ids.

Read first: [docs/DESIGN.md](docs/DESIGN.md) (rules and why), [docs/ROUNDTRIP.md](docs/ROUNDTRIP.md) (vault to paper),
[docs/LITERATURE.md](docs/LITERATURE.md) (review notes), [docs/ROADMAP.md](docs/ROADMAP.md) (phases).
`docs/proposals/` holds proposals. Nothing there is built until the roadmap says so.

## Layers

The paper is built upwards through these layers. Two kinds of link exist. A justification link (`rests_on`, `qualifies`,
`challenges`) carries evidence. It points to the same or an earlier layer and the set of all justification links has no cycle,
so an argument may rest on another argument. A navigation link (index, see also, wiki link in running text) may point anywhere
and is never evidence. Sources (layer 1) feed literature claims. Investigation records (layer 3) are a second, parallel input
and do not rest on literature claims. A story starts from a question and a reader, written before the arguments are chosen.

| # | Layer | One note is | Written by | State |
|---|---|---|---|---|
| 1 | Sources, literature | a Zotero item with attachment and indexed passages, read-only | Zotero | built |
| 2 | Literature claims | one statement of one paper with source level, scope, quote and page | agent, checked by the author | branch `literature-notes` (`literature`, `ingest`) |
| 3 | Investigation records | one own result: number, figure panel or table cell, with the run or script it comes from and its validity range | agent from the project files | not built. Number macros, captions and sheet entries are tracked as evidence of a paragraph |
| 4 | Arguments | one claim of the paper: the notes of layers 2 to 4 it needs together, what supports, qualifies or challenges it, its limit, the open test | agent proposes, author accepts | proposal ([vault-first.md](docs/proposals/vault-first.md), [question-evidence.md](docs/proposals/question-evidence.md)) |
| 5 | Stories | an ordered selection of arguments for one reader and one paper type, with what it leaves out | author chooses among proposals | proposal ([vault-first.md](docs/proposals/vault-first.md)) |
| 6 | Sheet and bullets | section sheet entries and draft bullets per unit, each bullet pointing to its argument | agent proposes, author accepts | built, without the pointer to an argument |
| 7 | Rendering | the paragraph of a unit, with its state against bullets, evidence and style | agent proposes, `build` writes | built |

Paper type, journal and prose style are settings of the writing agent (skill `paper-writing`), not of PaperGraph.

The vault follows the wiki pattern: sources are immutable, notes are the working layer, this file is the schema. `index.md`
is the catalogue of the vault (one line per note, by layer), `log.md` is the append-only list of operations
(`## [date] operation | title`). Three operations cover the work: **ingest** (a source or a result becomes notes),
**query** (an answer is assembled from notes, and a good answer is filed as an argument), **lint** (orphans, stale notes,
arguments without a source, a conclusion that rests on a qualified premise). Index, log and the mechanical part of lint are
planned with layer 4.

## Rules that must hold

- **No model inside.** PaperGraph calls no LLM. A writing agent uses the command line or `papergraph mcp` from outside.
- **Every state change is a command.** `commands.execute` appends one event and updates the tables in one transaction. The
  event log is append-only. Accepted bullet versions and renderings are never overwritten.
- **Surfaces are thin.** Web app, vault, CLI and agent server share `query.py`, `commands.py` and `build.py`. A new answer
  goes into the shared function first.
- **The store is the truth, the vault is where it is read and written.** Generated regions of a note are a projection and
  are never edited by code outside the writer. Authored notes (claims, records, arguments, stories) and text below the user
  marker are input: `ingest` reads them, checks ids, links and base hashes, and turns each change into a command.
- **Justification has no cycle, navigation is free.** Only typed justification links count as support, and a check for
  support never follows a navigation link. A revision of a claim is a qualifier or a challenge link on it, not an edit of
  the claim it corrects. A paragraph without a bullet, a bullet without an argument and an argument without a source are
  reported, not repaired. (Design agreed 28 Dec 2026, not yet tested: plain files first, code only after a measured gain.)
- **Ids are stable.** Assigned once, never reused, carried across versions by hash and then fuzzy match.
- **A write needs an exact base.** Whitespace-normalised hashes may match identities. They never permit a write.
- **Only the author accepts.** No agent accepts bullets, and the presence of itemised LaTeX is no acceptance.
- **A claim is not a passage.** A review claim carries its source level in every answer. A parsed note, a passed pointer
  check or a resolved DOI says nothing about scientific support.
- **Absence is bounded.** "Not found" always names the set that was searched.

## Custody

- No real manuscript text, no path of a private project, no name and no token in the repository. Tests use synthetic `.tex`
  fixtures and `examples/demo`. `scripts/export_fixture.py` writes real trees into the git-ignored `state/fixtures/`.
- `state/`, `logs/`, `local/` and `config.toml` are git-ignored and stay so.
- Zotero and the search index are read-only. No sync, indexing, network call or push happens as a side effect of a query.
- Benchmarks with private text, their keys and their scores live in the project that owns the paper, never here.

## Layout

| Path | Content |
|---|---|
| `src/papergraph/` | `texlex`, `texparse`, `sentences`, `identity` (reading), `db`, `store`, `commands` (state), `query`, `literature`, `dependencies`, `phrases`, `corpus` (answers), `build`, `prepare`, `guards`, `invariants` (write path), `vault/`, `serve`, `mcp_server`, `cli` (surfaces) |
| `frontend/` | React app, built into `src/papergraph/web/` with `npm run build` |
| `tests/` | one file per module, synthetic papers. `tests/acceptance/` needs `state/fixtures/` and runs with `-m acceptance` |
| `docs/` | design, round trip, literature form, roadmap, proposals |

## Working here

- Worktrees: `main` (released) in `../PaperGraph`, the development branch in its own folder (`../PaperGraph-litnotes` for
  `literature-notes`). One branch per feature, merged by the owner. Never commit to `main` directly, never push unasked.
- Python 3.12 or newer, `pip install -e ".[test]"` in the environment `papergraph`.
- The full test suite takes about ten minutes. On a shared login node run it through the batch system, in private scratch:
  `python -m pytest -q`. A single module (`python -m pytest -q tests/test_literature.py`) is fine for a quick check.
- A change of a command, a query or the vault comes with a synthetic test. Cases that every evidence feature must cover:
  renumbered claims keep their links, a withdrawn source, a changed revision of a source, a missing input of a joint
  inference, personal notes that survive.
- Docs follow the code in the same change: `README.md`, the page in `docs/`, `CHANGELOG.md`. Every option named in a doc
  exists in `--help`.
- A capability that is missing is reported as missing. Check `papergraph --help` of the installed version before a doc or a
  skill names a command.

## A writing feature needs a measured gain

Features for investigation and drafting (roadmap phases 5, 8, 9 and the proposals) are built only after a paired test shows
that they change what an author can defend. The rule of the test:

1. The same skill, model and sources in every arm. The arms differ in access only: ordinary files, PaperGraph, and a static
   export of the same facts. A feature that the static export matches is shipped as an export.
2. Independent executors, blind judges with a hidden key, a deletion twin that removes one source and checks that the
   dependent claim is withdrawn and the others are kept.
3. A new structure is first tried as a plain file handed to the writer. The store gets a new table only after that file
   beats a shuffled rendering of the same fields.
4. One change per round, keep or revert on fresh runs, held-out cases opened once.

The protocol, cases and results of the first paper are kept with that paper. This repository holds the rule and the synthetic
fixtures.

## With the skill `paper-writing`

The skill owns the rounds (plan, collect, bullets, prose, revision), the styles and the journals. PaperGraph owns units,
identity, state, evidence links and the write path. The skill reads `map`, `refs`, `context`, `state`, `phrases` and, on the
literature branch, `literature`. It proposes with `edit` and `bullets`. It never builds.

## Do not

- Add a model call, a second registry of notes, or a vault note type without a roadmap entry.
- Treat a rising score of a reviewer or a count of citations as support.
- Weaken a refusal of `build` to make a test pass.
- Move private benchmark material, machine paths or transient scores into this file.
