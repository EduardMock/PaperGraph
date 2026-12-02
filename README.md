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

PaperGraph reads a paper from its git repository (Overleaf offers one for every project) and never writes to it.
From each version it builds:

- **A graph.** Sections, paragraphs, figures and tables are nodes; `\ref`, SI mentions, shared references and your
  own links are edges.
- **An Obsidian vault.** One note per node, so the vault's graph is the paper's graph. Your notes survive every sync.
- **A check of the source.** Unbalanced braces, citation keys outside `\cite`, unknown keys and labels, paragraphs that
  stop mid-sentence, unreferenced figures, unlabelled or empty sections, word budgets, and every `\todo`.
- **A web app** with four views:

| View | What you see |
|---|---|
| **Map** | The paper in reading order, or as a graph of sections, paragraphs, figures and shared references |
| **Balance** | Words per section, paragraph by paragraph, and which section uses which figure |
| **References** | Every `.bib` entry and the sentences that cite it; with Zotero, its abstract, your highlights and the PDF |
| **Vault** | The Obsidian vault, readable and editable in the browser |

<p align="center">
  <img src="docs/img/references.png" alt="The References view" width="49%">
  <img src="docs/img/vault.png" alt="The Vault view" width="49%">
</p>

The screenshots show `examples/demo`, a made-up paper that ships with the repository.

## What you need

| Need | Why | Required |
|---|---|---|
| Linux or macOS with `git` | PaperGraph mirrors the paper's git repository | yes |
| Python 3.12 (conda, mamba or micromamba) | runs PaperGraph; `environment.yml` lists the packages | yes |
| The paper as a git repository | for Overleaf: *Menu → Integrations → Git*, then `git clone` it once with a git token | yes |
| A folder for the vaults | one Obsidian vault per paper is created in it | yes |
| Obsidian | to open the vault; the app's Vault view works without it | no |
| `pdftocairo` (poppler) | shows PDF figures as images in the app | no |
| Zotero with Better BibTeX | abstracts, highlights and PDFs of cited papers | no |
| ZotPilot index | search inside cited papers | no |
| Node.js 18+ | only to change the web app; a built copy is included | no |

## Try it on the demo paper

```bash
git clone <this repository> PaperGraph && cd PaperGraph
micromamba create -y -n papergraph -f environment.yml      # or: conda env create -f environment.yml
micromamba run -n papergraph pip install -e .
PAPERGRAPH_RUN="micromamba run -n papergraph" scripts/demo.sh
```

Open <http://127.0.0.1:8791>. The demo builds a throwaway git repository from `examples/demo` in a temporary folder.

## Use it on your paper

1. **Clone the paper once**, anywhere. PaperGraph only reads this clone's remote URL and keeps its own mirror, so your
   clone and Overleaf are never written to.

   ```bash
   git clone https://git.overleaf.com/<project-id> ~/papers/my-paper
   ```

2. **Configure.** Copy the example and fill in one `[[paper]]` block per paper:

   ```bash
   cp config.example.toml config.toml
   ```

   | Key | Meaning |
   |---|---|
   | `vaults_root` | folder that receives the vaults, `<vaults_root>/PaperGraph-<key>` |
   | `key` | short name of the paper, used in commands and in the vault's name |
   | `overleaf_id` | names the mirror; for Overleaf, the id in the project URL |
   | `source_clone` | the clone from step 1 |
   | `branch`, `main`, `si` | branch to follow, main `.tex` file, optional supporting-information file |
   | `word_targets` | optional word limits per section, by section slug |
   | `zotero_dir`, `zotero_attachments`, `zotpilot_chroma` | optional, read-only literature sources |

3. **Sync and look:**

   ```bash
   papergraph sync --paper my-paper     # read the newest version, update graph, vault and checks
   papergraph check my-paper            # consistency check and open findings
   papergraph serve my-paper            # the app on http://127.0.0.1:8770
   ```

   Run `sync` after you edit on Overleaf, or from cron (for example every 15 minutes).

4. **Open the vault in Obsidian** once: *Open folder as vault* → `<vaults_root>/PaperGraph-my-paper`.

Other commands: `todos`, `search`, `show FILE:LINE`, `dismiss FINGERPRINT`. Every command takes `--config`;
without it, `./config.toml` or `$PAPERGRAPH_CONFIG` is used.

## Working from another machine

The app binds to `127.0.0.1`. To use it elsewhere:

- **SSH tunnel:** `ssh -N -L 8770:127.0.0.1:8770 server`, then open <http://localhost:8770>.
- **Tailscale:** `scripts/papergraph-app.sh` keeps the app and, optionally, a userspace `tailscaled` running;
  settings go in `local/app.env` (see the script's header).
- **Obsidian on another machine:** mount the vault folder with `scripts/mount-vaults.sh user@server:/path/to/vaults`
  (add `--auto` to mount at every login).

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

Flags, links and notes are stored as commands in an append-only log, written into the vault, and stay attached to the
same paragraph when its text is edited or moved.

## How it fits together

```mermaid
flowchart LR
    O[paper's git repository] -- fetch --> M[own mirror]
    M -- parse at a commit --> S[(SQLite: units, sentences, events)]
    S -- render --> V[Obsidian vault]
    S -- JSON --> A[web app]
    A -- flags, links, notes --> C[command layer]
    V -- your note edits --> C
    C --> S
    Z[(Zotero, ZotPilot)] -. read only .-> A
```

- **Ids are stable.** A paragraph keeps its id across typo fixes and moves, so marks and notes follow it.
- **One write path.** Every change is a command; the vault and the app are projections of the database.
- **Nothing leaves the machine.** No LLM is called. Zotero and the ZotPilot index are opened read-only.
- **Little paper text in the vault.** A paragraph note shows its first eight words; the app shows the full text.

## Repository layout

| Path | Holds |
|---|---|
| `src/papergraph/` | parser, store, lint, vault writer, server |
| `frontend/` | the React app (Vite); its build is committed in `src/papergraph/web/` |
| `examples/demo/` | a made-up paper for the demo and the screenshots |
| `scripts/` | demo, app watchdog, vault mount, fixture export |
| `docs/` | [DESIGN.md](docs/DESIGN.md), [ROADMAP.md](docs/ROADMAP.md), screenshots |
| `config.example.toml` | the configuration template; your `config.toml` is git-ignored |
| `state/`, `logs/`, `local/` | mirrors, databases, caches, local settings (all git-ignored) |

## Development

```bash
micromamba run -n papergraph pytest -q            # tests on synthetic papers
cd frontend && npm install && npm run build        # rebuild the app into src/papergraph/web/
```

To check a real paper without committing it: `python scripts/export_fixture.py KEY` exports its tree into the
git-ignored `state/fixtures/`.

## Status

Phases 1 to 4 of the [roadmap](docs/ROADMAP.md) are done: core, viewer, annotations and read-only literature.
Planned next: atomic ideas inside paragraphs (needs an LLM), suggesting changes back into Overleaf and applying
them, and dedicated tools for investigating a paper (claim support, term tracking, consistency, insights) and for
drafting it (outlines from the graph, drafts from notes, abstract and conclusion builders, reviewer responses).
