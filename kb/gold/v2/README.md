# Gold v2

A test set of 15 papers the pipeline was never tuned on. Gold v1's held-back papers stopped being
unseen once fixes were written from them, so v2 replaces them as the unseen set.

## What differs from v1

- One annotator, `fable` (claude-fable-5-2, effort high), through the same sealed session
  (`kb/gold/annotate/session.py`) and the same protocol 1.2. There is no second annotator, no merge
  and no adjudication, so every record has status `single` and none is unresolved.
- Every paper's annotation passed `annotate/validate.py` with no problems before it was assembled.
- Papers were chosen so that the end-to-end scorer has something to score: see the rule in
  `selection.json`.

A single annotator's errors are not caught by a vote. The source audit below is the only
independent check, and it checks values against the files, not labels or categories.

## Files

- `selection.json`: the rule, the 15 picks, a tuning set of 8 works, the clean test of 19 works and
  3 reserve works that cannot be used as papers. Work ids are listed in clear, as v1's `selection.json` lists its held-back
  DOIs: the list is what keeps them out of tuning sets.
- `manifest.json`: sha256 of the gold set and aggregate counts.
- `build_paper.py`: source folder and parser pre-pass for one work.
- `assemble_single.py`: gold from one annotator's output.
- `scoreable.py`: how many gold cells the end-to-end scorer can score.

The gold itself is not committed, and neither is any per-paper count. The rules in the
"Public-repo rules" section of `kb/gold/README.md` apply to v2 as they do to v1's held-back set.

## Keeping it unseen

The 15 picks were opened for tuning on 25 December 2026, so they no longer count as unseen. The
unseen set is now the clean test below. Do not read its gold, per-paper scores or per-paper traces
when changing the pipeline, use its total and per-paper mean only, and keep its works out of any
development or tuning set.

## Clean test

Nineteen works listed under `clean_test` in `selection.json`, annotated with the same harness and
method. Eleven come from the reserve and eight were picked from the archive for many result tables,
outside the dev, held-back, v2, tuning, random 100 and outside-suite sets. The gold has 16,115
cells, 11,869 of them primary, and the end-to-end scorer can score 2,370 in 12 of the 19 papers.
The source audit confirms 12,553 values, cannot check 3,204 figure readings and leaves 358 PDF
table cells unconfirmed: 250 have the exact box text with labels the geometry test does not place,
49 are one of two values printed in one box, and 59 have a box on other text, with the value found
on the stated page.

## Tuning set

Eight works from the reserve were annotated with the same harness and method, to be read cell by
cell when changing the pipeline. They are listed under `tuning` in `selection.json`. Their gold is
not committed either: several are not under an open licence. They are used, so they never join the
test set or a later one.

## Totals

- 12,042 cells in 15 papers; 8,387 in primary categories.
- 1,649 cells in 12 papers are scored end to end (`kb/pipeline/e2e.py`): the store gives them a
  system and a metric with a direction. Three papers contribute none. The gold was not changed to
  match the store.
- Two papers hold about 45% of the scored cells, so report a per-paper mean beside the pooled
  score.
- Source audit (`kb/gold/audit_sources.py`, no model): 10,536 values confirmed in the source
  files, 1,088 figure readings not checkable, 418 unconfirmed. Of the 418, 379 are PDF table cells
  whose value is the exact text of the recorded box but whose row label or column header the
  geometry check could not line up, 26 are PDF cells that hold several numbers split into one
  record each ("18/20" as 18 and 20), 7 are free-text PDF cells whose box text differs, and 6 are
  text cells in one document the audit's XML parser could not read; a plain search of that
  document finds all six values.
- One paper was annotated twice, because the first session was cut off after its output was
  written. On the 424 table cells both passes located identically, printed value, category,
  result flag, metric, unit, row labels and column headers agree on all 424. The printed system
  agrees on 189 and the printed dataset on 224: the two passes differ in whether a condition
  shared by a block of rows (context length, raw or filtered input) is written into the system or
  dataset name. Treat those two fields as less settled than the rest. The end-to-end scorer takes
  systems from the store, and the count of scored cells for that paper was the same for both
  passes.

## Running the scorer on it

    PIPELINE_GOLD_DIR=<gold dir> PIPELINE_GOLD_SOURCES=<sources json> ...

`<gold dir>` holds `<paper_id>/{gold.jsonl, items.json, items.json.gz, metadata.json}`. The sources
file maps each paper id to its DOI, grid sha256 and source files.
