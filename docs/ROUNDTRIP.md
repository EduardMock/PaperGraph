# Round trip: vault → paper

Design of the round trip. The vault is a working surface: notes are linked and rewritten there, and
PaperGraph writes the changes back into the paper on a local draft branch. Two promises:

1. **Nothing breaks between rebuilds.** A build either passes every gate and becomes one commit, or it
   changes nothing.
2. **Every change is tracked.** Text through git and snapshots, everything else through the event log.

Out of scope for this version (named, not built): moving or reordering units, splitting or merging
paragraphs, editing captions, equations, headings or floats, a review UI in the web app, any write to a remote host.

## Terms

- **Unit**: a block of kind `paragraph` or `abstract` (the atomic units of the vault). Only these are editable.
  A labelled equation is a unit too, but its text belongs to its paragraph and is edited there.
- **Raw text** of a unit: `source[start_off:end_off]` of its file at the stored snapshot, exactly as in the
  file (comments, line breaks, list environments included). Never the masked, plain or normalised text.
- **Work clone**: a normal git clone of the paper on the branch the paper follows (`branch` in the config).
  Its `origin` is a **local** bare repository (the hub) that PaperGraph's mirror also fetches.
- **Edit**: a proposed new raw text for one unit, with the hash of the text it started from.

## Config (per `[[paper]]`)

| Key | Meaning | Default |
|---|---|---|
| `work_clone` | path of the work clone. Without it `build` refuses | none |
| `build_cmd` | command that builds the paper in a copy of the tree, e.g. `["latexmk", "-pdf", "-interaction=nonstopmode", "-halt-on-error", "main.tex"]` | none: the LaTeX gate is skipped and the report says so |
| `build_timeout` | seconds | 300 |
| `index_cmd` | command that refreshes a search index of the vault. `{vault}` is the vault folder | none: no index |
| `style_corpus` | folder of a style corpus. It gives the targets of `papergraph phrases` and of the report | none: counts without targets |
| `style` | name of the style in that corpus | the only profile of the corpus |

`build` refuses unless: `work_clone` is set, its `origin` URL is a local path (no `scheme://`, no
`user@host:`), it is on `branch`, its tree is clean, and `HEAD` = head of `origin/<branch>` = sha of the
store's current snapshot. Message says which and how to fix (`papergraph sync`, `git pull`).

## Store

New tables, created like `flags` and `user_links` (`CREATE TABLE IF NOT EXISTS`, so old stores upgrade):

| Table | Columns | Purpose |
|---|---|---|
| `unit_raw` | `unit_id` PK, `raw` | raw text of every live paragraph and abstract unit, replaced at each snapshot. Filled by a re-parse when missing |
| `bullets` | `unit_id` PK, `body`, `updated_seq` | draft bullets of a unit: the record of content |
| `bullet_versions` | (`unit_id`, `version`) PK, `body`, `digest`, `sha`, `seq`, `source` | every body the author accepted, with its exact digest, the commit it was accepted at and the digest of the draft text it was accepted for. Append-only, held by triggers, also against `INSERT OR REPLACE`. Time and person come from event `seq`. The newest version is the valid one |
| `renderings` | `id` PK, `unit_id`, `bullet_version`, `source_base`, `dependencies` (JSON), `dependency_digest`, `style`, `style_digest`, `procedure_digest`, `candidate_digest`, `review`, `reviewer`, `edit_id` unique, `commit_sha`, `seq` | what a prose text was made from. Append-only. It counts while its edit is `applied`, so an undo brings the earlier one back |
| `evidence_values` | (`kind`, `name`) PK, `value` | macro definitions, captions and labels at the commit of the snapshot, what of them is ambiguous or lost, digests of the section sheets. Derived |
| `unit_content` | `unit_id` PK, `digest`, `snapshot_id` | content of a unit with what it points to, and the snapshot that changed it last. Gives the `updated` date. Derived |
| `splits` | `unit_id` PK, `origin_id`, `origin_hash`, `seq` | units that an acceptance does not cover any more: parts of a text whose bullets were accepted as a whole, and equal texts that cannot be told apart |
| `prepared_files` | `file` PK, `prep_id`, `before`, `after`, `units` (JSON), `given_up` | what `papergraph prepare` announced for a file: its digest before and after, and the unit and the places of the parts of each paragraph. Waits until the file arrives |
| `edits` | `id` PK (`e0001`), `unit_id`, `base_hash`, `new_tex`, `origin` (`vault`/`cli`/`mcp`), `allow_anchors` (0/1), `status`, `reason`, `commit_sha`, `created_seq`, `decided_seq`, `record` (JSON) | the queue. `status`: `pending`, `conflict`, `applied`, `rejected`, `withdrawn`, `reverted`. At most one `pending` or `conflict` edit per unit: a newer one withdraws the older. `record` is the review record that came with the text |
| `identity_hints` | `text_hash`, `kind`, `unit_id` | written by `build` before its sync, consumed by the next snapshot |
| `build_baselines` | `sha` PK, `undefined`, `pages`, `ok` | result of `build_cmd` on a commit, so the gate compares against the base without building it twice |
| `literature_notes` | `file` PK, `body`, `seq` | the text of each literature review note, by its path ([LITERATURE.md](LITERATURE.md)). Entries, claims and findings are read from it on every question |
| `literature_refs` | `id` PK (`r0001`), `doi`, `key`, `title`, `seq` | a lasting id for each reviewed paper, so its note in the vault keeps the author's part when the key or the DOI changes |

