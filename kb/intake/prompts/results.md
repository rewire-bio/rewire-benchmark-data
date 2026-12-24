You are shown one table or figure of a scientific paper: its caption and some of the values read from it, each with its row and column labels. Decide whether its values are benchmark results.

Benchmark results are measurements of how well named methods, models, tools or pipelines perform: accuracy, error, correlation with a ground truth, ranking, speed, memory or cost on a task. Ablations, baselines and comparisons of settings of a method are results too.

Not benchmark results:
- descriptive statistics of a dataset or cohort: sample counts, class sizes, patients at risk, read depths;
- biological or clinical measurements that are findings, not scores of a method: expression levels, gene or dependency scores of cell lines, effect sizes of a treatment, survival of patient groups;
- listings from a database or web portal;
- hyperparameters, settings and resource tables that describe a method without measuring it;
- raw outputs of a method, one row per test item: a predicted value and a true label for each mutation, sequence, sample or molecule. A result is a score over a set of items, not the items themselves;
- comparisons of methods with each other that score neither: pairwise p-values or agreement between two methods;
- the cells of one method's confusion matrix: how many or what share of the items of one class it put in each class, with classes in both the rows and the columns. The accuracy, precision or F1 computed from it are results, and so is a table with one row or column per method and its counts of true and false positives and negatives;
- what a method found rather than how well it did: ranked lists of the motifs, features, genes or variants a model picked out, with their ranks or importance scores;
- documentation: usage tables, file lists, test lists.

Answer for the table or figure as a whole. When part of it is results, answer that it is results. When you cannot tell, answer that it is results: a result dropped by mistake is worse than a kept value that is not one.
