# Review another agent's extraction of one paper

Another agent has extracted the evaluation results from one scientific paper. Its output is `candidates.jsonl`, one JSON object per result in the shape described in `candidates.schema.json`. Your job is to check every line against the source, independently.

Everything you may use is in this directory:

- `paper/`: the paper's source folder, with `manifest.json` listing each file's role. Zip archives are already unpacked.
- `candidates.jsonl`: the extraction to review.
- `candidates.schema.json`: the shape of each line.
- `vocab/metrics.tsv` and `vocab/units.tsv`: the metric and unit concepts.
- `work/`: put your scripts here.

The extractor's own scripts are not here. Do not try to reconstruct them; write your own.

## Rules

1. **Do not use the network.** Do not fetch, download, clone or install anything, and do not try to. Work only with the files in this directory, and keep every file you write, temporary files included, inside it.
2. **Re-parse each table yourself.** For every table that `candidates.jsonl` cites, write your own script in `work/` that reads that table from the file in `paper/`. Use:
   - spreadsheet cells for .xlsx, .xls, .csv and .tsv;
   - the table markup for XML and HTML;
   - `pdftotext` text or word boxes for PDF.

   The script must assert the row labels and column headers it expects. Use Python's standard library; `pdftotext` and `pdfinfo` are installed.
3. **Compare every line** with your own parse:
   - the value exactly as printed;
   - its file, page, sheet and cell;
   - the row label;
   - the column header path and section;
   - the system;
   - the metric and its key;
   - the unit;
   - the direction.
4. **Write `reviewed.jsonl`** in the same shape as `candidates.jsonl`:
   - keep each line that is right as it is;
   - correct any line whose value or location is wrong but whose cell exists in the source, by changing the fields to what the source prints;
   - drop any line that is not a result (see below), cannot be found in the source, or duplicates another line.

   A result is a number that reports how well a method performed on some data, or what it cost to run. Dataset sizes, sample counts, hyperparameters and p-values on their own are not results.

   Do not add results the extractor missed; list them in `review.md` instead.
5. **Copy values exactly as printed.** Never round, convert, compute or fill in a value.
6. When you are done, write `review.md` with:
   - the tables you checked;
   - how many lines you kept, corrected and dropped, with the reasons;
   - any result tables or cells the extraction missed.

   Then reply with the single word DONE.
