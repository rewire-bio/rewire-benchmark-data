# Intake for issue #485

Add discovered method WhatRes: Score protein structures by apparent resolution and realism from coordinates

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-11-30. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-485-20261130-method-whatres` (method, depth tier 2)

## Sources

- https://github.com/Schymkowitz/WhatRes: `intake-485-20261130-source-github-schymkowitz-whatres-github`, SHA-256 009b27ebe41708ad97843004d13ff3e3f630dccdf7968df440f95318c58dee3c, text/html
- https://github.com/Schymkowitz/WhatRes-paper: `intake-485-20261130-source-github-schymkowitz-whatres-paper-github`, SHA-256 b7748e2edc11d216797e63eba6b47e7031607670eb08c01162bfa74b5dca8899, text/html
- https://www.biorxiv.org/content/10.64898/2026.11.06.764824v2: not opened (HTTP 429)
- https://zenodo.org/records/24015562: `intake-485-20261130-source-whatres-apparent-resolution-and-realism-of-protein-structure`, SHA-256 099345bb03a8097055a82572d66d48b2d6c87fb2d2421827bc061c4a5dca98b5, text/html
- https://zenodo.org/records/24014748: `intake-485-20261130-source-whatres-models-data-and-structures-zenodo`, SHA-256 0b1bc352c1d69f08b9b96f999ea2d6bbad1ec7051bf51a6f0f75cc3e6ebf2e3f, text/html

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
| WhatRes | source |   | Yes |
| WhatRes | version |   | Yes |
| WhatRes | access | GitHub repository https://github.com/Schymkowitz/WhatRes. Install by git clone, then make -C whatres-features, pip insta | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2633 | 17423 | 263829 | 7518 | 0 | 3 | $0.0442 |
| claude-haiku-5-5 | 7464 | 0 | 0 | 3854 | 0 | 0 | $0.0027 |
| claude-sonnet-5-5 | 4 | 5924 | 10695 | 1259 | 0 | 0 | $0.0285 |
| Total | | | | | | | $0.0753 |
