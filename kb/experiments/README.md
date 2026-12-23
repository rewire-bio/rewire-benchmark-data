# Extraction experiments

One place to try extraction methods against the dev gold (`kb/gold/dev`) and keep what was learned.

| File | What it is |
|---|---|
| `ledger.py` | Runs an arm on every dev paper, scores it with `kb/gold/score.py`, and appends an entry to `ledger.jsonl`. Also compares two entries with a paired paper-level bootstrap. |
| `ledger.jsonl` | The record. One line per run. Entries are never rewritten; a changed arm is a new entry. |
| `arms/grid_cells.py` | Every data cell of every spreadsheet, CSV, JATS and HTML table, from the pre-pass grid. No model. |
| `arms/pdf_rules.py` | PDF tables read from the text layer by geometry. No model. |
| `arms/no_model.py` | The two above together. |
| `arms/figure_rules.py` | Numbers in figures that are drawn as text: numeric text-layer tokens above a figure caption. No labels, no model. |
| `arms/no_model_figures.py` | All three no-model readers together. |
| `arms/store_results.py` | What the curated store already holds for each dev paper: its result records as predictions. No model. |
| `arms/stored.py` | Predictions made elsewhere, so earlier harness runs sit in the same table. |

## Rules

- An arm is identified by the sha256 of its code, its config and every prompt file it names. The
  entry id is the arm name plus the first 10 characters of that hash.
- An arm that calls a model pins exact model ids in `MODELS`, never an alias.
- Predictions are cached by arm hash, paper source hash and repeat number. A rerun of an unchanged
  arm reads the cache and costs nothing.
- A model arm runs 3 repeats. A no-model arm is deterministic and runs 1.
- The headline is per-paper macro F1 on the primary set. Weighted recall and micro precision are
  not used (`kb/gold/AUDIT.md`). Recall is also given by kind, scored against that kind's gold cells
  alone.
- Two arms differ only if the 95% interval of the paired bootstrap excludes zero.
- The held-back gold is scored once, on the method chosen here, with `kb/gold/score.py --heldback`.
  It is never an input to this ledger.

## Model arms

| File | What it is |
|---|---|
| `llm.py` | The only way an arm calls a model: pinned model ids with their prices, JSON schema output, one cached answer per call and repeat, and a spend cap that refuses a call before it could pass the cap. No fallback model: a refusal is a failed call. |
| `arms/text_results.py`, `prompts/text_results.md` | Results stated in running text. One call per article; an entry is kept only if its sentence is in the article and its value is in the sentence. |
| `arms/column_roles.py`, `prompts/column_roles.md` | Which cells of the parser tables are results. One call per table labels its columns; cells of `result` columns are emitted from the grid. On the dev gold a per-column label is right for 98.9% of table cells (a per-row label for 94.9%, a per-table label for 93.3%), so 1,174 column decisions stand in for 20,428 cell decisions. |
| `arms/pages.py` | Which PDF pages the two page arms send, the page image and the text layer. |
| `arms/pdf_table_pages.py`, `prompts/pdf_table_pages.md` | PDF tables transcribed from the page image and the text layer. A page is sent when it has a table caption or three numeric rows (67 of the 180 dev pages, holding every gold PDF table cell). A cell is kept only if its value is in the page's text layer; pages not sent, and failed calls, are read by `pdf_rules`. |
| `arms/figure_values.py`, `prompts/figure_values.md` | Data values printed inside figures, from the page image. A page is sent when it has a figure caption or is a one-page figure file (66 dev pages). Where a figure is drawn as text, a value missing from the text layer is dropped. |
| `arms/pipeline.py` | The four model steps together, each unchanged, so it runs from their stored answers at no cost. |
| `sources.py`, `dev-sources.json` | Rebuilds each dev paper's source folder and pre-pass from pinned sha256 hashes, and stops if the grid hash differs from the one the gold was made with. |
| `.github/workflows/extraction-experiment.yml` | Runs one arm by hand with the repository's `ANTHROPIC_API_KEY`, up to `cap_usd`, and uploads the ledger entry and the answers. The entry joins `ledger.jsonl` by pull request. |

A paid run is quoted to Tim before it starts. The entry records what its answers cost (`cost_usd`)
and what the run itself paid (`paid_now_usd`, zero when every answer came from the cache).

## First paid round, 17 December 2026

One run of each model step on the dev papers, Opus 5.5 (`claude-opus-5-5`), effort high, through
`extraction-experiment.yml`. Total spend $13.85 against a cap of $35.

