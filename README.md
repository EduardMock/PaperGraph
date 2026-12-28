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

PaperGraph reads a LaTeX paper from its git repository (Overleaf offers one for every project) and turns it into a graph of
linked notes with stable ids. You read, mark and rewrite the paper in these notes, in the web app, on the command line or
with a writing agent. `papergraph build` checks the rewritten paragraphs and commits them to a repository on your own
machine, never to another host.

From each version of the paper it builds:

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
| Python 3.12 or newer | runs PaperGraph. Two packages are installed with it: `pylatexenc` and `rapidfuzz` | yes |
| The paper as a git repository | for Overleaf: *Menu → Integrations → Git*, then `git clone` it once with a git token | yes |
| A folder for the vaults | one Obsidian vault per paper is created in it | yes |
| Obsidian | to open the vault; the app's Vault view works without it | no |
| `pdftocairo` (poppler) | shows PDF figures as images in the app | no |
| Zotero with Better BibTeX | abstracts, highlights and PDFs of cited papers | no |
| ZotPilot index | search inside cited papers | no |
| `pdftotext` (poppler) | builds a style corpus from PDF files | no |
| `claude-obsidian` plugin | search inside the vault and `corpus find --like`. `CLAUDE_OBSIDIAN` names its folder | no |
| Node.js 18 or 20+ | only to change the web app. A built copy is included | no |

## Install

```bash
git clone https://github.com/EduardMock/PaperGraph && cd PaperGraph
python3.12 -m venv .venv && . .venv/bin/activate
pip install -e .                 # or: pip install -e ".[mcp]" with the server for writing agents
papergraph --help
```

With conda or micromamba: `micromamba create -n papergraph -f environment.yml`, activate it, then `pip install -e .`.

## Five minutes with the demo paper

`examples/demo` is a made-up paper about sorting seeds. The outputs below are real and shortened. Ids of commits and edits
can differ.

1. **Sync and look.** The script makes a throwaway repository of the demo paper, reads it and starts the app.

   ```bash
   PAPERGRAPH_DEMO_DIR=~/papergraph-demo scripts/demo.sh
   ```
   ```
   SeedSort 663c911 changed=yes written=41 findings_open=7
   demo files: /home/you/papergraph-demo
   papergraph: serving SeedSort on http://127.0.0.1:8791  (Ctrl-C to stop)
   ```

   Open the app at <http://127.0.0.1:8791>. In Obsidian, choose *Open folder as vault* and
   `~/papergraph-demo/vaults/PaperGraph-SeedSort`, and start with `wiki/index.md`.

2. **Find a paragraph.** Use a second terminal for the rest.

   ```bash
   cd ~/papergraph-demo && export PAPERGRAPH_CONFIG=$PWD/config.toml
   papergraph map SeedSort --section Clustering
   ```
   ```
   ### Clustering  [u0013]
   - P u0014 main.tex:38-38 (26 w) The descriptors are clustered with a density-based method,…
       cites marchetti2020
   ```

3. **Say what the paragraph has to say.** Bullets are the content. You accept exactly the version that you have read.

   ```bash
   printf '%s\n' '- The method is density-based, so nobody has to give the number of species \cite{marchetti2020}.' \
     '- Seeds in sparse regions stay unassigned.' > bullets.md
   papergraph bullets SeedSort u0014 --file bullets.md
   papergraph bullets SeedSort u0014 --show
   ```
   ```
   base d1cc4b8db765a54c16bb4655e50d4b1679d347515f586af2e8d2bf4fb0dd3b68
   - The method is density-based, so nobody has to give the number of species \cite{marchetti2020}.
   - Seeds in sparse regions stay unassigned.
   ```
   ```bash
   papergraph bullets SeedSort u0014 --accept --base d1cc4b8db765a54c16bb4655e50d4b1679d347515f586af2e8d2bf4fb0dd3b68
   papergraph state SeedSort --unit u0014
   ```
   ```
   u0014 rendering missing, bullets accepted: yes (version 1), may be replaced: yes
   ```

4. **Get the context.** `papergraph context SeedSort u0014 --for-writer` prints what a writer needs: the bullets, the relations
   that they state, the neighbours and the citation keys. The present wording is not in it.

   ```
   # Writer pack: u0014 in Method > Clustering
   ## Bullets: the only content (accepted, base d1cc4b8d…)
   1. The method is density-based, so nobody has to give the number of species \cite{marchetti2020}.
   2. Seeds in sparse regions stay unassigned.
   ## Relations that the bullets state (cue words, no others may be written)
   - bullet 1: consequence ('so')
   ```

