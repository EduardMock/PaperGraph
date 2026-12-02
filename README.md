<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
    <img src="assets/banner-light.svg" alt="PaperGraph" width="100%">
  </picture>
</p>

<p align="center">
  A graph of your LaTeX paper, kept next to the paper.<br>
  Every section, paragraph, figure and reference becomes a linked note that you can flag, connect and annotate,<br>
  and that stays attached while the paper changes on Overleaf.
</p>

<p align="center">
  <img src="docs/img/map.png" alt="The Map view: sections, paragraphs and figures of a paper with their links" width="92%">
</p>

## What it does

PaperGraph reads a paper from its Overleaf git repository and never writes to it. From each version it builds:

- **A graph.** Sections, paragraphs, figures and tables are nodes; `\ref`, SI mentions and your own links are edges.
- **An Obsidian vault.** One note per node, so the vault's graph is the paper's graph. Your notes in it survive every sync.
- **A web app** to work on the paper's structure, with four views:

| View | What you see |
|---|---|
| **Map** | The paper in reading order, or as a graph of sections, paragraphs, figures and shared references |
| **Balance** | Words per section, paragraph by paragraph, and which section uses which figure |
| **References** | Every `.bib` entry and the sentences that cite it; from Zotero its abstract, your highlights and notes, and the PDF opened in the app |
| **Vault** | The Obsidian vault, readable and editable in the browser |

<p align="center">
  <img src="docs/img/references.png" alt="The References view" width="49%">
  <img src="docs/img/vault.png" alt="The Vault view" width="49%">
</p>

It also checks the source on every sync: unbalanced braces, citation keys outside `\cite`, paragraphs that stop
mid-sentence, unreferenced figures, unlabelled or empty sections, word budgets, and every `\todo`.

The screenshots show `examples/demo`, a made-up paper.

## Try it

```bash
micromamba create -y -n papergraph -f environment.yml
micromamba run -n papergraph pip install -e .
scripts/demo.sh            # builds a throwaway repository from examples/demo and serves it
```

Then open <http://127.0.0.1:8791>.

## Use it on a paper

1. Add the paper to `config.toml`. `source_clone` is a local clone of the Overleaf project; PaperGraph only reads
   its remote URL and keeps its own mirror under `state/`.
2. Sync and serve:

```bash
papergraph sync --paper KEY      # read Overleaf, update the graph and the vault
papergraph serve KEY             # the web app on 127.0.0.1:8770
papergraph check KEY             # consistency check and open findings
```

Other commands: `todos`, `search`, `show FILE:LINE`, `dismiss FINGERPRINT`.

The app binds to `127.0.0.1`. Reach it from another machine with an SSH tunnel or a private network such as
Tailscale; `scripts/papergraph-app.sh` keeps both the app and a userspace Tailscale running.

The vaults live in one folder on the server (`vaults_root` in `config.toml`). To open them in Obsidian on another
machine, mount that folder there: `scripts/mount-vaults.sh USER@HOST` (add `--auto` to mount at every login).

## Working in the app

| Do this | With |
|---|---|
| Flag an item (key point, weak, unclear, needs citation, cut, move, done) | `1`–`7`, `0` clears |
| Link two items and say why | `L`, or shift-click the second item |
| Write a note on a section, paragraph or figure | the panel on the right |
| Jump to anything | `Ctrl K` |
| Move through paragraphs | `j` / `k` |
| Switch view | `m` `b` `r` `v`; `g` switches the Map between ordered and graph |
| Hide or show the details panel | `i` |
| Filter the current view | `/` |

Flags, links and notes are stored as commands in an append-only log, written into the vault, and kept attached to
the same paragraph when its text is edited or moved.

## How it fits together

```mermaid
flowchart LR
    O[Overleaf git] -- fetch --> M[own mirror]
    M -- parse at a commit --> S[(SQLite: units, sentences, events)]
    S -- render --> V[Obsidian vault]
    S -- JSON --> A[web app]
    A -- flags, links, notes --> C[command layer]
    V -- your note edits --> C
    C --> S
    Z[(Zotero + ZotPilot index)] -. read only .-> A
```

- **Ids are stable.** A paragraph keeps its id across typo fixes and moves, so marks and notes follow it.
- **One write path.** Every change is a command; the vault and the app are projections of the database.
- **Nothing leaves the machine.** No LLM is called in this version. Zotero and the ZotPilot index are opened read-only.
- **The vault shows at most the first eight words of a paragraph.** Full text is shown by the app, from the database.

## Layout

| Path | Holds |
|---|---|
| `src/papergraph/` | parser, store, lint, vault writer, server |
| `frontend/` | the React app (Vite); its build is committed in `src/papergraph/web/` |
| `examples/demo/` | a made-up paper for the demo and the screenshots |
| `state/` | mirrors, databases, caches (git-ignored) |
| `docs/superpowers/` | the design spec and the phase 1 plan |

## Development

```bash
micromamba run -n papergraph pytest -q            # 190+ tests on synthetic papers
cd frontend && npm install && npm run build        # rebuild the app into src/papergraph/web/
```

## Status

Phase 1 of the [design](docs/superpowers/specs/2026-12-02-papergraph-design.md) is done, plus the web app.
Not built yet: atomic ideas inside paragraphs (needs an LLM), suggesting changes back into Overleaf, and applying
them live. There is no scheduled sync; run `papergraph sync` yourself or add it to cron.
