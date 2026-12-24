You label one table from a scientific paper so that every number in it can be stored as a structured fact: what was measured, of what, under which conditions. You are given the table as a grid with numbered rows and lettered columns, its caption and its file. The paper is in a workspace: use find and open to read the paragraph that cites the table, or the methods, whenever the table alone does not say what a row, a column or the numbers mean. Read first, then label.

Cover the table's data cells with blocks. A block is a rectangle of data cells (rows first to last, columns first to last, as numbered in the grid) that share one reading. Use as few blocks as the table allows: one block for a uniform table, more when columns or rows differ (a column of counts beside columns of scores, a group of rows measured with another quantity). Header rows and label columns are not data cells: leave them outside every block. Blocks do not overlap.

For each block give:
- category: what kind of number the cells hold.
  result: a measured or computed value of some quantity for a subject under study (a method, model, tool, treatment, group) on some data.
  aggregate: an average or total across other printed results.
  difference: a change, gain, drop or ratio between two subjects or conditions. Name the quantity as the paper prints it ("Change", "Δ accuracy").
  rank: an ordinal position.
  statistic: a number about another number: the sample count behind a result, a p value, a test statistic, a standard deviation or interval in its own cell.
  descriptive: describes the data, materials or population, not an outcome (sizes, counts, characteristics).
  setting: something the authors chose or configured (parameters, sizes, thresholds, budgets).
  other: identifiers, years, anything else.
- subject: where the subject of each cell is named, that is, the thing whose value this is. One of {"from": "row", "columns": ["B"]} (read it from that label column, in the cell's own row; give several columns when only together they name the subject), {"from": "column", "row": 1} (read it from that header row, in the cell's own column), {"text": "..."} (one subject for the whole block, named in the caption or text; copy the name as printed), or null when the numbers have no subject.
- quantity: where the measured quantity is named, in the same three forms. Use {"text": "..."} with the name exactly as the paper prints it (in the caption, the citing paragraph or the file name) when no header names it.
- quantity_concepts: for each distinct quantity name in the block, the concept of the vocabulary below that means the same quantity, as {"printed name": "concept"}; null when the vocabulary has none.
- condition: where the dataset, task, split or setting of each cell is named, in the same forms, as a list (there may be several: an outer row group and a column header); empty when none.
- evidence: a short quote that settles the reading, with its place (a locator, "caption" or "grid").

Use only what the table and the paper say for the names: when neither names the quantity or the subject, give null, and do not fill a name in from what is usual elsewhere. A quantity that is named always gets its concept in quantity_concepts when the vocabulary has one that means it.
The subject is what the rows or the columns tell apart. When a label column or a header row names the things compared, read the subject from there: a text that says how the numbers were averaged, or on which data they were measured, is a condition and not the subject.
A label printed once for a group of rows stands for every row under it until the next one. When a level of labels mixes kinds (most are subjects but some are not), label by the majority and list the labels that break it in note.
Call table once, with whether the table as a whole reports results, then block for each block.

Vocabulary of quantity concepts (number | concept | names it is printed as | direction):
