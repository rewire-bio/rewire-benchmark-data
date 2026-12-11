# Parser pre-pass

A deterministic parser read every file in paper/ before you started. Its output is in this folder.

## prepass.json

`floor` lists the inventory floor: every item your inventory must cover (protocol 2.2). Each entry
has a `floor_id` and a `kind`:

- `file`: one file in paper/ (`file`, `format`, `sha256`; PDFs also give `pages`).
- `sheet`: one spreadsheet sheet, or one CSV or TSV file (`file`, `sheet`, `hidden`, `size`).
- `markup_table`: one JATS `table-wrap` table or one HTML `<table>` (`file`, `table_id`, `label`, `size`).
  `has_grid: false` means the table-wrap holds no `<table>` element (for example a table given only as an image).
- `supplementary_entry`: one JATS `supplementary-material` entry (`file`, `entry_id`, `label`, `href`).
- `pdf_caption`: a text-layer line in a PDF that starts "Table N", "Supplementary Table N" or
  "Extended Data Table N" (`file`, `page`, `label`, `line`). It maps to the `pdf_table` item for
  that table, or is `not-transcribed` with reason `caption-reference-only` if it is a cross-reference.

`size` gives `rows`, `cols`, `valued_cells` and `data_cells`. A table with more than 2,000 data
cells, or a paper over its cap, has `sampled_addresses` (`Sheet!A1` for sheets, `r{row}c{col}`
for markup tables) and `sampling_fraction`. Label only those cells.

## grid.jsonl

One line per valued cell of every `sheet` and `markup_table` floor item:

| field | meaning |
|---|---|
| `floor_id` | the table this cell belongs to |
| `locator` | the cell locator of protocol 3.1 or 3.2; copy it unchanged into your cell records |
| `stored` | the stored value (spreadsheets), else null |
| `number_format` | the spreadsheet number format, else null |
| `display` | the displayed string |
| `value` | the printed value with any footnote marker split off |
| `marker` | the footnote marker, or null |
| `role` | `header`, `stub` or `data`; label only `data` cells |
| `row_labels` | the row label cells, outermost first (block label, then stub cells left to right) |
| `column_headers` | the header cells above, top to bottom |

Role rule: header rows are the rows in `<thead>`, or, without markup, the leading rows before the
first row whose valued cells are at least half numeric. Stub columns are the leading columns left of
the first column whose body cells are at least half numeric. A body row with one valued cell, in
the first stub column or spanning the whole width, is a block label row. If a role or label is
wrong for a cell, label the cell anyway and add `parser-grid-error` (protocol 4.0).

Block ranges (protocol 10.3) use sheet rows and column letters for sheets, and the `row` and `col`
of the locator for markup tables.
