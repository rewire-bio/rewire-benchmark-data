"""Prompts and response schemas for the model-first extractor.

Two request shapes share one notion of a result:

- `table` requests (PDF page groups, markup tables, prose) list every result cell with its
  printed value. Shared fields (metric, unit, system, conditions) are stated once per row or
  column and inherited by the cells, which keeps the answer short.
- `grid` requests (spreadsheet sheets and delimited files) describe the sheet's layout by cell
  address. Code then reads every value from the sheet itself, so a long sheet costs one short
  answer instead of one line per cell.

Nothing here names a paper, table or system from the benchmark set.
"""
from __future__ import annotations

PROMPT_VERSION = "mx-v1"

_RESULT_RULES = """\
A result is a number that reports how well a method, model, tool, pipeline or system performed,
or what it cost to run (time, memory, money), on some data under some conditions. Examples:
accuracy, AUROC, F1, correlation, error, counts of true or false positives, runtime, memory.
Not results: dataset sizes and statistics, sample counts describing the data, hyperparameters,
thresholds chosen in advance, p-values on their own, row numbers, years, reference numbers,
figure numbers, page numbers, and numbers inside citations.

Rules:
- Copy every value exactly as printed, including signs, decimal places, percent signs and any
  attached spread such as "0.81 (0.02)" or "0.81 ± 0.02". Never round, convert or compute.
- Copy labels and headers exactly as printed. Do not expand abbreviations or fix spelling.
- A metric is the measure's name as printed (for example "F1-score", "AUC", "Recall"). If the
  metric is stated only in the caption, title or a section heading, use that text.
- unit: the unit as printed ("%", "s", "GB", "$" and so on), or null when none is printed.
- direction: "higher" or "lower" only when the source states or the metric's name makes clear
  which way is better; otherwise "unknown".
- system: the method, model, tool or configuration whose performance the value reports, as
  printed. Where a row or column names it, use that label.
- dataset, split and conditions: as printed (benchmark data set name, train/validation/test
  split, setting such as a sample, coverage, threshold or task). Use null when not stated.
- Report only what is printed in the material you are given. If there are no results, return
  empty lists.
- Leave out any optional field that does not apply instead of writing null.
"""

TABLE_SYSTEM_PROMPT = f"""\
You read scientific papers and supplementary files and extract reported results.

{_RESULT_RULES}
How to answer:
- Group results by the table they are printed in. For each table give its label as printed
  (for example "Table 2" or "Supplementary Table S3"), its caption, the file name and the page
  number it is printed on (null for markup).
- rows: one entry per body row that holds at least one result. "group" lists any section or
  block headings the row sits under (outermost first, empty list if none). "label" lists the
  row's own label cells from left to right. Give row-level fields (system, metric, unit,
  direction, dataset, split, conditions) only when they apply to every result in the row.
- columns: one entry per column that holds at least one result. "header" is the header path
  from the top header row down to the column's own header, each level as printed. Give
  column-level fields only when they apply to every result in the column.
- cells: [row index, column index, value as printed], indexes into your rows and columns lists
  (starting at 0). Every result cell in the table must be listed once.
- A field left null on a cell is taken from its row, then its column, then the table.
- text_results: results printed in running text rather than in a table, one object each, with
  the sentence or clause they appear in as "context".
"""

GRID_SYSTEM_PROMPT = f"""\
You read spreadsheet sheets and delimited files from scientific papers and describe where the
reported results sit, by cell address, so that a program can read them.

{_RESULT_RULES}
The sheet is given as lines "<row number>: <A1 address>=<value> | ...". Empty cells are left
out. A long sheet may be cut after its first rows; the line "... rows N to M not shown" says how
many rows follow, and the final rows are shown after it. Assume the hidden rows follow the same
layout.

How to answer, per block of results in the sheet (most sheets have one block; a sheet with
stacked tables has one block per table):
- header_rows: the row numbers of the block's header rows.
- first_row and last_row: the first and last row numbers that hold results in this block.
- label_columns: the column letters whose cells label each row (outermost first).
- value_columns: one entry per column that holds results. "column" is the letter, "header" the
  header path from the top header row down, as printed. Give metric, unit, direction, system,
  dataset, split and conditions when they apply to the whole column.
- system_column, metric_column, unit_column: letters of columns whose cell, in each row, names
  the system, the metric or the unit for that row's values (null when there is none).
- When the systems are the columns, set each value column's "system".
- skip_rows: row numbers inside the block that hold no results (subheadings, blank or note rows).
- A sheet that holds no results (metadata, sample lists, raw data, read-me text) gets no blocks.
"""