| Entry | Step | Calls | Cost | What it reads | Recall of that kind | Precision (primary) |
|---|---|---:|---:|---|---:|---:|
| `column-roles-624263a5bc` | Which columns are results | 86 | $1.14 | spreadsheet, markup tables | 0.975, 1.000 | 0.984 |
| `pdf-table-pages-9382acf69e` | PDF tables from the page image | 67 | $3.49 | PDF tables | 0.692 | 0.277 |
| `figure-values-26feaeea99` | Numbers printed in figures | 66, 1 failed | $3.46 | figures | 0.507 | 0.885 |
| `text-results-e1f336ce1f` | Results in running text | 16, 1 failed | $5.76 | text | 0.528 | 0.735 |

What this says, on one repeat each:

- Labelling columns works. Keeping only the cells of columns the model calls results holds 97.5% of
  spreadsheet results and every markup-table result, and raises precision from 0.743
  (`grid-cells`) to 0.984.
- Figures: half of the figure results at 0.885 precision. The agents read 3%, the text-layer rule
  31% at 0.31 precision.
- Running text: 53% at 0.735 precision, close to the Opus agent's 58%.
- PDF tables: 69%, below the rules' 91% on these papers. Two of the five papers score near zero
  (`p5ef174d25561` 0 of 39, `pcb7045c0c7af` 3 of 33, where the rules read 27 and 32), which is a
  fault to find, not a ceiling. The rules' 91% does not hold on unseen papers (16%, see below); this
  step has not been run on those yet.
- The low overall F1 of each entry is expected: each step reads one kind of source.
  `arms/pipeline.py` runs the four together from the same stored answers.

## The curated store against the gold

`store-results-fb07441c0a` scores the database as it is: macro F1 0.220, recall 0.164, precision
0.517 on the 18 dev papers (4,607 result records). Recall by kind: spreadsheet 7%, markup table 31%,
PDF table 10%, text 0%, figure 0%. The store was curated to hold chosen results, so low recall is
coverage, not error. Its precision here understates it: 68% of its values appear somewhere in the
paper's gold, and on 11 of the papers nearly all do (2,070 of 2,073). The other 7 papers include
workbooks the gold only samples, files the gold does not include, and the paper with empty gold.

## Do the PDF rules generalise

`pdf_vs_xml.py` tests a PDF table reader on papers nobody labelled. For a paper stored as both XML
and PDF, the numeric data cells of the XML tables, with their labels, are the truth for the same
tables in the PDF.

Run of 16 December over the whole archive (`.github/workflows/pdf-vs-xml.yml`, run 49855096142):
15 papers are stored as both, 5 of them have numeric XML tables, none is a dev paper.

| Paper | Cells | Value read | Value and labels |
|---|---:|---:|---:|
| `doi:10.1038/s41467-022-32007-7` | 10 | 10 | 4 |
| `doi:10.1038/s41467-025-64972-0` | 231 | 231 | 12 |
| `doi:10.1038/s41467-025-65077-4` | 152 | 152 | 27 |
| `doi:10.1038/s42004-023-01019-9` | 22 | 22 | 11 |
| `doi:10.1371/journal.pcbi.1014290` | 188 | 188 | 42 |
| All | 603 | 603 | 96 |

The rules read every value and name 16% of them well enough to pass the scorer's label threshold
(27% as a mean over papers), against 91% on the dev papers they were tuned on. The label rules do
not generalise. The misses seen are wrapped row labels, stacked group headers, and label columns
that sit to the right of a number. This truth is somewhat stricter than the gold, because the XML
counts every label column of a row; that does not explain a gap this size. Five papers is still a
small set: 363 papers have XML only and would join this test once their PDF is fetched.

## Tuning from stored answers, 18 December 2026

Page images are cached by file hash, page and dpi (`llm.IMAGE_IDS`), not by PNG bytes, which differ
between machines. `rekey.py` moved the paid answers to those keys once; `extraction-experiment.yml`
runs it after restoring the cache. With the answers in a local cache, the pipeline arm replays on
any machine at no cost and gives the CI scores exactly (`pipeline-4392834d1c` equals
`pipeline-5e81d873e0`).

Two changes made from stored answers alone, on dev:

| Entry | Change | F1 | Recall | Precision | Paired difference in F1 |
|---|---|---:|---:|---:|---|
| `pipeline-4392834d1c` | baseline, replayed locally | 0.806 | 0.844 | 0.805 | |
| `pipeline-f8d00dd0bd` | PDF rules only on pages whose model call failed (`other_pages: failed`) | 0.867 | 0.843 | 0.906 | +0.061 [+0.014, +0.134] |
| `pipeline-d77b7bd21c` | running-text sentences matched by word pairs (`min_pairs: 0.8`) | 0.870 | 0.849 | 0.905 | +0.003, not separated |

