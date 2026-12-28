# Proposal: review notes in the skill `paper-writing`

Changes for the reference files of the skill `paper-writing` (`references/`). Nothing there was changed. Each block gives the
place and the exact new lines. The commands exist once the branch `literature-notes` is merged.

## `rounds/collect.md`

Table "Where to look". Replace the row `Literature`:

```markdown
| Literature | `papergraph literature <key> --section RX`: item, index state and review claims of the papers cited there. `papergraph refs <key>`, the `.bib` file | the search index, next section |
```

Table of the section "Literature". New row after `Keys of the paper`:

```markdown
| What is known of a paper | `papergraph literature <key> --key K`: Zotero item, index state, and the claims of review notes with their source level. Without `--key` the first lines name the cited papers that nobody has read. Each of them is an open point |
```

Replace the row `No index for this paper`:

```markdown
| No index for this paper | `papergraph literature <key> --key K --find "words of the claim"`. It gives a passage of the index, else the claims of a review note. A review claim is a pointer to the paper, not a passage. Write it as `review note (<level>)` with its file and line, and add an open point "read the passage". Only the level `full text` with a quote and a page supports a bullet, and only after the author agreed. `full text in part`, `abstract only` and `secondary` support none. Without a review claim: `not in index`, and an open point. The abstract can stand in (`abstract`), if it belongs to this title. Read it: metadata of an item can be wrong |
```

Section "Never". New line after the line on citation keys:

```markdown
- A review claim without its source level, or a claim marked `SECONDARY SOURCE` as a statement of the cited paper.
```

## `sheet.md`

Needed by the rows above. Table "Headings and entries". Replace the row `Literature`:

```markdown
| Literature | `L1` | citation key, one claim, the passage and its page, where it was found: `index`, `abstract`, `review note (<level>)`, `not in index` |
```

`trace_check.py` was not tested with the new value.

## `papergraph.md`

Table "Read". New row after row 7:

```markdown
| 8. What other papers did | `$PG literature <key> --key K` (or `--section RX`), and the notes `$V/wiki/literature/<citekey>.md` and `findings.md`. Each claim has its source level in front. Never drop the level |
```

List below the table "Read". In the first point, replace the first sentence:

```markdown
- Notes are in `wiki/sections`, `paragraphs`, `figures`, `equations`, `literature` and `reports`. The author's own notes are in `notes/`,
```

Table "Write". New rows at the end:

```markdown
| Check a literature review note (form: `docs/LITERATURE.md` of PaperGraph) | `$PG ingest <key> <file or folder> --check` | `ingest` check |
| Store it, or update it | `$PG ingest <key> <file or folder>` | `ingest` add |
| Take it out again | `$PG ingest <key> <file or folder> --remove` | `ingest` remove |
```

New line below the tables of "Write":

```markdown
- MCP names for reading: `literature` (`key`, `section`, `find`) and `positioning` (`$PG literature <key> --findings`).
```

## `rounds/0_plan.md`

Step 3. Replace the last sentence ("If a PaperGraph vault exists, ..."):

```markdown
   If a PaperGraph vault exists, `papergraph literature <key> --findings` gives the closest papers with what they did, the gaps, and what is
   known and must not be claimed as new, each with the entries it rests on. A finding on abstracts or on a secondary source is weak evidence:
   name the papers to read first, and do not write "no one has" from it. `papergraph refs` shows which references the draft cites together
   (`papergraph.md`). New reviews are written in the form of `docs/LITERATURE.md` of PaperGraph and taken in with `papergraph ingest`.
```