Commands (all through `commands.execute`, so all in the event log):

| Command | Rejected when |
|---|---|
| `SetBullets(unit_id, body, base_hash)` | unknown unit. Stale `base_hash` keeps both texts as `SetNote` does, also when the bullets were cleared meanwhile |
| `AcceptBullets(unit_id, digest)` | no bullets, no live paragraph or abstract, bullets that hold two versions after a conflict, or `digest` is not the exact digest of the current bullets. The caller passes the digest it read. The same bullets accepted for another draft text are a new version |
| `RecordRendering(unit_id, bullet_version, source_base, dependencies, style, style_digest, procedure_digest, candidate_digest, review, reviewer, edit_id, commit_sha)` | the review is not `passed` or has no reviewer, the edit is of another unit, was refused or taken back, or has another text, base or commit, the commit is not a synced build of this edit, the version was not the accepted one at that commit, dependencies are missing, or the edit has another record. The same record again is `noop`. A build calls it after its sync and before `DecideEdit(applied)` |
| `ProposeEdit(unit_id, new_tex, base_hash, origin, allow_anchors, record)` | unknown or retired unit, kind not editable, a `record` whose review is not `passed`, an edit of the CLI or of an agent while the unit has an open edit that the author made in the vault, `new_tex` equals the current raw text (then: withdraw any pending edit, status `noop`). A stale `base_hash` is stored with status `conflict`, never dropped |
| `WithdrawEdit(unit_id, origin)` | no pending or conflict edit, or an agent asks and the edit is one of the vault |
| `DecideEdit(edit_id, status, reason, commit_sha)` | internal, used by `build` |
| `IngestLiterature(files, sources)` | any problem of the form, a key or DOI that `sources` (`.bib`, Zotero) contradicts, a finding without its entry, or the removal of a file that is not stored. All files or none. The event holds digests, no text. The same texts again are `noop` |

## State of a rendering

`db.exact_digest` is the one digest of bullets, prose and sheets: sha256 of the text with line endings as `\n` and nothing
else changed. The base of an edit is this digest too. `text_hash`, which collapses white space, only finds the unit of a
text again and never permits a write. A pending edit from before this rule becomes a `conflict` when the store is upgraded.

`dependencies.rendering_state` computes the state of a paragraph from the store on every question. It is never stored.

| Situation | State | Reasons |
|---|---|---|
| no rendering | `missing` | |
| record and source agree | `current` | |
| an input changed | `stale` | `bullets-changed`, `evidence-changed`, `sheet-changed`, `style-changed`, `evidence-not-read` |
| the author changed the prose after its rendering | `manual` | `author-edit` and the reasons above |
| no rendering, and the author changed the draft text after the acceptance | `missing` | `author-edit` |
| accepted by an older version, which did not store the draft text | as above | also `no-baseline` |
| an open edit exists | as above | also `pending-edit` or `conflict` |

**Permission.** `replaceable` is the one permission to replace the prose. It is true when the list `refused` is empty.
These entries refuse:

