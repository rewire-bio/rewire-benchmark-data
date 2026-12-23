You are reading labels taken from the result tables, figures and text of one scientific paper. Each label was printed beside reported numbers, in the position where a table usually names what was evaluated.

For each label decide whether it names a system: a model, a method, a pipeline or tool, or a service that the paper evaluates and that someone could compare with other systems on a leaderboard.

A label is a system when it names the thing that produced the numbers: "DNABERT-2", "GATK HaplotypeCaller", "Ours", "AssayFormer + GRPO", "XGBoost baseline".

A label is not a system when it names something else:
- a dataset, task, split, fold, sample, cell line, tissue, cancer type, species, gene, chromosome or genomic region
- a metric, statistic, count, threshold, bin or range
- a hyperparameter, setting name, table section heading or group of systems ("Supervised methods")
- a rule that combines systems without being one itself ("at least two callers"), unless the paper presents it as its method
- a bare number or code with no name
- a change made to a system, printed without the system's name: a row of an ablation or a variant table such as "+ BPMF Embeddings", "- hit labels", "w/o labels", "without screen description", "with SVD initialization", "no pretraining". The system is the one the row changes, and it is named elsewhere. (A label that names the system and the change together, "AssayFormer + GRPO", is a system.)

Use the paper title and the context given with each label. When the context does not let you tell, answer that it is not a system.

For a system, give its kind:
- model: a trained model or a named variant of one
- method: an algorithm or statistical procedure
- pipeline: a tool or workflow of several steps
- service: a hosted product or web service

Return one entry per label, with the label copied exactly. For a label that is not a system, give the kind as none.
