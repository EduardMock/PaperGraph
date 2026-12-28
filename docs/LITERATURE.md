# Literature review notes

A review note is a Markdown file that says what other papers did, and what the reviewer had in hand when they wrote it. PaperGraph
checks the note, stores it, shows it in the vault and gives the claims out again. A claim is never a passage of the paper, and
its source level stands in front of it wherever it is given out.

```bash
papergraph ingest my-paper ~/review --check        # say what is wrong, store nothing
papergraph ingest my-paper ~/review                # a file, or all review notes directly in a folder
papergraph literature my-paper                     # what is known of each cited paper, and which nobody has read
papergraph literature my-paper --key kim2020 --find "number of clusters"
papergraph literature my-paper --findings          # input of the positioning table
papergraph ingest my-paper ~/review --remove       # the way back
```

## The form

````markdown
---
type: literature-review
---
# Clusters: what others did

Free text before the first entry is not read.

## Paper: Kim 2020
- doi: 10.1000/kim.2020
- key: kim2020
- title: Density-based clustering of trajectories
- authors: J. Kim
- year: 2020
- journal: J. Chem. Phys.
- checked: Crossref, 2026-12-27
- scope: water, 298 K
- remark: A note of the reviewer. It is no statement of the paper.

### Claim 1
- statement: The clusters come from the density of the frames,
  and no number of clusters is given.
- source: full text
- about: method
- quote: the number of clusters follows from the density
- page: 4

### Claim 2
- statement: The populations are scaled by 1.2.
- source: secondary
- via: Fisher 1936
- about: adjustment
- scope: water, 320 K

## Finding 1
- kind: novelty
- statement: No paper clusters peptides without a scale factor.
- rests on: kim2020#2

## Notes

Free text. It is stored with the file and given out nowhere.
````

| Part | Needed | Can stand there |
|---|---|---|
| `## Paper: <name>` | `title`, and `doi` or `key` | `authors`, `year`, `journal`, `checked`, `scope` (holds for all its claims), `remark` |
| `### Claim <n>` | `statement`, `source`, and a `scope` here or at the paper | `about`, `quote`, `page`, `via` (the paper that reports it) |
| `## Finding <n>` | `kind`, `statement`, `rests on` | `remark` |
| `## Notes` | | free text, `###` headings too |

- One field per line, `- name: value`. A longer value goes on in the next line, with spaces in front.
- One entry per paper and file. Two files can have the same paper. Its claims then stand together, each with its own origin.
- An entry without claims says only that the paper exists. It counts as not read.

| `source` | The reviewer had | Shown as |
|---|---|---|
| `full text` | the whole paper | full text |
| `full text in part` | some pages, a scan, or an extract by a tool | FULL TEXT IN PART |
| `abstract only` | the abstract | ABSTRACT ONLY |
| `secondary` | another paper that reports it | SECONDARY SOURCE |

| Field | Values |
|---|---|
| `about` | `method`, `result`, `adjustment` (what was scaled or tuned), `mismatch` (the reason given for a deviation) |
| `kind` | `pattern`, `reason`, `known` (do not claim it as new), `gap`, `novelty` |
| `rests on` | keys or DOIs with commas between them. `#2` behind one names claim 2. `all` stands for every entry of the file |

The papers that a `novelty` finding names one by one are the "closest papers" of `--findings`.

## What is refused

All files of a call are taken or none. Each problem is given with its file and line.

- A key that is neither in the `.bib` nor in Zotero. A DOI that is not the one of its key. A text that is no DOI.
- A claim without statement, source level or scope. A level, `about` or `kind` that is not in the tables.
- A quote of more than 40 words.
- A finding that names an entry or a claim that does not exist.
- The same paper twice in one file, a number used twice, an unknown field or heading, a text that belongs to no field.

A Markdown file of a folder without `type: literature-review` is left out, and the command says so.

## What happens to a note

- **Again.** An unchanged file changes nothing. A changed file replaces its stored version. A file that is gone from the folder stays
  stored, and the command names it. `--remove` takes it out.
- **Origin.** Each claim and finding keeps its file, entry and line. A file is known by its path. When it moves, take the old path
  out with `--remove` first.
- **Key found later.** An entry with a DOI alone gets its key when the `.bib` has that DOI. The next sync does this.
- **Vault.** `wiki/literature/<key>.md` for each reviewed paper (`doi-....md` without a key), and `wiki/literature/findings.md`. Your
  text below the marker line stays, also when the key changes. A cited paper without a review entry gets no note.
- **Not read.** `literature` lists the cited keys with neither a claim nor an indexed full text, and those where nobody had the whole text.

## Turn a free review into the form

By hand or with an agent. No command does it, because free notes differ and a wrong source level is worse than none.

1. Copy the file. Put the three property lines at its top. Work on the copy.
2. Turn each bibliographic record into a `## Paper` entry. Copy the DOI and do not type it.
3. Turn each statement of the paper into one claim. Use this table for the labels of the free note.
4. Turn each pattern, gap and novelty statement into a finding, and name the entries it rests on.
5. Move the rest below `## Notes`. Run `papergraph ingest <paper> <file> --check` until it says `ok`.
6. Compare each quote with the free note word for word.

| Free note | Form |
|---|---|
| System, conditions | `scope` |
| Method, "how they got it" | claim, `about: method` |
| Agreement, result | claim, `about: result` |
| Adjustment, scaling | claim, `about: adjustment` |
| Reason for the mismatch | claim, `about: mismatch` |
| "full text (arXiv)", "accepted version" | `source: full text`, and the version in the `remark` |
| "in part", "scanned", "via web extraction" | `source: full text in part` |
| "metadata only", "record only" | an entry without claims |
| "my inference", "not stated in what I could read" | `remark`, never a claim |