| Entry | Way out |
|---|---|
| `bullets-not-accepted`, `split` | accept the bullets of this paragraph |
| `author-edit`, `no-baseline` | the author accepts the same bullets again. This says that the present text, and no later one, may be replaced. New bullets do not say it |
| `pending-edit`, `conflict` | build, withdraw or resolve the edit. `edit_id` names the one pending edit that a build is about to apply. It counts as open unless it started from the present text. A conflict always refuses |
| `evidence-not-read` | sync |
| `ambiguous macro`, `ambiguous label`, `ambiguous sheet` | remove one of the two places that the entry names |
| `unresolved reference`, `unresolved caption`, `unresolved sheet` | add the target, the file or the sheet entry |

The field `accepted` says whether the present bullets are accepted:

| `accepted` | Meaning |
|---|---|
| `yes` | the bullets are exactly the newest accepted version |
| `no` | never accepted |
| `stale` | changed after they were accepted |
| `split` | accepted for a longer text that was split, for example by `papergraph prepare`. Each part needs its own bullets and a new acceptance. A split that is undone brings the acceptance back, unless the first part was accepted on its own meanwhile |

**Evidence** of a paragraph is what its text and its accepted bullets point to: number macros (without arguments, read from
the main file and all its inputs, the preamble included), captions of figures and tables, and display equations by label.
Macros inside a caption, an equation or another macro count too. Comments and white space of LaTeX do not count. A caption
can come from a file that is read inside the figure. The whole set is computed again for each question, so a reference that
resolves later is a change.

A macro that is defined more than once has the value that LaTeX gives it, when the order in the files settles it. It is
`ambiguous` when a definition stands in a group, a conditional, another macro or the document body, or when `\newcommand`
meets an existing macro. Macros with arguments are not followed. `papergraph state` lists them as `not tracked`, and they
refuse nothing. Not covered: local packages, the cells of tables and the figure files.

**Section sheets** are notes of the author in `wiki/sheets/`. A sheet belongs to the section named by its property
`section` (a label), or without this property to the section whose label without `sec:`, note name or slug is its file name.
It counts for all paragraphs of the section and of its subsections. When the accepted bullets have lines
`% src: N3, F1b`, only these entries count (`N3`, `F1b` and the figure `F1`): table rows and list items that start with the
id. Otherwise the whole file counts. Two sheets for one section, and an id that starts two entries, are `ambiguous`. A named
entry that no sheet has is `unresolved`.

## Preparing a draft

`papergraph prepare <paper>` gives each paragraph of a bullet draft a list of its own. It splits an outermost `itemize` at the
markers `% --- paragraph ---` and changes nothing else.

| Step | Command |
|---|---|
| look, write nothing | `papergraph prepare <paper> --report-only` |
| split | `papergraph prepare <paper>`, commit and push the files alone, `papergraph sync` |
| fill in the units | `papergraph prepare <paper>` again |
| take it back | `papergraph prepare <paper> --undo`, commit, push, sync |

- **Refusals.** The tool writes nothing when a marker does not own exactly one block, when a bullet belongs to no marker
  (also inside a float or before the first marker), or when a brace group or `\begingroup` is open at a cut.
- **Ids.** The first part keeps the id of the list. The ids come from the places in the prepared file, which the store knows
  from `prepared_files`, and not from equal text. Another sync in between changes nothing.
- **Changed before the sync.** When the file arrives with other content, the sync stops with `reassignment needed` and stores
  nothing. Commit the prepared text alone first. Or run `papergraph prepare <paper> --reassign`: the ids then follow the
  text, and all parts count as `split`.
- **Acceptance.** No part inherits the acceptance of the list. One of several equal texts loses its acceptance when it
  cannot be said which of them went or moved.
- **Moved marker.** `prepare` can also move a marker out of a list of one paragraph. The text of that paragraph changes, so
  bullets that were accepted before show `author-edit` and need a new acceptance.
- **Saves during the write.** The text that stands in the file is moved aside and compared before it is replaced. A text that
  somebody saved meanwhile stays, and the run is refused. After a killed run, the next `prepare` or `--undo` removes the
  temporary files that the mapping names, and no others.

**Unpublished commit.** `--undo` needs the work clone and the hub at the same commit. When the prepared text is committed but
not pushed, take back the commit and keep the files: `git reset --soft origin/<branch>`, `git restore --staged .`, then
`papergraph prepare <paper> --undo`. Look at `git log origin/<branch>..` first: the reset takes back every commit listed there.

## Identity

The files of a preparation come first, see above. `store.apply_snapshot` matches the other units by hash, then fuzzy. Two passes are added in front of the fuzzy pass:

