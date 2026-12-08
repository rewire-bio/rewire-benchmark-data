# Intake for issue #600

Add discovered method MS-AGG: Learned reranking of MS/MS annotation tool scores for molecular retrieval

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-08. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-600-20261208-method-ms-agg` (method, depth tier 3)

## Sources

- https://arxiv.org/abs/2611.40614: `intake-600-20261208-source-2611-40614-ms-agg-learning-to-aggregate-tandem-mass-spectrom`, SHA-256 1f249e0480c90285f544adeb79d9cd16bc2fe46bf40701b00e28b74890d5ae4f, text/html
- https://arxiv.org/pdf/2611.40614: `intake-600-20261208-source-arxiv-org-pdf-2611-40614`, SHA-256 0bde7dac8d8119fa7ec60acee779913d6aefc8c0a480821b8f22569da0923b3a, application/pdf
- https://github.com/HassounLab/MS-AGG: `intake-600-20261208-source-github-hassounlab-ms-agg-learning-to-aggregate-tandem-mass-s`, SHA-256 27bb16ac7dc44419932ffb3d643ccf64e037864cf7797d35cc2f7b6375951158, text/html

## Not added

- None.

## Links

- None.

## Possible duplicates in the store

- MS-AGG against `bend-method-nt-ms` ("NT-MS"): distinct, The store describes bend-method-nt-ms as a 2.5-billion-parameter Nucleotide Transformer DNA language model from the BEND benchmark. MS-AGG is a mass-spectrometry annotation aggregator; the names only share the letters MS.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| MS-AGG | version |   | No |
| MS-AGG | access | GitHub repository HassounLab/MS-AGG (per issue); weights, features and predictions unconfirmed | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 9554 | 4239 | 39686 | 6375 | 0 | 3 | $0.0051 |
| claude-sonnet-5-5 | 6 | 5437 | 25916 | 1736 | 0 | 1 | $0.0336 |
| Total | | | | | | | $0.0386 |

## Revision after review

The reviewer agent requested changes (https://github.com/rewire-bio/rewire-benchmark-data/pull/603#pullrequestreview-6248814296). The intake agent revised the batch once; it changes only the fields the review did not pass, and it does not revise again.

- `intake-600-20261208-method-ms-agg` duplicates: ruled distinct from `lit-otheromics-20261011-msgwild-model-ms-bart` ("MS-BART"). Ruled in the revision after review: a different resource. New record: "combine annotation-model scores with candidate-level features". Store record lit-otheromics-20261011-msgwild-model-ms-bart (model): "spectrum-to-molecule generation model". The script compared the source URLs, DOIs and repository addresses the two records give and found none in common; it cannot see one resource cited at two unrelated addresses. The two records share no address. MS-AGG is a learned aggregation framework that ranks candidates and keeps the constituent annotation models fixed, while MS-BART is a spectrum-to-m
