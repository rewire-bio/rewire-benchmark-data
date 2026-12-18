# Intake for issue #571

Add discovered model RIPPLE: RIPPLE: sequence-only RNA foundation model learning nucleotide relations

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-04. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-571-20261204-model-ripple` (model, depth tier 1)

## Sources

- https://research.draconitic.com/paper/8wfvwht5srhqv: `intake-571-20261204-source-ripple-learning-nucleotide-relations-in-an-rna-foundation-mo`, SHA-256 890e78d37f5ef101fe8df48576d222f7b1323b38bef7ef02d1b62507b28a4777, text/html
- https://www.biorxiv.org/content/10.64898/2026.11.23.768763v1: not opened (HTTP 503)
- https://github.com/ABILiLab/RIPPLE: `intake-571-20261204-source-github-abililab-ripple-github`, SHA-256 2c13cd3a133afd167932f8a78810bfc4586296167508e97d44cb7d46b89a5744, text/html

## Not added

- None.

## Links

- None.

Proposed but not written:

- RIPPLE family none: not supported at a location in a source
- RIPPLE variant_of none: not supported at a location in a source
- RIPPLE alias_of none: not supported at a location in a source

## Possible duplicates in the store

- None.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| RIPPLE | version |   | No |
| RIPPLE | access |   | Yes |
| RIPPLE | licence |   | No |
| RIPPLE | training_data | 32.4 million RNA sequences | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 9206 | 7995 | 66894 | 7254 | 0 | 3 | $0.0062 |
| claude-sonnet-5-5 | 4 | 6295 | 10695 | 1801 | 0 | 0 | $0.0348 |
| Total | | | | | | | $0.0410 |