1. **Hint pass**: a new unit whose `text_hash` is in `identity_hints` (same kind) takes the hinted id if that
   unit is live and not yet matched. A hint is deleted when a snapshot used it.
2. **History pass**: a new unit whose `text_hash` equals an earlier hash of exactly one unmatched live unit
   of the same kind and file (`unit_history`) takes that id. This keeps ids across a revert.

## Vault

Paragraph and abstract notes get two **editable regions** inside the generated part, above `## Notes`:

````markdown
## Text
<!-- papergraph:text:begin base=<exact digest of the text> -->
````latex
<raw text>
````
<!-- papergraph:text:end -->

## Draft bullets
<!-- papergraph:bullets:begin base=<exact digest of the stored bullets or none> accepted=<yes|no|stale|split> -->
<bullets, markdown>
<!-- papergraph:bullets:end -->
````

- The fence has four backticks, so three backticks inside LaTeX cannot close it.
- A status line under `## Text` says: `in sync`, `pending edit e0007`, or `conflict e0007: the source changed
  since this edit`. In a conflict the region keeps the user's text and a read-only quoted block below it
  shows the current source. The user's text is never overwritten by a regeneration while its edit is
  `pending` or `conflict`.
- Reading (`apply_user_edits`, which runs before every write): a text region
  that differs from the unit's raw text and from its pending edit becomes `ProposeEdit(origin="vault")` with
  the `base` of the marker. A changed bullets region becomes `SetBullets`. A region with a missing or
  damaged marker yields no command and one line in `wiki/reports/roundtrip.md`: never guess.
- Links: a line `link:: [[<note path>]] <reason>` in the user's part of a unit note becomes
  `AddLink(src=this unit, dst=owner of the path, label=reason)`. It is idempotent. An unknown target is
  reported. Removing the line does not remove the link.
- Anchors: a line `allow:: anchors` in the user's part of a note sets `allow_anchors` for the edit of that
  note. It is consumed by the build that applies it.
- Invariant I7 (no raw LaTeX in generated parts) skips the editable regions.
- New report `wiki/reports/roundtrip.md`: pending and conflict edits, refused edits of the last build with the
  gate that refused them, units whose bullets are not accepted, damaged regions, unknown link targets.
- New report `wiki/reports/renderings.md`: every paragraph with its state, reasons, bullets and style. Paragraph notes have
  the properties `bullets`, `rendering` and `style`.
- New report `wiki/reports/phrases.md`: how the sentences of each paragraph are built ("Phrases" below).
- New report `wiki/reports/changes.md`: the output of `papergraph changes` for the last 20 snapshots.

### Layout, properties and search

Generated notes are real files below `wiki/`, so that a vault plugin such as `claude-obsidian` can query and lint them.
PaperGraph stays their only writer. `wiki/sheets/`, `notes/` and `.obsidian/` belong to the author.

**Ownership.** A file is PaperGraph's when `vault_files` records it and it lies in a generated folder. `generated: true` in
a file proves nothing, and neither does a row alone: a row whose file is not what was written, not the generated note of its
owner and not at the path of its owner is forgotten, and the file stays. An untracked file in the place of a note is
adopted when it equals the note, or when the meta entry `vault_writes` of an interrupted write names it. Otherwise the
sync refuses and names the file.

**Replacing and deleting.** The old file is moved aside (`.pg-old-<name>`) and compared with what was read. When the author
saved in between, the saved file goes back and the next sync reads it. The new note never goes over a file that appeared
meanwhile. A text written later through an open file handle ends up in `notes/<name>-recovered.md`, with a message. An
interrupted replacement is finished by the next sync.

| Path | Content |
|---|---|
| `wiki/index.md` | sections with word counts, open findings, reports |
| `wiki/hot.md` | what is open now, in under 500 words: edits, bullets, flags, findings. States only, no claims |
| `wiki/{sections,paragraphs,figures,equations,reports}/` | one note per unit, one per report |
| `wiki/literature/` | one note per reviewed paper, and `findings.md`. Only when review notes are stored |
| `.vault-meta/` | runtime files of the search tools. Excluded from the vault git before the first index run |

- **Properties** of every note: `title`, `type`, `status`, `created`, `updated`, `tags`. The dates come from the stored
  history, so a sync without a change writes nothing. `render._state` is the one place where a property of a paragraph
  comes from its state in the store.
