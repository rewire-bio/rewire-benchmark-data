# Intake for issue #480

Add discovered model Bonbon: Bonbon: sequence-only molecular interaction model with emergence and wet-lab claims

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-11-29. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-480-20261129-model-bonbon` (model, depth tier 3)

## Sources

- https://arxiv.org/abs/2611.14504: `intake-480-20261129-source-2611-14504-emergent-biological-capabilities-in-a-foundation`, SHA-256 d65633894b80a556eeda42540cb870ac90e2cf2ac95011586d9698f0c3949a47, text/html
- https://arxiv.org/html/2611.14504v1: `intake-480-20261129-source-emergent-biological-capabilities-in-a-foundation-model-for-m`, SHA-256 ffe82f4d561c8b4e4a5762a5b787fac9e61c083f8397065bd6117b5550583e83, text/html
- https://arxiv.org/pdf/2611.14504: `intake-480-20261129-source-arxiv-org-pdf-2611-14504`, SHA-256 0ce1e57157e1a59422b5ffdc1862f8959c89227b686e3667ed56313c054bd9e5, application/pdf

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
| Bonbon | version |   | No |
| Bonbon | access | Not released. PDF Section 5 (Discussion, Safety and ethics) states: We mitigate this by not releasing model weights or t | Yes |
| Bonbon | licence |   | No |
| Bonbon | training_data | Section 2.2: paired protein-ligand sequences from proprietary screening datasets, enriched with synthetic interaction da | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 3264 | 21577 | 161764 | 8212 | 0 | 3 | $0.0437 |
| claude-haiku-5-5 | 7876 | 0 | 0 | 3295 | 0 | 0 | $0.0024 |
| claude-sonnet-5-5 | 4 | 18639 | 10695 | 1390 | 0 | 0 | $0.0616 |
| Total | | | | | | | $0.1077 |