5. **Edit and build.** You can also edit the text block of the note in Obsidian. Then the `edit` command is not needed.

   ```bash
   echo 'A density-based method clusters the descriptors, so nobody has to give the number of species \cite{marchetti2020}. Seeds in sparse regions stay unassigned.' > new.tex
   papergraph edit SeedSort u0014 --file new.tex
   papergraph build SeedSort --dry-run        # shows the diff, commits nothing
   papergraph build SeedSort
   ```
   ```
   e0001 u0014 has no review record: once built, the text is protected like one of the author
   e0001 u0014 edit gates: ok
   re-parse: ok, the same sections, floats, labels and blocks
   identity: ok, every unit keeps its id
   lint: ok, no new finding
   latex: skipped, no build_cmd is set
   confined diff: ok, 1 files, only the edited units
   committed 40808d2 with 1 units
   ```

6. **Take it back.**

   ```bash
   papergraph build SeedSort --undo
   ```
   ```
   reverted 40808d2 with d2027ca
   ```

Delete `~/papergraph-demo` when you are done.

## Use it on your paper

1. **Clone the paper once**, anywhere. PaperGraph only reads this clone's remote URL and keeps its own mirror. Your
   clone and Overleaf are not written to.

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

An equation is a unit when it carries a `\label`. It has a note in `wiki/equations/` with its LaTeX and the paragraphs that
refer to it. It is changed through its paragraph.

## Commands

`KEY` is the short name of the paper, `UNIT` an id such as `u0014`. Every command takes `--config`. Without it,
`$PAPERGRAPH_CONFIG` or `./config.toml` is used. `papergraph COMMAND --help` lists all options.

| Command | Does | Way back |
|---|---|---|
| `sync --paper KEY` | reads the newest version, updates graph, findings and vault, takes in your edits of the notes | not needed |
| `serve KEY` | the web app | changes nothing by itself |
| `check KEY` | consistency of the store, open findings | changes nothing |
| `map KEY [--section REGEX]` | all units in reading order, what each points to and what points to it | changes nothing |
| `unit KEY UNIT` | one unit: text with its base, place, links, bullets, open edit | changes nothing |
| `context KEY UNIT [--for-writer]` | what is needed to revise a paragraph, or to write it from its bullets | changes nothing |
| `refs KEY [--key CITEKEY]` | keys cited together, across sections or once. For one key, every sentence that cites it | changes nothing |
| `search KEY TEXT`, `show KEY FILE:LINE`, `todos KEY` | full-text search, the unit at a line, all todos | changes nothing |
| `literature KEY [--key K] [--section REGEX] [--findings]` | what is known of the cited papers: Zotero item, index, claims of review notes with their source level. Lists the keys that nobody has read | changes nothing |
| `ingest KEY PATH [--check]` | takes in literature review notes ([form](docs/LITERATURE.md)) | `ingest KEY PATH --remove` |
| `changes KEY [--since SHA] [--last N]` | what each version changed, and your commands in between | changes nothing |
| `state KEY [--unit U] [--style S]` | is the prose of each paragraph missing, current, stale or changed by you, and may it be replaced | changes nothing |
| `phrases KEY [UNIT]` | how the sentences are built, next to a style | changes nothing |
| `corpus find [--part P] [--move M] [--like TEXT]` | published paragraphs as samples of the build | changes nothing |
| `corpus build --style S --papers DIR --out DIR` | makes a style corpus from reference papers | delete the folder |
| `bullets KEY UNIT --file F`, `--from-text` | sets the draft bullets of a unit. `--show` prints them, and their base on stderr | set the earlier text |
| `bullets KEY UNIT --accept --base DIGEST` | you accept the bullets that you have read. Refused when they changed since | none: changed bullets need a new acceptance |
| `edit KEY UNIT --file F [--base HASH] [--record F]` | proposes a new text without the vault | `edit` with the text of the paper |
| `edits KEY` | open edits, and the last refused ones | changes nothing |
| `build KEY [--only UNIT,...] [--dry-run]` | checks the open edits and commits them on the local branch | `build KEY --undo` |
| `prepare KEY [--report-only]` | gives each marked paragraph of a bullet draft its own block | `prepare KEY --undo` |
| `dismiss KEY FINGERPRINT --reason TEXT` | hides a finding for good | none |
| `mcp` | the server for a writing agent | see the tools |

