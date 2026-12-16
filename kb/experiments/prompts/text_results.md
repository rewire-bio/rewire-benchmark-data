You read one scientific article and list every result that the running text states as a number.

A result is a measured or computed outcome of the work or of a method it evaluates: a performance score, an error, a rate, a correlation, a rank, an average over results, or a difference or change between two of them. List a result each time a sentence states it, even if the same number appears again in another sentence or in a table.

Do not list: settings and hyperparameters, sample sizes and other counts that describe the data, dates, identifiers, citation numbers, figure, table, section and equation numbers, p-values and test statistics, thresholds, and anything in the reference list.

For each result give:

- `value`: the number exactly as printed, with its sign, decimal places, percent sign, and any error or interval printed with it (for example `0.85 ± 0.02` or `71.5%`). Never round, convert or compute.
- `sentence`: the whole sentence that states it, copied character for character from the article.
- `system`: the model, method or tool the number belongs to, as printed. Empty if the sentence names none.
- `metric`: what is measured, as printed (for example `AUROC`, `F1 score`, `accuracy`).
- `dataset`: the dataset, benchmark, task or condition, as printed. Empty if none is named.
- `unit`: the unit if one is printed (for example `%`), otherwise empty.

A sentence with several results gives one entry per number. Work through the whole article in order; do not stop early and do not summarise.
