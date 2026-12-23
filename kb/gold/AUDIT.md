# Gold v1 audit, 16 December 2026

An independent check of the dev gold (`kb/gold/dev`, 18 papers, 25,278 cells), made before the gold
is used to choose an extraction method. The held-back gold was not opened.

## 1. Every cell against its source file, with no model

`audit_sources.py` re-reads the sources with plain parsers and compares each gold cell. Full output:
`audit-sources-report.json` (every unconfirmed cell is listed there).

| Kind | Cells | Confirmed | Not confirmed | Cannot be checked this way |
|---|---:|---:|---:|---:|
| spreadsheet | 11,794 | 11,794 | 0 | 0 |
| markup table (JATS, HTML) | 1,073 | 1,073 | 0 | 0 |
| PDF table | 7,861 | 7,663 | 198 | 0 |
| text | 1,797 | 1,795 | 2 | 0 |
| figure | 2,753 | 1,661 | 0 | 1,092 |
| all | 25,278 | 23,986 | 200 | 1,092 |

- Spreadsheet and markup cells have the value, row labels and column headers of the parser grid at
  the same locator. This holds by construction, and the audit confirms nothing broke it.
- PDF table cells: the text layer inside the cell's box reads the printed value for 7,837 of 7,861.
  The 24 that differ are 18 long free-text cells (prompts and sequence names that wrap over many
  lines) and 6 values with an exponent or an arrow that the text layer writes differently. 174 more have the right value
  but a row label or column header the geometry check could not find on the cell's line or above it;
  the ones looked at are labels wrapped over two lines.
- Text cells: the value is in the context sentence and in the file for all but 2, both exponents.
- Figure cells: 1,661 values are in the page's text layer. The other 1,092 are printed inside raster
  images. Two dense figures were rendered with the gold boxes drawn on (190 and 512 cells): the boxes
  sit on printed heatmap numbers and the values read correctly. No figure value is read off an axis.

Conclusion: the values, positions and labels of the gold are reliable. Under 1% of checkable cells
are not confirmed, and none of those looked at is a wrong value.

## 2. What the audit does not cover

- **Category** (is this cell a result?) and the semantic fields (`system_printed`, `metric_printed`,
  `dataset_printed`, `unit`). No parser can check them. Category decides the primary set, so it
  decides recall. This is what the owner spot-check should spend its 30 cells on.
- **Completeness** of text and figure cells. Tables are complete by construction for parser files;
  for text and figures the gold holds what at least two annotators found.

## 3. Weaknesses found

1. **One dev paper is empty.** `p63932d15bb3e` has 0 cells because the archived object is the
   bioRxiv landing page (40 kB, no tables), not the article. The dev set is 17 papers, and the
   archive holds the wrong file for this source.
2. **One paper is 27% of the gold and was read by one model family.** `pfe2b5151a77e` (6,798 cells)
   was annotated by `carbon` and `neon`, both Gemini. Its values pass section 1 like the others; its
   categories have no second family behind them.
3. **Three workbooks are samples.** Their 8,992 gold cells (36% of the gold) stand for about 1.49
   million grid cells, sampled at up to 291 to 454 cells per sheet. One workbook (`p2889740d0133`)
   has 1.46 million of them, mostly per-fold raw output.
4. **Weighted recall is not usable.** It multiplies sampled cells by 1 / sampling fraction, so that
   one workbook decides it: 0.930 for one arm and 0.031 for the other on dev12, where per-paper macro
   recall is 0.650 and 0.422.
5. **Micro precision is not usable.** One arm emitted 107,550 of its 114,488 predictions on that
   workbook. Micro precision also moves from 0.47 to 0.18 as the label threshold goes from 0.7 to
   0.9 (the threshold was set on synthetic tables only). Per-paper macro precision is 0.76 for both
   arms and stable.
6. **2,855 non-text cells share their labels with another cell of the same item** (for example five
   rows all labelled `- hit labels` under different parent models). The scorer can tell these apart
   only by address, so an arm that gives no address is scored by chance on them.
7. **Opus annotated 8 papers and is a scored arm.** SCORER.md section 10 has the bias check; it has
   not been run.
8. **The gold measures transcription, not database records.** A gold cell is a printed value with its
   printed labels. A database result is a value tied to a model, a benchmark, a dataset and a metric
   that exist as records. The gold has no key from printed names to records, so it cannot score
   record linking, which is where the curated store has needed the most hand work.

## 4. What follows

- Use per-paper macro recall, precision and F1 on the primary set as the headline. Report weighted
  recall and micro precision only as diagnostics.
- Report every score by kind (spreadsheet, markup, PDF table, text, figure). The kinds fail for
  different reasons and the mix differs by an order of magnitude between papers.
- Parser files need no model to transcribe: the grid already holds every cell with its address. A
  model is needed there only to say which cells are results and what they measure.
- Re-collect the article for `p63932d15bb3e`, or drop it from the dev set.
- Add a record layer to the gold: for the primary-set cells, the model, benchmark, dataset and
  metric records each one belongs to.
- Twelve papers separate methods only when they differ by about 10 points of macro F1. Smaller
  effects need more papers, or a per-kind measure with more units.

## Owner spot-check, 18 December 2026

Tim checked 9 of the 30 spot-check cells (1 to 5, 7, 10, 12, 15). Eight were correct. Cell 12 was an error:
`vbaf071-T1` is two tables printed side by side, and the six result cells in its right half (columns 4 and 5)
carried the row label of the left half ("1", "2–5", ">5" exons) instead of their own ("0.5–1", "1–10", ">10" kb).
The printed values were right. Those six labels are corrected in `dev/p6a11fb281f6c/gold.jsonl`. A search of
every dev table for a label column between result columns found no other table of this shape. The held-back
papers were not searched. The spot-check bar (no error among cells 1 to 15) was not met, so the set stays
provisional.
