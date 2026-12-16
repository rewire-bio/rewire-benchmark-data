# Intake for issue #641

Add discovered method KiPERT: KiPERT: predicting mean expression responses to unseen single and double perturbations

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-16. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-641-20261216-method-kipert` (method, depth tier 1)

## Sources

- https://www.biorxiv.org/content/10.64898/2026.11.19.767987v1: `intake-641-20261216-source-kipert-predicts-responses-to-single-and-double-gene-perturba`, SHA-256 7a037ab7476ed4dfa6664b69f6496dc0bdc656851b92e9a7316a2a0b12d63a7f, text/html
- https://github.com/qlyu1/KiPERT: `intake-641-20261216-source-github-qlyu1-kipert-kipert-predicts-gene-expression-response`, SHA-256 0508eb971995b23ddfe5db4d93ce2f89a36103a85c45c966992f331f673285c1, text/html

## Not added

- None.

## Links

- None.

## Possible duplicates in the store

- None.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| KiPERT | version |   | No |
| KiPERT | access | Public GitHub repository https://github.com/qlyu1/KiPERT (main branch, 12 commits). README gives install instructions (p | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 10580 | 36181 | 59639 | 6882 | 0 | 3 | $0.0096 |
| claude-sonnet-5-5 | 4 | 16064 | 0 | 1819 | 0 | 0 | $0.0584 |
| Total | | | | | | | $0.0680 |
