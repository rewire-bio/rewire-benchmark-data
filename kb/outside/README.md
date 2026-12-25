# Outside benchmark suite

Scores what any method writes for a paper against answer keys curated by other people, step by
step. Three sets, each with tuning (dev) papers and unseen test papers:

| Set | Field | A target is | Name checks | Key |
| --- | --- | --- | --- | --- |
| `metalead` | machine learning results | one reported value | metric, test dataset | MetaLead annotations (academic use only) |
| `enzyme` | enzyme kinetics | one Km, kcat or kcat/Km of a key row | which constant, substrate, variant | expert key of the Enzyme Co-Scientist golden benchmark, via the Scientific Table Generation benchmark |
| `gwas` | genetic associations | one catalogued association, found by its variant id | p value, effect size | GWAS Catalog |

The keys and the papers are not in this repository. `OUTSIDE_BENCH` names a JSON file that maps each
set to the folder holding its key, split and papers.

    OUTSIDE_BENCH=<file> python kb/outside/outside_score.py --pred <predictions dir>            # dev papers
    OUTSIDE_BENCH=<file> python kb/outside/outside_score.py --pred <dir> --split test --label "what was run"
    python kb/outside/adapt_pipeline.py <set> <pipeline root> <predictions dir>          # rows from a pipeline root

A method writes one JSON line per row to `<predictions dir>/<set>/<paper id>.jsonl`; `scoring.py`
gives the row format and the steps. A test score prints totals and per-paper means only and is
appended to `test-runs.jsonl` beside the `OUTSIDE_BENCH` file. Tune on dev papers; a set's test
papers are for a run on a commit fixed beforehand.

Limits. Precision is a floor in every set, because each key leaves out results on purpose. A key
value its curators computed and the paper does not print counts as not found for every method. For
`gwas` the second table covers only the variants printed in the article given to the method; the
rest of the catalogue's rows come from supplementary files.
