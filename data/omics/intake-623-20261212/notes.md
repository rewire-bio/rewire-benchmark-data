# Intake for issue #623

Add discovered method KnitNet: RNA inverse design via counterexample-guided joint repair (KnitNet)

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-12. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-623-20261212-method-knitnet` (method, depth tier 1)

## Sources

- https://arxiv.org/abs/2611.33812: `intake-623-20261212-source-2611-33812-knitnet-learning-to-search-at-inference-time-for`, SHA-256 7c5a7d5d7a798fe3543c79e7173ebe039418ba8fdfd9112fe5f03e68460b92bb, text/html
- https://arxiv.org/pdf/2611.33812: `intake-623-20261212-source-arxiv-org-pdf-2611-33812`, SHA-256 a94aebb6dc1a90a5be0bc78dea06ff210752b8f7853f6afa9ad2b24b93ff4705, application/pdf
- https://github.com/antonia-panescu/KnitNet: `intake-623-20261212-source-github-antonia-panescu-knitnet-github`, SHA-256 0c27883dbaed13b4240e9ca38677a4c58d80fbfe29774e5626d0e71c73cc12ba, text/html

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
| KnitNet | version | v1 | No |
| KnitNet | access | GitHub repository https://github.com/antonia-panescu/KnitNet. Checkpoint ships as archive parts extracted by install_che | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 9827 | 4505 | 53232 | 6821 | 0 | 3 | $0.0055 |
| claude-sonnet-5-5 | 4 | 5716 | 10695 | 1558 | 0 | 0 | $0.0309 |
| Total | | | | | | | $0.0364 |
