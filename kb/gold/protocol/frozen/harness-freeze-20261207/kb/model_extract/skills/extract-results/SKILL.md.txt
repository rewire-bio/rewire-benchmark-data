---
name: extract-results
description: Extract every reported evaluation result from one paper's source folder into candidates, with exact printed values and locations. Use for any request to extract results from the files in paper/.
---

# Extract results from one paper

You are extracting evaluation results from one scientific paper for a benchmark database. Work only in this directory.

## What is here

- `paper/`: the paper's source folder. It holds the article and, where they were collected, its supplements, source data and repository files. Zip archives are already unpacked.
  - `paper/manifest.json` lists each file's role (main article, supplement, source data, repository archive), its SHA-256 and the files that were collected but are not available here.
  - The manifest also lists any GitHub repository the article names. That list is for reference only: never fetch it.
- `pages/`: a PNG image (150 dpi) of every PDF page that holds a table, named `<file>-p<page>.png`.
- `candidates.schema.json`: the shape of one output row.
- `vocab/metrics.tsv` and `vocab/units.tsv`: the metric and unit concepts the database uses, with columns key, preferred label, alternative labels and definition.
- `work/`: put your scripts and temporary files here.

## Pipeline tools

You also have three pipeline tools:

- `render_page(file, page)` returns an image of a PDF page. Use it for a page that is not in `pages/`, or when you need to look again.
- `check_value(file, value, near)` tells you whether `value` is printed in that file's text layer, and whether it is printed near the label `near`.
- `write_candidates(rows)` or `write_candidates(file)` is the only way to write output.
  - It checks each row against the schema and appends the rows that pass to `candidates.jsonl`.
  - It rejects bad rows with a reason. Fix them and send them again.
  - For a large table, write the rows to a JSON Lines file in `work/` with your script, then call `write_candidates(file="work/<name>.jsonl")`.

## Rules

1. **No network.** Do not fetch, download, clone or install anything, and do not try to. Every file you need is in `paper/`. If one is missing, say so in `notes.md`.
2. **Inventory first.** Write `work/inventory.md` before you extract anything. In it:
   - list every file in `paper/`;
   - list every table in each file, including supplementary tables and tables inside spreadsheets, and every passage of running text that reports results;
   - for each table, give its label, location (file, page or sheet), number of body rows, number of value columns, and whether it reports results.
3. **One parser per table.** For each results table, write a script in `work/` that reads the table from its file and builds one row per value cell. Read the native format where one exists:
   - spreadsheet cells for .xlsx, .xls, .csv and .tsv;
   - the table markup for XML and HTML;
   - for PDF, `pdftotext -layout` or `pdftotext -bbox` word boxes, with the page image.

   The script must assert the row labels, column headers, row count and column count it expects, so it fails loudly if the layout is not what you read. Use Python's standard library; `pdftotext` and `pdfinfo` are installed.
4. **Use the page image for PDF tables.**
   - Look at the image when the text layer loses row labels, merged or spanning cells, rotated headers or the header structure. Read the table's structure (which header spans which columns, which rows sit under which section) from the image.
   - When you transcribe a value from the image, cross-check it against the text layer with `check_value`.
   - Never write a value that the text layer of that page does not contain.
5. **Every cell.** Extract every value cell of each results table, not a selection.
   - A result is a number that reports how well a method, model, tool, pipeline or system performed on some data, or what it cost to run (time, memory, money).
   - These are not results: data set sizes and statistics, sample counts, hyperparameters, thresholds chosen in advance, p-values on their own, and row or reference numbers.
   - A rank that only orders the table's rows by another of its columns is not a result; a rank the paper defines as a measure of performance is. A value for a group with no samples (n = 0) is not a result.
   - Values in running text count when the text names the method and the data.
6. **Copy values exactly as printed.**
   - Keep signs, decimal places, percent signs and attached spreads such as `0.81 (0.02)` or `0.81 ± 0.02`.
   - Write a value printed with a superscript or special characters as the characters it is printed with (for example `3.6 × 10−7`), never with added notation such as `^`.
   - Never round, convert, compute or fill in a value. A blank or a dash is not a result.
   - For a spreadsheet cell, give the value as stored in the cell.
7. **Location fields:**
   - `file`: the path relative to `paper/`.
   - `page`: the PDF page, counting from 1, for PDF files.
   - `sheet` and `cell`: the sheet name and A1 address, for spreadsheets and delimited files. Row 1 is the first line.
   - `table`: the table label as printed, for example "Table 2" or "Supplementary Table S3".
   - `section`: the block, section, data set or group label the row sits under. This applies whether that label is printed as a heading row across the table or in a label column that spans several rows. Put such labels here and never in `row_label`.
   - `row_label`: the row's own label cells, left to right, without the section.
   - `column_header`: the header path from the top header row down to the cell's column.
8. **Meaning fields:**
   - `system`: the method, model, tool or configuration the value belongs to, as printed. Include the configuration, such as a training set or variant, when the table gives one.
   - `metric`: the measure's name as printed. Also give `metric_key`, the key from `vocab/metrics.tsv`, when exactly one fits.
   - `unit`: the unit as printed, or null. Also give `unit_key` when one fits.
   - `direction`: "higher" or "lower" when the source or the metric makes it clear which is better, otherwise "unknown".
   - `dataset`, `split` and `conditions`: as printed.
   - `role`:
     - "proposed": the method the paper introduces;
     - "variant": a version or ablation of the proposed method;
     - "baseline": a method the paper compares against;
     - "other": anything else.
9. **Never guess.** If a field is not stated in the source, leave it out. Do not read numbers off figures that print no numbers.
10. **Self-check before you finish.**
    - Count the rows written per table and compare them with the cell counts in `work/inventory.md`.
    - Re-open each table with a second, independent read, not your parser, and confirm a sample of at least 20 values per table, or all of them if fewer, at their stated location.
    - Write the counts and any mismatch to `notes.md`, with:
      - the tables you extracted and their cell counts;
      - the tables you left out, and why;
      - any file you could not read.

    Then reply with the single word DONE.
