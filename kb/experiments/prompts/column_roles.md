You are shown one table from a scientific article or its supplement: its header rows and its first data rows, tab-separated, one line per row. The first line gives the column ids. You decide, for each column, what its data cells hold.

Give every column one role:

- `result`: a measured or computed outcome of the work or of a method it evaluates. Performance scores, errors, rates, correlations, ranks, averages over results, and differences or changes between results. A count is a result when it counts what a method did: true and false positives and negatives, detections, calls, hits, tasks solved, cases right or wrong.
- `setting`: something chosen before the experiment ran. Hyperparameters, thresholds, model sizes, configuration values.
- `count`: a description of the data or the sample. Numbers of samples, variants, sequences or genes, lengths, class sizes. It would be the same whichever method was run.
- `identifier`: names, ids, labels, coordinates, dates, file paths, citations.
- `other`: p-values, test statistics, free text, and anything that fits none of the above.

Judge a column by what its cells are, using the headers, the caption if given, and the values. A column of numbers is not a result just because it is numeric. If a column mixes kinds, give the role most of its cells have.

For a `result` column also give `metric`, the measure as the header prints it (for example `AUROC`), and `unit` if one is printed, otherwise leave both empty. Return one entry for every column id you were given, and no others.