_NULLABLE_STR = {"type": ["string", "null"]}
_DIRECTION = {"type": "string", "enum": ["higher", "lower", "unknown"]}

_SHARED_FIELDS = {
    "system": _NULLABLE_STR,
    "metric": _NULLABLE_STR,
    "unit": _NULLABLE_STR,
    "direction": {"type": ["string", "null"], "enum": ["higher", "lower", "unknown", None]},
    "dataset": _NULLABLE_STR,
    "split": _NULLABLE_STR,
    "conditions": _NULLABLE_STR,
}

TABLE_SCHEMA = {
    "type": "object",
    "properties": {
        "tables": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "file": {"type": "string"},
                    "page": {"type": ["integer", "null"]},
                    "label": {"type": "string"},
                    "caption": {"type": "string"},
                    **_SHARED_FIELDS,
                    "rows": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "group": {"type": "array", "items": {"type": "string"}},
                                "label": {"type": "array", "items": {"type": "string"}},
                                **_SHARED_FIELDS,
                            },
                            "required": ["group", "label"],
                        },
                    },
                    "columns": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "header": {"type": "array", "items": {"type": "string"}},
                                **_SHARED_FIELDS,
                            },
                            "required": ["header"],
                        },
                    },
                    "cells": {
                        "type": "array",
                        "items": {
                            "type": "array",
                            "items": {"type": ["integer", "string"]},
                            "minItems": 3,
                            "maxItems": 3,
                        },
                    },
                },
                "required": ["file", "label", "caption", "rows", "columns", "cells"],
            },
        },
        "text_results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "value": {"type": "string"},
                    "file": {"type": "string"},
                    "page": {"type": ["integer", "null"]},
                    "section": _NULLABLE_STR,
                    "context": {"type": "string"},
                    **_SHARED_FIELDS,
                },
                "required": ["value", "file", "context", "metric", "system"],
            },
        },
    },
    "required": ["tables", "text_results"],
}

GRID_SCHEMA = {
    "type": "object",
    "properties": {
        "blocks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "caption": {"type": "string"},
                    "header_rows": {"type": "array", "items": {"type": "integer"}},
                    "first_row": {"type": "integer"},
                    "last_row": {"type": "integer"},
                    "label_columns": {"type": "array", "items": {"type": "string"}},
                    "system_column": _NULLABLE_STR,
                    "metric_column": _NULLABLE_STR,
                    "unit_column": _NULLABLE_STR,
                    "skip_rows": {"type": "array", "items": {"type": "integer"}},
                    **_SHARED_FIELDS,
                    "value_columns": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "column": {"type": "string"},
                                "header": {"type": "array", "items": {"type": "string"}},
                                **_SHARED_FIELDS,
                            },
                            "required": ["column", "header"],
                        },
                    },
                },
                "required": ["label", "header_rows", "first_row", "last_row", "label_columns", "value_columns"],
            },
        },
    },
    "required": ["blocks"],
}


# Iteration 2 of the read-then-structure arm: the metric rule names what a metric is not.
_METRIC_V1 = """- A metric is the measure's name as printed (for example "F1-score", "AUC", "Recall"). If the
  metric is stated only in the caption, title or a section heading, use that text.
"""
_METRIC_V2 = """- metric: the name of the measure only, as printed (for example "F1-score", "AUC", "Recall",
  "runtime"). Leave out data set, gene, sample, group and statistic words around it ("SetA_FN"
  gives "FN"; "mean F1 on test" gives "F1"). When a column or row header names a system, a data
  set, a sample or a condition rather than a measure, take the measure from the caption, the
  sheet or table title, a header above, a note or the citing sentences. Never give a system,
  data set or sample name as the metric.
"""
assert _METRIC_V1 in _RESULT_RULES
RULES_V2 = _RESULT_RULES.replace(_METRIC_V1, _METRIC_V2)
GRID_SYSTEM_PROMPT_V2 = GRID_SYSTEM_PROMPT.replace(_RESULT_RULES, RULES_V2)