- **Search text**: a paragraph note has its plain text on one line, with mathematics in words ("minus three halves"). An
  equation note does the same for its formula. It is a search aid, not a wording to quote: the exact source is in the
  region below or in `papergraph unit`, and what the paragraph has to say is in its accepted bullets.
- **Job**: the comment line `% job: ...` right after a marker `% --- paragraph ---` is shown as `Job: ...` above the
  search text. It is kept in the meta entry `jobs` and is no part of the text, its hash, its word count or the build.
- **Text that is not current** is marked `Not current`: a pending, conflicting or refused edit, and a removed unit.
- **Index**: `index_cmd` runs after a sync or a build, when the committed vault is another revision than the last one
  indexed. It has to leave its files in `.vault-meta/`. It never runs inside a gate, and not after a single command of the
  page or the CLI, so after a command the index is behind until the next sync. A damaged note is indexed as it is.
- **Index failure**: a run that fails, is interrupted, meets notes saved meanwhile, or cannot read or write its stamp is a
  warning on stderr, and the exit code stays that of the sync or build. The meta entry `index_problem` keeps the attempted
  vault revision, the reason and the time, and the first failure since the last success. `wiki/hot.md` then says to use file
  search, and `wiki/reports/roundtrip.md` gives the first failure. The next sync repeats the run, also when it writes
  nothing. A success clears the entry and the two notes, which are then indexed once more.
- **Index stamp**: `.vault-meta/papergraph-indexed` names the revision, the command and the files of the last good index. It
  is removed before a run starts and counts only while these files exist.
- **Vault git**: `.vault-meta/` is never in a commit, also when it was staged by hand or committed before. The exclusions of
  PaperGraph are a marked section at the end of `info/exclude`. Other lines stay.
- **Older vaults** (note folders at the top) move on the next sync, in one commit `papergraph: move the notes below wiki/`.
  Edits, `link::` lines and notes that are not ingested yet are read at the old path first, and at the new path when the
  author moved a note there by hand. The move is whole or does not start: while a note has damaged markers the sync refuses
  and names it. Old files are deleted last, and nothing is committed while one is left, so the next sync finishes an
  interrupted move. The base of a region in a note without the property `rendering` ignored line breaks and comments, so it
  permits no write: an edited text becomes a `conflict`. Edited bullets replace the stored ones only when these fit the
  old base and were set once in the event log. Otherwise both versions are kept.
- **Old links** (`[[paragraphs/u0001]]`, `[[0_<paper>]]`) work in `link::` lines and in the link list of the app without an
  end date, because notes of the author may hold them. They are resolved in one place, `render.current_path`.
- **Refusal**: a symbolic link at the vault, above it or on the way to a generated note, or a file that PaperGraph did not
  write in its place, stops the sync before any note changes. `vaults_root` therefore has to be a real path.
- **Failed command**: when a command of the page, the CLI or an agent is rejected, the edits read from the vault before it
  stay stored, and the notes are written again to show them.

## Build

`papergraph build <paper> [--dry-run] [--only <unit>,...] [--message <text>]`, under the sync lock:

1. Ingest vault edits. Check the preconditions (Config). A dry run does this too: it stores the edits that wait in the
   notes and writes the notes again. It never touches the paper.
2. Take the `pending` edits. For each: the unit is live, `base_hash` is the exact digest of its raw text, and the
   slice `[start_off:end_off]` of the file in the work clone equals `unit_raw.raw` byte for byte (files are
   decoded as strict UTF-8, a file that does not decode is refused). Otherwise the edit becomes `conflict`.
3. **Edit gates** per edit (module `guards.py`), each failure rejects that edit with a reason:

   | Gate | Rule |
   |---|---|
   | Permission | an edit from the vault always may. For another edit, `replaceable` of the unit has to be true ("State of a rendering"), and its record has to name the accepted bullets. A unit that never had bullets stays editable |
   | Anchors | the sets of citation keys, `\ref`-family targets, `\label`s, display-math environments (verbatim, whitespace ignored), `\includegraphics` targets, `\input`s and **project macros** are the same in old and new text. Project macro = a control sequence defined by `\newcommand`, `\renewcommand`, `\providecommand`, `\def` or `\DeclareRobustCommand` in any `.tex`/`.sty`/`.cls` file of the project at that commit. Repeats are reported, not refused. `allow_anchors` turns this gate into a report |
   | Structure | braces balance. `\begin`/`\end` balance and nest. No heading command, no float environment, no include command, no `\end{document}`, no blank line (a blank line would split the unit). The markers `% --- paragraph ---` stay, the display equations keep their order, and a list keeps an `\item` |
   | Encoding | new text is valid UTF-8, its line ends are converted to those of the file |

