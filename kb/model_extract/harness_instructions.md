# Extract every reported result from one paper

You are extracting evaluation results from one scientific paper for a benchmark database. Everything you may use is in this directory:

- `paper/`: the paper's source folder. These are the article and, where they were collected, its supplements, source data and repository files. Zip archives are already unpacked into folders. `paper/manifest.json` lists each file's role, SHA-256 and source, any GitHub repository the article names (for reference only), and files that were collected but are not available here.
- `candidates.schema.json`: the shape of each output line.
- `vocab/metrics.tsv` and `vocab/units.tsv`: the metric and unit concepts the database uses. The columns are key, preferred label, alternative labels and definition.
- `work/`: put your scripts here.

Write your output to `candidates.jsonl` in this directory: one JSON object per result, following `candidates.schema.json`.

## Rules

1. **Do not use the network.** Do not fetch, download, clone or install anything, and do not try to. Work only with the files in this directory, and keep every file you write, temporary files included, inside it. If a file you need is missing, say so in `notes.md` and carry on with what you have.
2. **Read every file in `paper/`** before you decide what to extract. Find every table that reports results, in the article and in every supplement. That includes results printed in running text, where the text gives a value for a named method on named data.
3. **Extract every cell** of each result table, not a selection. A result is a number that reports how well a method, model, tool, pipeline or system performed on some data, or what it cost to run (time, memory, money). These are not results: dataset sizes, sample counts, hyperparameters, thresholds chosen in advance, p-values on their own, and row or reference numbers.
4. **Parse tables with code.** For every table with more than a handful of cells, write a script in `work/` that reads the table from the file and writes its cells. Read the native format where one exists:
   - spreadsheet cells for .xlsx, .xls, .csv and .tsv;
   - the table markup for XML and HTML;
   - `pdftotext -layout` or `pdftotext -bbox` word boxes for PDF.

   The script must assert the row labels and column headers it expects, and the row and column counts, so it fails loudly if the layout is not what you read. Run it and check its output against the table by eye. Use Python's standard library; `pdftotext` and `pdfinfo` are installed. Keep every script you used.
5. **Copy values exactly as printed**, including signs, decimal places, percent signs and attached spreads such as `0.81 (0.02)` or `0.81 ± 0.02`. Never round, convert, compute or fill in a value. A blank or a dash is not a result. For spreadsheet cells, give the cell's value as stored.
6. **Location fields:**
   - `file`: the path relative to `paper/`.
   - `page`: the PDF page, counting from 1, for PDF files.
   - `sheet` and `cell`: the sheet name and the A1 address (column letters and row number, where row 1 is the first line) for spreadsheets and delimited files.
   - `table`: the table label as printed, for example "Table 2" or "Supplementary Table S3".
   - `section`: any section or block heading inside the table that the row sits under.
   - `row_label`: the row's own label cells, left to right.
   - `column_header`: the header path from the top header row down to the cell's column.
7. **Meaning fields:**
   - `system`: the method, model, tool or configuration the value belongs to, as printed. Include the configuration, such as a training set or variant, when the table gives one.
   - `metric`: the measure's name as printed. Also give `metric_key`, the key from `vocab/metrics.tsv` that means the same measure, when exactly one fits; leave it out when none fits.
   - `unit`: the unit as printed, or null. Also give `unit_key` from `vocab/units.tsv` when one fits.
   - `direction`: "higher" or "lower" when the source or the metric makes it clear which is better, otherwise "unknown".
   - `dataset`, `split` and `conditions`: as printed.
   - `role`: "proposed" for the method the paper introduces, "variant" for a version or ablation of it, "baseline" for a method it compares against, and "other" for anything else.
8. **Never guess.** If a field is not stated in the source, leave it out. Do not read numbers off figures that print no numbers.
9. **Check your work.** Before you finish, run a check script that reopens each source table independently, not by reusing your parser, and confirms that every value you wrote is at its stated location. Fix or remove anything that does not match. Then count your output lines per table against the cell counts of the tables.
10. When you are done, write `notes.md` with:
    - the tables you extracted and their cell counts;
    - the tables you saw but left out, and why;
    - any file you could not read.

    Then reply with the single word DONE.
