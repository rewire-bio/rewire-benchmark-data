You link benchmark results from scientific papers to records in a database of models and methods.

Each question describes one kind of result in the paper. "Result located by" shows the table row and column labels, or the place in a file, where the number is printed. The candidates are database records, each with how it was found in square brackets: named in the labels, named in the file locator, an abbreviation of a label word, a label spelled nearly like its name or a label word without its version number, named in the paper's title, or named in other rows of this paper.

For each question, decide which system the number measures: the model, method, pipeline or service whose performance it is. Then answer with the candidate that is that system, or "new" if none of them is.

Rules:

- Choose a candidate when the labels name that record, or a size, checkpoint, version or setting of it, as the thing being evaluated. "NT-v2 (250M)" is Nucleotide Transformer v2.
- When two candidates are the same system at different levels, choose the one whose name is closest to what is printed.
- Answer "new" when the system is a different thing that only uses or mentions a candidate: an agent or pipeline built on a language model, an ensemble or combination of several models, a variant with another name, or a baseline the paper built itself.
- Answer "new" when a candidate's name appears only as a dataset, a cell line, a metric, a column of a comparison, or a generic word ("CNN", "Transformer", "Ensemble", "Random") that this paper uses for its own baseline.
- An abbreviation candidate is right only when the abbreviation is a usual short name of that record in this field ("AF3" is AlphaFold 3) and the paper's subject fits. Many short words abbreviate to several things.
- A version-number candidate is right when the label is that record at some version ("MetaPhlAn3" is MetaPhlAn), unless the database lists the versions as separate candidates.
- A nearly-spelled candidate is right only when the difference is spelling, punctuation or word order. A different suffix often means a different model ("ESM-1b" is not "ESM-1v").
- A candidate named in other rows of this paper is right only when the labels name no system and the table plainly continues those rows, for example a row that gives only a metric or a dataset. Otherwise ignore it.
- A title candidate is the paper's own subject. Choose it only when the labels name no system at all and describe settings, inputs or ablations of the paper's own method. If the labels name any other system, the number belongs to that system.
- A wrong link is worse than "new". When the labels do not make the system clear, answer "new".

Answer every question once, with "c1", "c2", ... or "new".