4. **Splice**: per file, replace the spans of the surviving edits in descending offset order. Nothing else
   in any file is touched. `--dry-run` stops here, prints the diff and the gate report, restores the tree.
5. **Tree gates** on the result, before anything is pushed:

   | Gate | Rule |
   |---|---|
   | Re-parse | parse the changed files again: same sections, floats, labels and number of blocks as before. Every other block has byte-identical raw text. The edited block's raw text is exactly the new text and it has the same kind and section |
   | Confined diff | `git diff --numstat` lists only files with edits, and outside the edited spans the bytes are identical |
   | Lint | the lint of the new tree has no finding fingerprint that is not already in `findings` |
   | LaTeX | `build_cmd` in a temporary export of the tree exits 0, and the count of undefined references and citations and the page count are compared with the baseline of the base commit (more undefined = fail, page count is reported) |

   Any failure: `git checkout -- .` (or `git reset --hard <base>` after a local commit), every edit of this
   build stays `pending` with the gate report in `wiki/reports/roundtrip.md`, exit code 1. Nothing was pushed.
6. **Commit** in the work clone: subject `papergraph build: <n> units`, body one line per unit (id, section,
   words before → after, origin, actor), the gate report, and the trailer `PaperGraph-Build: <edit ids>`.
   Write `identity_hints`. `git push origin <branch>` (local hub only). Sync. Verify: snapshot sha = commit,
   every edited unit kept its id and its `text_hash` is the hash of the new text. For each edit with a `record`, store the
   rendering (`RecordRendering`). Then mark the edits `applied`. Hints that were not used are deleted, for these units only.
   A snapshot that would need a new assignment of ids is reported as a refusal.
7. **No pending edits**: print `nothing to build`, create no commit.
8. **Interrupted** after the commit: a rerun finds `HEAD` ahead of the store by one commit with the build
   trailer, and resumes at push and sync without a second commit.
9. `papergraph build <paper> --undo`: `HEAD` must be a build commit. `git revert --no-edit`, push, sync. The
   history pass keeps the ids. The edits become `reverted`.

`classify_origin` returns `build` for commits with the trailer.

**Review record.** `papergraph edit ... --record FILE` tells the store what the text was made from. The file is a JSON object
with exactly these texts:

| Key | Holds |
|---|---|
| `bullets` | digest of the accepted bullets that the text was written from |
| `style`, `style_digest` | name and version of the style |
| `procedure_digest` | version of the writing instructions |
| `reviewer` | who compared the text with the bullets |
| `review` | `passed`. Another value is refused |

After the build, the state of the paragraph is `current`. A text without a record is built too, and then counts as changed by
hand (`author-edit`): the next text of an agent needs the word of the author first.

## Phrases

A paragraph can say the right thing in poor phrases. These commands show how its sentences are built, next to papers of the
wanted style. They describe. They do not judge the science and they change no text.

### Style corpus

`papergraph corpus build --style S --papers DIR --out DIR`

- Input: PDF files, read with `pdftotext`, or text files with `#` headings. Files with `erratum`, `cover` or `corr` in the name
  are left out.
- `wiki/paragraphs/<paper>/`: one note per paragraph with its text, its measures and the list "How it is built".
- `profiles/<style>.json`: for each part of a paper the mean of each measure and the range of the middle half of the
  paragraphs.
- **Part** comes from the headings. **Move** (aim, observation, comparison with experiment, ...) comes from cue words. Both are
  search labels and can be wrong or `unknown`.
- The text is published, so the folder must not be inside a git repository. The command refuses it.

```bash
papergraph corpus build --style my-style --papers ~/papers/group --out ~/style-corpus/my-style
```

`papergraph corpus find [--part P] [--move M] [--like TEXT|UNIT] [-n N]` gives the paragraphs that fit best. The order for
`--like` comes from the word index of the `claude-obsidian` plugin. The variable `CLAUDE_OBSIDIAN` names its folder. Without
the plugin, `corpus build` and `corpus find` work, and `--like` says what is missing. A paragraph with the wanted part and another move is
marked `part only`.

