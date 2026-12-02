# PaperGraph

Keeps a graph of a LaTeX paper in an Obsidian vault. Phase 1 is read-only toward the paper: it mirrors the
Overleaf git remote, parses the sources at the branch head into sections, paragraphs, sentences, floats,
refs and todos, lints them, stores everything in SQLite, and writes one generated note per section and
figure plus reports (todos, dormant todos, words, check) into the vault. It never pushes and never edits
the manuscript. Text you write under `## Notes` in a vault note is kept across syncs.

## Setup

```sh
micromamba create -y -n papergraph -f environment.yml
micromamba run -n papergraph pip install -e .
```

Papers are declared in `config.toml` (one `[[paper]]` block each). The mirror takes its remote URL from the
paper's `source_clone`; that clone is only ever read with `git config --get remote.origin.url`.

## Commands

Run from the repo root (or pass `--config PATH`, or set `PAPERGRAPH_CONFIG`).

```sh
papergraph sync --paper MyPaper          # fetch, snapshot, lint, write the vault (--force, --no-fetch)
papergraph todos MyPaper                 # live, dormant and plain todos with file:line
papergraph search MyPaper "clustering"   # full-text search over the current snapshot
papergraph show MyPaper main.tex:348     # unit and sentence ids covering a line
papergraph dismiss MyPaper <fp> --reason "intended"   # dismiss a finding by fingerprint
papergraph check MyPaper                 # invariants + open findings, no sync (--strict fails on errors)
```

`sync` prints `KEY SHA changed=yes|no written=N findings_open=N`; a second sync with no new commit writes 0
files. `check` prints one `<rule> <file>:<line> <message>` line per open finding and exits 1 only on an
invariant violation.

## Where things live

- `state/` (git-ignored, next to `config.toml`): `<KEY>.sqlite` (graph, findings, events, sync runs),
  `clones/<overleaf_id>.git` (bare mirror; the token sits in `config.remote`, mode 600),
  `vault-git/<KEY>.git` (history of the vault, kept outside it), `<KEY>.lock`, `fixtures/` (acceptance exports).
- Vault: `<vaults_root>/PaperGraph-<KEY>/`, e.g. `/path/to/obsidian/PaperGraph-MyPaper/`.
- Logs: each run is recorded in the `sync_runs` table; errors go to stderr. `logs/` is reserved (git-ignored).

There is no cron entry yet: run `papergraph sync` by hand.

## Tests

```sh
micromamba run -n papergraph pytest -q                 # unit tests (synthetic fixture only)
micromamba run -n papergraph python scripts/export_fixture.py MyPaper <sha>
micromamba run -n papergraph pytest -m acceptance -v   # real paper; skips without the export
```

`export_fixture.py` fetches through the mirror and exports the tree into `state/fixtures/<KEY>/<sha>/`; the
acceptance tests copy it into a throwaway git remote under a temp dir and never touch the real vault.

## Viewer

`papergraph serve KEY` (default port 8770, bound to 127.0.0.1) serves the interactive page; `scripts/papergraph-app.sh`
keeps it and Tailscale running. Three views: **Map** (sections, paragraphs, figures and their links), **Balance**
(words per section, and which section uses which figure) and **References** (every entry of `references.bib` with
where it is cited, its Zotero item and, when the PDF is in the ZotPilot index, a passage search).

From the page you can write notes on sections and figures, flag any item (keys `1`–`7`), and link two items
(`L` or shift-click). All of it goes through the command layer into SQLite and the vault (`reports/marks.md`).
`--read-only` turns editing off. Zotero and the ZotPilot index are only read; set `zotero_dir` and
`zotpilot_chroma` in `config.toml`.