`map`, `unit`, `context`, `refs`, `literature`, `state`, `phrases`, `changes` and `corpus find` print JSON with `--json`.

## Rewrite the paper from the vault

A paragraph note holds the raw LaTeX of its paragraph. Edit it there, and PaperGraph writes the change back as one commit
on a local branch. It never pushes to another host: sending the branch to Overleaf stays your step.

1. **Set up a local hub and a work clone**, and point PaperGraph at them:

   ```bash
   git clone --bare ~/papers/my-paper ~/papers/my-paper-hub.git
   git clone ~/papers/my-paper-hub.git ~/papers/my-paper-work
   ```

   In `config.toml`, set `source_clone` and `work_clone` to `~/papers/my-paper-work` (as absolute paths), and `build_cmd`
   to the command that builds the PDF. Without `build_cmd`, the LaTeX check is skipped.

2. **Edit** the block under `## Text` in a note of `wiki/paragraphs/`, between its two marker lines. Draft bullets go under
   `## Draft bullets`. Below `## Notes`, these lines have a meaning:

   | Line | Effect |
   |---|---|
   | `link:: [[u0012]] same method` | links this unit to that note, with the reason |
   | `allow:: anchors` | the next build may change citations, references, equations and macros of this unit |

3. **Build:**

   ```bash
   papergraph build my-paper --dry-run    # the diff and the edit checks. It reads the vault, and commits nothing
   papergraph build my-paper              # check, commit, push to the local hub, sync
   papergraph build my-paper --undo       # revert the last build
   ```

An edit is refused when it drops or adds a citation, reference, label, equation or macro of the paper, breaks braces or
environments, or would split the paragraph. An edit that does not come from the vault is also refused when `state` says that
the text may not be replaced: your own wording, and bullets that you have not accepted, are safe from an agent. A
paragraph that never had bullets has no such protection. The whole build stops, and changes nothing, when another part of the paper
would change, a new lint finding appears or LaTeX fails. If the source changed after you started, the edit becomes a
conflict and the note shows both texts. `wiki/reports/roundtrip.md` lists what is open,
`wiki/reports/changes.md` what changed, `wiki/reports/renderings.md` which prose no longer fits its bullets.

**Section sheets** are your own notes in `wiki/sheets/`, for example `wiki/sheets/pond-colours.md` with the property
`section: sec:pond-colours`. PaperGraph links them from the note of the section and never writes, moves or deletes them.
A bullet that ends with `% src: N3, F1b` depends only on these entries of the sheet.

**State.** `papergraph state` compares each paragraph with its accepted bullets, with the captions, equations and number macros
that it points to, and with its section sheet. The text is `missing`, `current`, `stale` or `manual` (changed by you).

**Bullet drafts.** A draft can hold one long `itemize` with a comment line `% --- paragraph ---` before each group of bullets.
`papergraph prepare` splits it, so that each paragraph becomes a unit. It changes the files of the work clone. You commit and
push them to the local hub, then run `sync` and `prepare` again.

Rules, tables and ways back in full: [ROUNDTRIP.md](docs/ROUNDTRIP.md).

## Work with a writing agent

```bash
pip install -e ".[mcp]"
papergraph mcp --config /path/to/config.toml      # speaks MCP on stdin and stdout
```

Register this command as an MCP server of the agent. The agent gets the same answers and the same refusals as you on the
command line: `state`, `writer` (the context without the present wording), `phrases`, `corpus_find`, `bullets`, `edit`,
`build` and the questions to the graph. It cannot replace or withdraw an edit that you made in the vault, and it cannot push to
another host.

A text that an agent wrote from accepted bullets should carry a **review record** (`edit --record`). Then PaperGraph knows
what it was made from, and says when it is out of date. A text without a record counts as your own after the build.

## Search the vault

The generated notes are below `wiki/`, with the properties and links that the `claude-obsidian` plugin needs. Start with
`wiki/hot.md` (what is open now) and `wiki/index.md`. Your own notes stay in `notes/`. An older vault, with the note
folders at the top, moves there on its next sync in one commit, and your edits and notes come along.

