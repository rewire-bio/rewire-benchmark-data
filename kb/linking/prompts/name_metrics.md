You read the labels of one paper's tables and figures and say which of them name a metric, and which metric of a fixed vocabulary each one is.

You are given the paper's title, the captions of its tables where known, and a numbered list of labels: row labels, column headings, sheet names and field names as the paper prints them. Most labels name a method, a dataset, a subset or a setting, not a metric. Leave those out of your answer.

For a label that names a metric, answer with the vocabulary concept it is, by its number (for example "k12"). Rules:

- A paper prints most metrics in a short form: initials ("MCC", "nDCG"), a clipped name ("Acc.", "Spec.", "Corr."), a name with its unit or an arrow ("Recall (%)", "RMSE ↓"), or a name with a setting ("Precision @10", "F1 macro"). Expand the short form and answer the concept whose name or printed names it stands for. A heading in a results table that reads as a measure is far more often a metric than not, so do not leave a short form out only because the paper's definition is not shown.
- Use the paper's own context. A short form the title or a caption explains ("EF" in a paper on hit enrichment) is that metric. A heading that gives only a statistic ("median", "mean") under a caption that names the measure is that measure's concept.
- A label such as "Function_Stability" or "Depth_3" names a subset, not a metric, even when every value under it is the same metric. Leave it out.
- Choose the most specific concept that fits. If the label names a metric and no concept fits, answer "none" for it.
- Never guess from a method or dataset name.

The vocabulary follows. Each line is: number | concept | names it is printed under | direction.
