# Changelog

## Unreleased

- **Literature review notes.** `papergraph ingest` checks and stores notes in the form of `docs/LITERATURE.md`. `papergraph literature`
  gives their claims next to the Zotero item, with the source level of each, and lists the cited papers that nobody has read.
  `--findings` gives the input of a positioning table. The vault has a note per reviewed paper in `wiki/literature/`.
- **Agent server.** New tools `literature`, `positioning` and `ingest`.

## 0.3.0 (December 2026)

New:

- **Round trip.** Edit a paragraph in the vault or with `papergraph edit`. `papergraph build` checks the edits and writes
  them as one commit on a local branch. `build --undo` takes it back.
- **State of the prose.** `papergraph state` says for each paragraph whether its text still fits its accepted bullets, and
  whether it may be replaced. The build obeys this answer.
- **Bullet drafts.** `papergraph prepare` gives each marked paragraph of a bullet draft its own block.
- **Phrases.** `papergraph phrases`, `papergraph corpus` and `papergraph context --for-writer` describe how sentences are built,
  next to the reference papers of a style.
- **Questions to the graph.** `papergraph map`, `refs`, `unit`, `context` and `changes`. Labelled equations are units.
- **Agent server.** `papergraph mcp` gives a writing agent the same answers and the same refusals as the command line.

Changed, for users of an earlier version:

- Generated notes of the vault are below `wiki/`. An older vault moves there on its next sync, in one commit.
- A store of an earlier version is upgraded when it is opened.
- `bullets --accept` needs `--base`.
- An edit that does not come from the vault is refused when the paragraph has bullets that are not accepted, or when the
  author changed the text by hand. A paragraph that never had bullets stays editable as before.
- An edit of a program does not replace an open edit that the author made in the vault.
- A build refuses a changed paragraph marker, a changed order of display equations and a list without `\item`.
- `numpy` is not needed any more. `papergraph mcp` needs the extra `mcp`.
- `corpus find --like` finds the `claude-obsidian` plugin only through the variable `CLAUDE_OBSIDIAN`.
- The repository has a licence now: MIT (`LICENSE`). `THIRD_PARTY.md` holds the licences of the JavaScript and the fonts in the built app.

## 0.2.0 (December 2026)

- Web app with map, balance, references and vault. Flags, links and notes. Read-only literature from Zotero and ZotPilot.