Set `index_cmd` ([config.example.toml](config.example.toml)) to refresh the search index after each sync or build that
changed the vault. A failed index run is a warning, `wiki/hot.md` says so, and the next sync repeats it. `vaults_root` has to
be a real path, without symbolic links. Details: [ROUNDTRIP.md](docs/ROUNDTRIP.md).

## Phrases

The commands `corpus`, `phrases` and `context --for-writer` help you and a writing agent with the wording. They count words and forms. They call no model, they judge no
science and they change no text.

```bash
papergraph corpus build --style my-style --papers ~/papers/reference --out ~/style-corpus/my-style
papergraph phrases my-paper                          # all paragraphs, largest deviation first
papergraph context my-paper u0012 --for-writer --exclude-paper smith_2031
```

- Set `style_corpus` in `config.toml` to the corpus folder. Then no command needs `--corpus`, and each sync writes
  `wiki/reports/phrases.md`.
- The corpus holds published text. It stays on your machine, and `corpus build` refuses a folder inside a git repository.
- A sample shows how a paragraph is built. Do not reuse its wording.
- When you rewrite a paper that is in the corpus, leave it out with `--exclude-paper`.
- `corpus build` reads PDF files with `pdftotext`. `--like` needs the `claude-obsidian` plugin: set `CLAUDE_OBSIDIAN` to its folder.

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
    S -- papergraph build --> W[local work clone and hub]
    S -- JSON --> A[web app]
    A -- flags, links, notes --> C[command layer]
    V -- your notes and text edits --> C
    C --> S
    Z[(Zotero, ZotPilot)] -. read only .-> A
```

- **Ids are stable.** A paragraph keeps its id across typo fixes and moves, so marks and notes follow it.
- **One write path.** Every change is a command; the vault and the app are projections of the database.
- **Nothing leaves the machine.** No LLM is called. Zotero and the ZotPilot index are opened read-only.
- **Paper text in the vault.** A paragraph note holds the raw text of its paragraph, so keep the vault as private as the
  paper.

## Limits

- One user on one machine. The app has no login: it binds to `127.0.0.1`, and everyone who reaches the port can write notes.
- Only paragraphs and the abstract can be edited. Captions, equations, headings and floats are read. Paragraphs cannot be
  moved, split or merged, except by `prepare`.
- A build ends in a local repository. Sending the branch to Overleaf is your step.
- Without `build_cmd`, LaTeX is not run and the build says so.
- Tables are parsed, but a changed cell does not make a paragraph stale. The same holds for figure files and for macros of
  local packages.
- Titles, authors and list items are not units of their own.
- The counts of `phrases` are regular expressions for English. They say nothing about the science.
- Windows is not supported.

## Repository layout

| Path | Holds |
|---|---|
| `src/papergraph/` | parser, store, lint, state, build, vault writer, web server, agent server |
| `frontend/` | the React app (Vite); its build is committed in `src/papergraph/web/` |
| `examples/demo/` | a made-up paper for the demo and the screenshots |
| `scripts/` | demo, app watchdog, vault mount, fixture export |
| `docs/` | [DESIGN.md](docs/DESIGN.md), [ROUNDTRIP.md](docs/ROUNDTRIP.md), [LITERATURE.md](docs/LITERATURE.md), [ROADMAP.md](docs/ROADMAP.md), screenshots |
| `config.example.toml` | the configuration template; your `config.toml` is git-ignored |
| `state/`, `logs/`, `local/` | mirrors, databases, caches, local settings (all git-ignored) |

## Development

```bash
pip install -e ".[test]" && python -m pytest -q      # about ten minutes, on synthetic papers
cd frontend && npm install && npm run build          # rebuild the app into src/papergraph/web/
```

To check a real paper without committing it: `python scripts/export_fixture.py KEY` exports its tree into the
git-ignored `state/fixtures/`.

## Status

Version 0.3.0 ([changes](CHANGELOG.md)). Done: reading, viewer, annotations, read-only literature, the round trip with the state of
the prose, phrases and the agent server. Planned: see the [roadmap](docs/ROADMAP.md).

## Licence

MIT, see [LICENSE](LICENSE). The built web app contains third-party JavaScript and fonts.
Their licences are in [THIRD_PARTY.md](THIRD_PARTY.md).
