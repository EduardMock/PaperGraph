# Roadmap

PaperGraph is built in phases. Each phase ends with working software and lands on `main` as its own merge.
The full design is in [DESIGN.md](DESIGN.md).

| Phase | What it delivers | State |
|---|---|---|
| 1. Core | Read the paper from git, parse it, keep stable ids, lint it, write the vault, `papergraph check` | done |
| 2. Viewer | The web app: map (ordered and graph), balance, references, vault; figures and tables; full text | done |
| 3. Annotations | Flags, your own links and notes from the app, kept in the vault and across paper edits | done |
| 4. Literature | References joined with Zotero: abstracts, your highlights and notes, PDFs; passage search via ZotPilot | done, read-only |
| 5. Ideas | Atomic ideas inside paragraphs with an LLM, terms and aliases, idea-level links, coverage and gap reports | planned |
| 6. Suggest | Approved actions land in Overleaf as `\todo` notes through git, with a review queue and undo | planned |
| 7. Live | Approved edits applied to the anchored text after a quiet period, one revertible commit each | planned |
| 8. Investigation tools | Tools that analyse the paper's structure and evidence for you | planned |
| 9. Drafting tools | Tools that help write and restructure text from the graph | planned |

## Phase 1: Core

- **Mirror:** a bare git mirror of the paper's repository; the user's own clone is only asked for its remote URL.
- **Parser:** own lexer and block parser that survive damaged LaTeX (stray braces, spliced paragraphs).
- **Identity:** sentence and paragraph ids carried across versions by hash, then fuzzy match; never reused.
- **Store:** SQLite with an append-only event log; every change is a command.
- **Lint:** braces, citation keys outside `\cite`, unknown keys and labels, truncated and oversize paragraphs, empty and unlabelled sections, unreferenced floats, word budgets, todos and commented-out text.
- **Vault:** one note per section, paragraph and figure, plus reports; user notes below a marker survive regeneration.
- **CLI:** `sync`, `check`, `todos`, `search`, `show`, `dismiss`.

## Phase 2: Viewer

- `papergraph serve`: a React app served from the package, bound to `127.0.0.1`.
- Map in reading order or as a force-directed graph; Balance (words and figure use per section); References; Vault.
- Figures rendered from the mirror (PDF pages via `pdftocairo` when installed), tables parsed from their source.

## Phase 3: Annotations

- Flags (key point, weak, unclear, needs citation, cut, move, done), labelled links between any two units, notes.
- Written through the command layer, shown in the app and in the vault (`reports/marks.md`, tags, wikilinks).
- Your own Markdown notes under `notes/` in the vault, editable in the app.

## Phase 4: Literature

- `references.bib` joined with the sentences that cite each key.
- Optional, read-only: Zotero (item, abstract, highlights, notes, PDF) and the ZotPilot index (passages).

## Phase 8: Investigation tools (planned)

- **Insights view:** results that never reach the conclusion or abstract, figures used once, overloaded or
  unsupported paragraphs, citation clusters, overlap between sections; recomputed on every sync.
- **Claim support:** check each cited claim against passages from the cited paper.
- **Term tracking:** where each term is introduced and used; terms used before they are defined.
- **Number consistency:** the same quantity reported with different values in different places.
- **Change digest:** what a co-author changed, described in ideas, not lines.

## Phase 9: Drafting tools (planned)

- **Outline from the graph:** reorder sections and paragraphs in the graph, get a new outline back.
- **Draft from notes:** turn flagged items, links and notes into a revision plan or a first draft of a paragraph.
- **Abstract and conclusion builder:** proposed from the results the graph shows as central.
- **Missing pieces:** suggest paragraphs for broken chains (promised but never delivered, delivered but never concluded).
- **Response to reviewers:** attach reviewer comments to units and track which edit answers each.

## Later phases

Phases 5 to 9 follow the design: an LLM proposes atomic ideas and their links; the user's graph edits become
actions; approved actions reach the paper first as `\todo` notes, then as reviewed edits. No phase writes to the
paper until the user approves each change.
