# From a research question to evidence in the vault

Design proposal for the literature-notes branch, based on b6603a9 plus the working changes documented in [Literature](../LITERATURE.md). All extensions below are proposed.

## First use case

Start with “Does the model reproduce measured diffusion for both ions at 298 K?” Select one Zotero item, paste several item keys, or search a collection for candidate papers. Save the question, search terms, collection, date, selected items and reasons for exclusions. Show title, year, DOI, attachment availability and a short relevance explanation before extraction. Include uncited papers. Keep unresolved records visible for review.

An agent reads selected attachments and drafts review Markdown outside the generated vault. It separates what the authors assert from what the data show. A reviewer opens each cited location, checks the transcription and decides how far the evidence goes. Run the existing ingest check before importing. A successful parse establishes format validity only.

## Worked example with invented data

- Paper A reports agreement for both ions. Its Table 2 gives cation diffusion of 1.2 in simulation and 1.0 in experiment, both in 10⁻¹¹ m²/s at 298 K. The table gives no uncertainty or anion value.
- Record the authors’ statement as one claim. Record the two cation values together as one comparison, with table, row, columns, method and conditions. Link it to the claim as qualifying evidence.
- The reviewer can say “The simulated cation value exceeds the measured value by 20% at 298 K.” Store the calculation (1.2 − 1.0) / 1.0 separately from the reported values. Agreement within uncertainty and the anion result remain unresolved.
- Paper B measures the anion at 318 K. Keep it visible as related evidence. It cannot resolve the 298 K question without a justified temperature model.
- Propose a matched anion comparison at 298 K. Specify the salt, water content, experimental protocol, simulation length and uncertainty estimates. Set an agreement tolerance before measuring. An interval wholly outside the tolerance challenges agreement. An interval crossing its boundary leaves the test inconclusive.

## Implement in reviewable steps

1. **Select papers and draft a review.** Reuse the Zotero lookup and existing review form. Resolve by library and item key, cross-check DOI and citation key, and flag ambiguous duplicates. Track attachment key and version fingerprint. For missing full text, keep the current source levels and a retrieval task. Never infer a data value from an abstract. Pilot one paper and then a batch with a shared paper across two questions.
2. **Give each claim a permanent address.** Extend the parser in literature.py and storage in db.py with an explicit persistent ID per claim. Provide a migration that previews IDs and writes them once to reviewed source files on request. Keep existing numbered references readable. Resolve them to IDs on import and flag changed targets. Reject duplicate IDs. Keep a revision history when wording or scope changes. Invalidate dependent reviews when evidence changes or disappears.
3. **Record evidence and assessment separately.** Give each observation its own ID, paper, attachment version, locator (printed page and PDF page, figure panel or table cell), values, units, uncertainty if given, conditions, method and extraction method. Mark graph readings as estimates. Store a short quotation and page for the authors’ claim under the existing quote limit. Link observations to claims with supports, challenges, qualifies or insufficient, plus a rationale, reviewer and review date. Record shared datasets so repeated citations do not count as independent measurements.
4. **Render the vault.** Extend vault/render.py and vault/writer.py. Keep the existing paper page as an index. Generate wiki/literature/claims/<id>.md with one statement, scope, source level, paper backlink, Zotero item and PDF page links, observations, assessments and linked questions. Generate a question page grouping comparable results, disagreements and missing evidence. Provide a text locator when a PDF link is unavailable. Preserve personal text below the marker. On removal retain a withdrawn stub for referenced notes and exclude them from active support.
5. **Connect synthesis to writing.** Expose the same records through query.py, CLI and MCP. For each candidate sentence show the exact supporting and opposing records, scope, assumptions and unresolved checks. Require verified full text, quote, page and author approval before promoting a review claim into manuscript support. Require verified data locations for quantitative claims. Keep proposed explanations, gaps and investigations separate from paper statements. Limit absence claims to the searched set.

## Hypograph integration boundary

Confirm the intended Hypograph project, supported import format and identity rules before implementing a connector. Start with a read-only, versioned JSON export per question. If the intended model is a hypergraph, represent a joint inference as one relation with several required inputs. A method, a measurement and a calibration may support a conclusion only together.

Export a question ID, source records, claim and observation IDs with revisions, and inference records. Each inference names required inputs, counterevidence, assumptions, scope, conclusion, reviewer status and missing tests. Keep source records in PaperGraph. Accept returned hypotheses only as proposals tied to the input revisions. Reject unknown IDs, circular support and stale revisions. Never allow a generated hypothesis to become its own evidence.

## Pilot acceptance

Include two papers with conflicting measurements under matched conditions and a third with only an abstract. A missing measurement never counts as contrary evidence. Use synthetic fixtures in tests/test_literature.py and vault tests. Verify that a second import creates no duplicates, renumbering preserves links, a changed PDF reopens review, personal notes survive a key change, and removing one required input invalidates a joint inference. Check that abstract-only and secondary records remain visibly labelled in every output. Confirm that the example produces a narrower cation statement and an open anion test. Then review one real question manually against the PDFs before expanding the collection.