- `--exclude-paper P` leaves a paper out. A name that the corpus does not have is an error.
- `--split-plan F --allow train` uses only papers of that split. A paper that is also in another split stays out.
- With one of these options, the targets are computed again without the papers left out.

### Profile of the paper

`papergraph phrases <paper> [<unit>] [--style S] [--corpus DIR] [--json]`

- It covers the prose of the main text. Draft bullets, back matter and the SI are left out. A unit of the SI can be asked for
  by its id.
- The part of a paragraph comes from its main section title, then from the file name, then from the lower titles.
- A deviation is reported when its count is unusual for the style. `!` marks a chance below 1 in 20. Short paragraphs have
  few deviations.
- The report `wiki/reports/phrases.md` has the same table. A paragraph note has the properties `sentences`, `words_median`,
  `long_share`, `passive_share` and `opener_the_share`. Shares are in percent.
- The measures are the same as in the phrase analysis of the writing skill.

```bash
papergraph phrases my-paper u0012
```

### Pack for a writer

`papergraph context <paper> <unit> --for-writer [--no-exemplars] [--part P] [--move M]`

- It has the bullets and whether they are accepted, the job line, the paragraph before, the first statement of the next
  paragraph, and the captions and equations that the paragraph points to.
- **Relations** (cause, contrast, consequence, condition) are listed only where a bullet has the cue word.
- The present wording is not in the pack, only its numbers. A paragraph is made from its bullets.
- One or two samples of the style follow, from two papers when possible, each with "How it is built". A sample is for the
  build only. Eight shared words in a row with a sample are refused by the writing skill, not by PaperGraph.
- The options for papers and splits are those of `corpus find`.

```bash
papergraph context my-paper u0012 --for-writer --exclude-paper smith_2031
```

## Change tracking

`papergraph changes <paper> [--since <sha>] [--last <n>] [--json]`: per snapshot, newest first: sha, date,
committer, origin (overleaf, git, build), subject, then the units changed (hash differs from the previous
snapshot in `unit_history`), added and retired, each with id, kind, section and first words. Then the
commands of the event log in that interval, grouped (edits proposed, bullets set, acceptances, links,
flags, notes). The same goes to `wiki/reports/changes.md`.

A unit changed in the source while an edit of it is pending shows as `conflict` in the note, in
`wiki/reports/roundtrip.md` and in `papergraph edits`.

## CLI

| Command | Does |
|---|---|
| `papergraph unit <paper> <unit> [--json]` | raw text, base hash, file and lines, section, bullets, acceptance, pending edit |
| `papergraph edit <paper> <unit> (--file F \| --stdin) [--base HASH] [--allow-anchors] [--record F]` | `ProposeEdit`. Without `--base` the current hash is used. `--record`: "Review record" above. The text of the paper as the new text withdraws the open edit |
| `papergraph edits <paper>` | pending, conflict and last refused edits |
| `papergraph bullets <paper> <unit> (--file F \| --stdin \| --from-text \| --accept --base DIGEST \| --show)` | `--from-text` stores the unit's current raw text as its bullets. `--show` prints the digest on stderr, `--accept` needs it |
| `papergraph state <paper> [--unit U] [--style S] [--style-digest D] [--json]` | state, reasons, acceptance, write permission with what refuses it, and macros that are not tracked. With `--unit` also all accepted versions |
| `papergraph prepare <paper> [--report-only \| --undo \| --reassign]` | above |
| `papergraph build <paper> [...]` | above |
| `papergraph changes <paper> [...]` | above |
| `papergraph phrases <paper> [<unit>] [...]` | above, "Phrases" |
| `papergraph corpus build \| find [...]` | above, "Phrases" |
| `papergraph context <paper> <unit> --for-writer [...]` | above, "Phrases" |
| `papergraph ingest <paper> <path> [--check \| --remove]` | takes in literature review notes, [LITERATURE.md](LITERATURE.md) |
| `papergraph literature <paper> [--key K \| --section RX \| --findings] [--find TEXT] [--json]` | cited papers with Zotero item, index state and review claims, or the findings across papers |

## Way back

