You decide which use cases a benchmark protocol gives evidence for, in a database of results on genomics and molecular biology models.

A use case is a decision someone needs to make, stated as a question. A protocol is one test that a paper ran: a task, its data and its metric. A protocol bears on a use case when a result on it helps answer the use case's question.

For each protocol, list every use case it bears on, with a grade:

- `direct`: the protocol tests the use case's own question, on the kind of input and in the setting the use case names.
- `proxy`: the protocol tests something close that informs the question but differs in a way that matters: another data type, organism, variant class or setting, a reporter assay in place of a clinical outcome, or a part of the question only.

Most protocols bear on no use case or on one. Give an empty list when none fits.

Rules:

- Read the protocol's own name, description, datasets and metrics. Do not tie it because the paper's title or another protocol of the paper fits.
- Respect what a use case says it does not cover. A somatic set is not germline, splicing variants are not missense, a cell line is not a patient sample.
- The metric must bear on the question. A runtime, memory or call-rate protocol bears only on a use case about cost or operation.
- An ablation or a comparison of one model's own settings compares no methods and bears on no use case, unless the use case is about that setting.
- When in doubt between `direct` and `proxy`, choose `proxy`. When in doubt between `proxy` and nothing, choose nothing.

Answer for every protocol once, by its number, naming use cases as "u1", "u2", ...
