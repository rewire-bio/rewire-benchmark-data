# Extraction experiments

One place to try extraction methods against the dev gold (`kb/gold/dev`) and keep what was learned.

| File | What it is |
|---|---|
| `ledger.py` | Runs an arm on every dev paper, scores it with `kb/gold/score.py`, and appends an entry to `ledger.jsonl`. Also compares two entries with a paired paper-level bootstrap. |
| `ledger.jsonl` | The record. One line per run. Entries are never rewritten; a changed arm is a new entry. |
| `arms/grid_cells.py` | Every data cell of every spreadsheet, CSV, JATS and HTML table, from the pre-pass grid. No model. |
| `arms/pdf_rules.py` | PDF tables read from the text layer by geometry. No model. |
| `arms/no_model.py` | The two above together. |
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

## Running

Source folders come from `kb/model_extract/build_source_folders.py --fetch-release` (branch
`model-extract`), one folder per paper id; the pre-pass from `kb/gold/grid.py`.

    python kb/experiments/ledger.py run --arm no_model --folders <dir> --prepass <dir> --note "why"
    python kb/experiments/ledger.py compare <entry id> <entry id>
    python kb/experiments/ledger.py show

## Ledger on 16 December 2026

17 dev papers with gold cells; the two agent runs cover 12 of them. Kind columns are micro recall
on the primary set.

| Entry | Models | F1 | Recall | Precision | Spreadsheet | Markup | PDF table | Text | Figure |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `grid-cells-26e6f3e3f4` | none | 0.461 | 0.494 | 0.743 | 1.000 | 1.000 | 0.030 | 0.015 | 0.000 |
| `pdf-rules-2ff9acf161` | none | 0.077 | 0.095 | 0.173 | 0.014 | 0.000 | 0.540 | 0.017 | 0.000 |
| `no-model-23101f22ff` | none | 0.495 | 0.568 | 0.557 | 1.000 | 1.000 | 0.550 | 0.032 | 0.000 |
| `v2-adk-flash-8d8deced06` | gemini-3.8-flash | 0.515 | 0.422 | 0.763 | 0.110 | 0.868 | 0.321 | 0.297 | 0.000 |
| `v2-sdk-opus-0786f5f90f` | claude-opus-5-5 | 0.647 | 0.650 | 0.762 | 0.906 | 0.967 | 0.321 | 0.579 | 0.027 |

On the 12 shared papers the no-model reader is 0.19 F1 below the Opus agent (95% interval -0.38 to
-0.02) and not separable from the Flash agent (-0.06, interval -0.22 to +0.11).

What this says:

- Spreadsheets and markup tables need no model to read. The agents lost up to 89% of spreadsheet
  cells doing by hand what the parser does exactly.
- A first set of geometry rules reads 54% of PDF table cells, against 32% for both agents. The
  misses are spanning group headers, tables that continue over a page, and non-numeric cells.
- No rule reads results in running text (3%) or numbers printed inside figures (0%). The Opus agent
  reads 58% of text results. This is where a model earns its place.
- The no-model reader's precision is low because it emits every cell, and 27% of gold cells are
  settings, counts and other values outside the primary set. Saying which cells are results, and what they measure, is the other job for a model.
