# Intake for issue #651

Add discovered model Synteract: Sequence-only protein-protein interaction prediction with single-vector retrieval

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-17. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-651-20261217-model-synteract` (model, depth tier 2)

## Sources

- https://synthyra.com/research/blog/synteract-4: `intake-651-20261217-source-synteract-synthyra-research`, SHA-256 09bc61c1f876cf02bbe17c81db6e5122efa9c16b71510acb0e1a0b65fe2434b4, text/html
- https://www.biorxiv.org/content/10.64898/2026.12.06.771465v1: not opened (HTTP 429)
- https://huggingface.co/Synthyra/Synteract: not opened (HTTP 401)
- https://github.com/Gleghorn-Lab/PPI: not opened (HTTP 404)
- https://research.draconitic.com/paper/0vaym445mybva: not opened (HTTP 530)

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
| Synteract | source | https://research.draconitic.com/paper/0vaym445mybva | No |
| Synteract | version |   | No |
| Synteract | access |   | Yes |
| Synteract | licence |   | No |
| Synteract | training_data |   | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 10716 | 12002 | 43240 | 7538 | 0 | 3 | $0.0068 |
| claude-sonnet-5-5 | 4 | 20566 | 0 | 1885 | 0 | 0 | $0.0703 |
| Total | | | | | | | $0.0770 |