- Pages without a table caption or three numeric rows hold no gold PDF table cell, so the rules
  read only prose, page numbers and citations there. On the 25 bucket papers about one PDF table
  value in four was of that kind.
- A two-column PDF's text layer interleaves the columns line by line, so a sentence the model
  rebuilt is seldom found whole: `p5ef174d25561` kept 0 of 52 text results, `p3ce36904e8e6` 2 of 39.
  A sentence now also counts when its value is in the article and 80% of its consecutive word pairs
  are. Text recall 556 to 593 of 1,004 cells.

## Running

    python kb/experiments/sources.py --out <dir>      # <dir>/folders and <dir>/prepass
    python kb/experiments/ledger.py run --arm no_model --folders <dir> --prepass <dir> --note "why"
    python kb/experiments/ledger.py compare <entry id> <entry id>
    python kb/experiments/ledger.py show

## Ledger on 16 December 2026

17 dev papers with gold cells; the two agent runs cover 12 of them. Kind columns are micro recall
on the primary set. `python kb/experiments/ledger.py show` prints every entry.

| Entry | Models | F1 | Recall | Precision | Spreadsheet | Markup | PDF table | Text | Figure |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `v2-adk-flash-8d8deced06` | gemini-3.8-flash | 0.515 | 0.422 | 0.763 | 0.110 | 0.868 | 0.321 | 0.297 | 0.000 |
| `v2-sdk-opus-0786f5f90f` | claude-opus-5-5 | 0.647 | 0.650 | 0.762 | 0.906 | 0.967 | 0.321 | 0.579 | 0.027 |
| `grid-cells-26e6f3e3f4` | none | 0.461 | 0.494 | 0.743 | 1.000 | 1.000 | 0.030 | 0.015 | 0.000 |
| `pdf-rules-65194cda4e` (nearest 4 header lines) | none | 0.077 | 0.095 | 0.173 | 0.014 | 0.000 | 0.540 | 0.017 | 0.000 |
| `pdf-rules-9c18ec77b2` (+ spanning group headers) | none | 0.081 | 0.099 | 0.180 | 0.014 | 0.000 | 0.601 | 0.016 | 0.000 |
| `pdf-rules-9b467d6b1f` (+ structural table header) | none | 0.102 | 0.123 | 0.223 | 0.010 | 0.000 | 0.906 | 0.034 | 0.000 |
| `no-model-8ec6ed977e` (grid cells + PDF rules) | none | 0.523 | 0.600 | 0.585 | 1.000 | 1.000 | 0.920 | 0.049 | 0.000 |
| `figure-rules-77dc66bbce` | none | 0.045 | 0.038 | 0.305 | 0.000 | 0.000 | 0.000 | 0.000 | 0.306 |
| `no-model-figures-f0e42c4dc4` (+ figure rules) | none | 0.532 | 0.634 | 0.586 | 1.000 | 1.000 | 0.920 | 0.049 | 0.306 |

On the 12 shared papers the no-model readers are not separable from either agent on macro F1.
`no-model-8ec6ed977e` is -0.15 against the Opus agent (95% interval -0.36 to +0.05) and -0.02 against
the Flash agent (-0.19 to +0.17); with figure rules, `no-model-figures-f0e42c4dc4` is -0.14 against
the Opus agent (-0.34 to +0.07).

What this says:

- Spreadsheets and markup tables need no model to read. The agents lost up to 89% of spreadsheet
  cells doing by hand what the parser does exactly.
- PDF tables need no model for most cells either. Geometry rules over the text layer read 91% of
  PDF table results, against 32% for both agents. Two changes carried it from 54%: group headers
  that span several columns (+6 points), and taking the table header as the block of lines above
  the first data row, not the lines nearest each row (+31 points). These rules were tuned on the
  dev papers; the held-back papers will say how much of it holds.
- Many figures are drawn as text: the audit found 1,661 of the 2,753 gold figure values in the
  text layer.
  Taking every number above a figure caption reads 31% of figure results (the Opus agent read 3%),
  with no labels and without telling axis ticks from data, so its precision is 0.31. The rest
  are pixels and need a model that sees the page.
- No rule reads results in running text (5%). The Opus agent reads 58% of them. This is where a
  model earns its place.
- The no-model reader's precision is low because it emits every cell, and 27% of gold cells are
  settings, counts and other values outside the primary set. Saying which cells are results, and
  what they measure, is the other job for a model.