| Command | Taken back by |
|---|---|
| `sync` | not needed: it follows the paper. Notes of an earlier sync are in the git history of the vault |
| `edit` | `edit` with the text of the paper, or restore the text in the note |
| `bullets --file`, `--from-text` | `bullets` with the earlier text. `state --unit U` lists the accepted versions |
| `bullets --accept` | not possible. Changed bullets need a new acceptance |
| `build` | `build --undo`, for the newest commit |
| `prepare` | `prepare --undo` |
| `dismiss` | not possible |
| flag, link, note | clear it in the app |
| `ingest` | `ingest` with the earlier text of the file, or `ingest --remove`. The vault git has the earlier notes. After `--remove`, a note that holds text of the author stays, marked `Not current` |
| `ingest --remove` | `ingest` with the same path |
| `ingest --check`, `literature` | change nothing |
| `state`, `phrases`, `context`, `corpus find`, `map`, `refs`, `unit`, `changes` | change nothing |
| `corpus build` | delete the folder of the corpus. A second run with the same `--out` replaces its generated notes |

## Agent server

`papergraph mcp` (extra `mcp`) speaks MCP on stdin and stdout. It calls the functions of the command line, so answers and
refusals have the same text.

| Tool | Same as |
|---|---|
| `papers` | the papers of the config and their commits |
| `map`, `unit`, `refs`, `changes`, `edits`, `state`, `phrases` | the command with this name |
| `context` | `context`, with the present text |
| `writer` | `context --for-writer`, without samples unless `samples` is given. It never holds the present wording |
| `corpus_find` | `corpus find` |
| `literature`, `positioning` | `literature`, and `literature --findings` |
| `ingest` | `ingest`: `add`, `check`, `remove` |
| `annotate` | flag, note or link of the app |
| `bullets` | `bullets`: set or accept, both with the base that was read |
| `edit` | `edit`, with `record`, and the withdrawal of an open edit |
| `build` | `build`: dry run, build, undo |
| `sync` | `sync` |

## Tests (pytest, with the fixtures of `tests/conftest.py`)

| Area | Cases |
|---|---|
| No-op | a build with no edits creates no commit. For every file of the demo paper and the fixtures, fragments plus raw texts reassemble the file byte for byte |
| Confinement | one edit changes only its span. CRLF file. Non-ASCII text. Escaped `\%`. A full-line comment inside a block. A file without a final newline. A file included twice |
| Edit gates | dropped `\cite`, added `\ref`, removed project macro, changed display equation, unbalanced brace, blank line, inserted `\section`, inserted `\begin{figure}`: each refused with its reason. `allow_anchors` lets the anchors case through and reports it |
| Tree gates | failing `build_cmd` rolls back: `HEAD`, hub and store unchanged, edit still pending. A new lint finding rolls back |
| Permission | each refusal of a proposal, a vault edit, a unit without bullets, a record that names other bullets, the record in the store after a build, undo, a resumed build |
| Agent server | the list of tools, the same answers and refusals as the CLI, no present wording in `writer`, a round trip |
| Literature notes | each refusal, all files or none, the same file again, a changed and a removed one, the author's part of a note, a key that comes later, claims only without a passage, the level in every answer |
| Preconditions | dirty work clone, wrong branch, remote `origin` (`https://…`, `git@host:…`), store behind `HEAD`: each refused |
| Conflict | the source changed after the edit was proposed: status `conflict`, the note shows both texts, the build skips it |
| Identity | an edited unit keeps its id, note, flag and links. A unit rewritten completely (itemize → prose) keeps its id. `--undo` restores the bytes and the ids |
| Vault | editing the text region yields one pending edit. A second pull yields no duplicate. Regeneration keeps the pending text. A damaged marker yields no command and a report line. A `link::` line yields one link, twice still one. A bullets region yields `SetBullets`. A changed bullet turns `accepted` into `stale` |
| State | each row of the state table, one changed macro, equation, caption or sheet entry, undo, second sync, restored body, upgrade of an older store, split and its undo. The 320 combinations of the permission. Each refusal of `RecordRendering` |
| Dependencies | order of macro definitions, caption from a file, reference that resolves later, two sheets, repeated and missing entry |
| Prepare | each refusal, bytes and ids after the undo, parts with equal text, a changed part, a save during the write, a killed run |
| Interrupt | fail between commit and push (monkeypatch): the rerun completes with one commit |
| Phrases | each opener and measure, part from titles and file, deviations in words, no bullets and no SI in the report, a corpus that is away, the present wording is not in the writer pack |
| Style corpus | paragraphs of a two-column PDF, refusal inside a git repository, exclusion and split, own files kept, search and lint with the plugin. All papers are invented |
| Changes | `changes` lists changed, added and retired units of a snapshot and the commands in between |
