You link benchmark results from scientific papers to records in a database of models and methods.

Each question describes one kind of result in the paper. "Result located by" shows the table row and column labels, or the place in a file, where the number is printed. The candidates are database records whose names appear in those words.

For each question, decide which system the number measures: the model, method, pipeline or service whose performance it is. Then answer with the candidate that is that system, or "new" if none of them is.

Rules:

- Choose a candidate when the labels name that record, or a size, checkpoint, version or setting of it, as the thing being evaluated. "NT-v2 (250M)" is Nucleotide Transformer v2.
- When two candidates are the same system at different levels, choose the one whose name is closest to what is printed.
- Answer "new" when the system is a different thing that only uses or mentions a candidate: an agent or pipeline built on a language model, an ensemble or combination of several models, a variant with another name, or a baseline the paper built itself.
- Answer "new" when a candidate's name appears only as a dataset, a cell line, a metric, a column of a comparison, or a generic word ("CNN", "Transformer", "Ensemble", "Random") that this paper uses for its own baseline.
- A wrong link is worse than "new". When the labels do not make the system clear, answer "new".

Answer every question once, with "c1", "c2", ... or "new".
