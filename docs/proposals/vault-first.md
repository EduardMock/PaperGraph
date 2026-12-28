# Proposal: the vault builds the paper

Status: proposal. Nothing here is built. It is tried first as plain files handed to a writer
(rule "A writing feature needs a measured gain" in `CLAUDE.md`).

## Aim

Today the vault is generated from the paper. The aim is the other direction: the argument of the paper is assembled in
the vault from notes that rest on each other, and the paragraphs are rendered from it last. A complex argument then exists
as a chain of notes before it exists as prose, so each step can be opened, checked and reopened.

## Flow

```mermaid
flowchart LR
  Z["1 Sources<br/>Zotero items"] --> L["2 Literature claims"]
  P["Project files<br/>runs, tables, figures"] --> R["3 Investigation records"]
  L --> A["4 Arguments"]
  R --> A
  A --> A
  A --> S["5 Stories"]
  S --> B["6 Sheet and bullets"]
  B --> T["7 Paragraphs"]
  T -->|build| X[".tex"]
  X -.->|prepare, map: an existing paper| T
```

## Notes of the new layers

Every note has an id, a layer, a state and a list `rests_on` of ids with the hash each one had when the note was written.

| Layer | Fields besides `rests_on` | Body |
|---|---|---|
| 3 Investigation record | quantity, value with unit, conditions, validity range, origin (script, run, table cell or figure panel) | one sentence that states the result, no interpretation |
| 4 Argument | claim, kind (finding, comparison, mechanism, limit, method), `qualified_by`, `challenged_by`, limit, open test | the inference in two to five sentences: why the inputs together carry the claim |
| 5 Story | reader, paper type, the question, ordered list of arguments, list of arguments left out with the reason | one paragraph: what the reader knows at the end |

An argument may rest on other arguments. The graph of `rests_on` has no cycle.

## What the store answers

| Command | Answer |
|---|---|
| `chain <id>` | the notes below a claim down to the sources, in order, with the weakest link: a qualified premise, a record outside its validity range, a literature claim of low source level |
| `stale` | notes whose `rests_on` hashes no longer match, with the changed input |
| `lint` | orphans, arguments without a source below them, a story that uses a challenged argument without naming the challenge, a bullet without an argument, a cycle |
| `index`, `log` | regenerate `index.md`, append to `log.md` |

None of these needs a model. Whether an inference is sound is judged by the author and by a reviewing agent outside.

## How it is tried before it is built

Published papers serve as the test. A paper is decomposed into layers 1 to 3, its argument sections are removed, and a
writer rebuilds the argument. Two arms get the same facts: one as a single flat text, one as atomic notes with an index
and the argument form above, filled in before any prose. The published argument is the reference. The layer is built if
the notes arm recovers more of the published claims, with fewer unsupported ones, on papers that the writer cannot recite.

## Open points

- Whether one argument note per claim stays readable for a paper with forty claims, or whether arguments need grouping.
- How a number that changes in the project reaches its investigation record without a manual step.
- Whether stories are notes or a view with its own ordering table.
- Link kinds (agreed 28 Dec 2026, untested): `rests_on`, `qualifies` and `challenges` are justification links and form no cycle, an argument may rest on an argument. All other links are navigation and never count as support.

## Findings of the conversion tests, 28 Dec 2026

Tested on an invented fixture and four published papers, all producers in a sandbox. Notes of the tests are kept outside this
repository. Items 1 to 3 are tested on the fixture and kept. Items 4 and 5 are proposals. Nothing here is tested on real papers yet.

1. The order of a story is a topological order of the justification links of its arguments. Without this rule a short paper told
   the verdict before the conflict it rests on in 4 of 4 runs, with it in 0 of 3.
2. Reader and question do not fix which arguments a story selects (2 to 6 of 6 cards in seven runs). A story gets a field
   `starts_from` that the author fills: the claim or earlier work the paper answers. Selection is the closure over justification
   links from the question and this entry point.
   With the entry point three of three runs select the same cards (before: 2, 3 or 4 cards over seven runs).
3. A conversion receives the closure of what its input rests on, down to layers 2 and 3. A bullet writer that saw only argument
   cards lost the page of every source whose page the card did not repeat (3 of 3 runs).
   With the closure three of three runs give every page (before: none).
4. A deferred answer names where it searched in `searched`, apart from `evidence`.
5. An argument that checks, qualifies or challenges another argument is linked to it at layer 4, and selection follows these
   links in both directions. In the fixture such a link existed only between the notes below, and the checking argument was
   left out in five of six stories.
