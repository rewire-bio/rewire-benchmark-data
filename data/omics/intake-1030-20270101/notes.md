# Intake for issue #1030

Add discovered model MetaAlign: MetaAlign: multimodal microbiome foundation model for host phenotype prediction

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2027-01-01. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-1030-20270101-model-metaalign` (model, depth tier 3)

## Sources

- https://www.biorxiv.org/content/10.64898/2026.12.04.771530v1: `intake-1030-20270101-source-metaalign-a-multimodal-foundation-model-for-microbiome-repre`, SHA-256 0bf2b9bb27d0af8bd5f56ee8b670fb07e65159f1a2e731ca14b3a628a2169b9f, text/html
- https://www.biorxiv.org/content/10.64898/2026.12.04.771530v1.full.pdf: `intake-1030-20270101-source-www-biorxiv-org-content-10-64898-2026-12-04-771530v1-full-pd`, SHA-256 d526fa6d3116f555705fec7e5a2ec805358d14cf08f98078bed529776a0c9a79, application/pdf
- https://www.alphaxiv.org/abs/10.64898/2026.12.04.771530: `intake-1030-20270101-source-metaalign-a-multimodal-foundation-model-for-microbiome-repre-2`, SHA-256 18baa3ce4c01f6a2433edd45341872b38d2c4eb68576a04433f5f632c5f832c9, text/html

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
| MetaAlign | version |   | No |
| MetaAlign | access | not found (unverified) | No |
| MetaAlign | licence |   | No |
| MetaAlign | training_data | 21,024 human gut metagenomic samples | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 9396 | 11544 | 30660 | 7055 | 0 | 3 | $0.0062 |
| claude-sonnet-5-5 | 4 | 16030 | 0 | 1328 | 0 | 0 | $0.0534 |
| Total | | | | | | | $0.0596 |
