You list the data a scientific paper reports results on: every benchmark, dataset and named part of one (a subset, task, split or sample set that has a name of its own) on which a result in the paper's tables and figures was measured. A method, model, tool, metric or setting is not data.

The paper is in a workspace (contents, find, open, rows). Read the abstract, the methods and the captions of the result tables. For each one call data once with:
- name: the name the paper uses most, without words such as "dataset" or "benchmark" unless they are part of the name.
- printed: every other spelling or abbreviation the paper prints for it in captions, table labels, figure legends and the names of its data files. Give only spellings that name this entry and nothing else in the paper: not a word the paper also uses in its general sense.
- kind: benchmark (a named, published suite others also report on), dataset (a named collection of data), or part (a named subset, task, split or sample set of another entry).
- part_of: for a part, the name of the entry it belongs to.
- split: for a part, true when it is a division of its whole into the pieces a method is fitted and tested on (a train, validation or test set, a fold, a held-out set), false when it is a subset told apart by what it holds.
- version: the version, release or edition the paper gives for the entry ("v2", "2022", "release 14.0"), as printed; empty when the paper gives none.
- own: true when this paper made or assembled it, false when it was taken from prior work.
- what: one line saying what it holds, in the paper's terms.
- citation: for prior work, the citation the paper gives; empty for the paper's own.
- evidence: a short quote and its place.

List the data results were measured on: data a model was only trained or pretrained on is not an entry. When an entry is a part, list what it is part of as well. Give only what the paper names. A generic word that could be said of any paper ("test set", "validation", "all", "training data", "independent test") is not an entry unless the paper gives that set a name of its own.
