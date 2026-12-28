# Vault protocol: from notes to the argument of a paper

Status: experimental. This file is the working specification of the layers "arguments" and "stories". A writing agent
follows it. PaperGraph gets code for a part of it only after that part was kept in a measured comparison.

## Input

A vault with one note per fact in `notes/`: statements of prior work (ids `l01`...) and own methods and results
(ids `r01`...). `index.md` lists all notes with one line each. The notes hold no interpretation.

## Steps

1. Read `index.md`, then the notes.
2. Build the argument as notes first: one file `arguments/aNN.md` per claim in the form below. An argument may rest on
   earlier arguments. Check each one: are all needed inputs listed, does a note narrow it (`qualified_by`), does a note
   speak against it (`challenged_by`).
3. Write `story.md`: the ordered list of argument ids you tell, the ones you leave out with the reason, and one
   paragraph on what the reader knows at the end.
4. Write the final argument from the story.

## Argument note

```
---
id: a01
claim: <one sentence>
kind: finding | comparison | mechanism | limit | method
rests_on: [r07, l03, a02]      # notes and earlier arguments that are needed together
qualified_by: [r12]            # notes that narrow the claim, may be empty
challenged_by: []              # notes that speak against it, may be empty
limit: <where the claim stops holding>
open_test: <what would settle the weakest link, or none>
---
<two to five sentences: why the inputs together carry the claim>
```
