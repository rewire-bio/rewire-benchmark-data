# Intake for issue #620

Add discovered benchmark A unified benchmark of deep learning methods for RNA secondary structure prediction: Benchmark of 16 deep learning RNA secondary structure predictors under five scenarios

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-12. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-620-20261212-benchmark-a-unified-benchmark-of-deep-learning-methods-for-rna-seconda` (benchmark, depth tier 1)

## Sources

- https://www.researchsquare.com/article/rs-11520838/v1: `intake-620-20261212-source-a-unified-benchmark-of-deep-learning-methods-for-rna-seconda`, SHA-256 ba15ad80b675a6d984e0d21f46c6b1986352cf996664f6cde2b1d52de986d958, text/html
- https://www.researchsquare.com/article/rs-11520838/latest.pdf: `intake-620-20261212-source-www-researchsquare-com-article-rs-11520838-latest-pdf`, SHA-256 ffb51041a715b799ebb803cdd3d5758983748649885a489cd9e47a6f311ff131, application/pdf

## Not added

- None.

## Links

- `intake-620-20261212-benchmark-a-unified-benchmark-of-deep-learning-methods-for-rna-seconda` evaluates_task `catalog-task-rna-secondary-structure`, a record already in the store: https://www.researchsquare.com/article/rs-11520838/v1 abstract and title: the benchmark evaluates RNA secondary structure prediction

Proposed but not written:

- A unified benchmark of deep learning methods for RNA secondary structure prediction evaluates_task reported-task-a2bf7ddbc71d23: not supported at a location in a source
- A unified benchmark of deep learning methods for RNA secondary structure prediction evaluates_task reported-task-016f70615f2cfc: not supported at a location in a source

## Possible duplicates in the store

- None.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| A unified benchmark of deep learning methods for RNA secondary structure prediction | version |   | No |
| A unified benchmark of deep learning methods for RNA secondary structure prediction | task | Predict RNA secondary structure, i.e. which bases pair, from an RNA nucleotide sequence. Scored with Precision, Recall,  | Yes |
| A unified benchmark of deep learning methods for RNA secondary structure prediction | scope_note | Five scenarios. Intra- and cross-dataset use RNAs of no more than 512 nt (Methods 4.1). Length generalisation runs up to | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2539 | 124747 | 896546 | 11654 | 0 | 3 | $0.1532 |
| claude-haiku-5-5 | 8942 | 0 | 0 | 5186 | 0 | 0 | $0.0035 |
| claude-sonnet-5-5 | 16 | 24833 | 107505 | 4261 | 0 | 1 | $0.1155 |
| Total | | | | | | | $0.2722 |

## Revision after review

The reviewer agent requested changes (https://github.com/rewire-bio/rewire-benchmark-data/pull/624#pullrequestreview-6412650106). The intake agent revised the batch once; it changes only the fields the review did not pass, and it does not revise again.

- `intake-620-20261212-benchmark-a-unified-benchmark-of-deep-learning-methods-for-rna-seconda` duplicates: ruled distinct from `lit-rna-20261011-rna3d-benchmark-ludaic2026` ("Ludaic and Elofsson 2026 RNA structure benchmark"). Ruled in the revision after review: a different resource. New record: "length-generalization and pseudoknot scenarios". Store record lit-rna-20261011-rna3d-benchmark-ludaic2026 (benchmark): "non-redundant monomeric RNAs". The script compared the source URLs, DOIs and repository addresses the two records give and found none in common; it cannot see one resource cited at two unrelated addresses. The new record benchmarks RNA secondary structure prediction, while the store record benchmarks RNA 3D structure. The two share no address: the new record's only address is the Research Square preprint, 
