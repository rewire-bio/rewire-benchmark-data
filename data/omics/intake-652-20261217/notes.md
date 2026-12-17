# Intake for issue #652

Add discovered model H2O: H2O: predict spatial transcriptomics and proteomics from H&E histology

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-17. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-652-20261217-model-h2o` (model, depth tier 1)

## Sources

- https://www.biorxiv.org/content/10.64898/2026.04.21.717342v1.full.pdf: not opened (HTTP 429)
- https://www.biorxiv.org/content/10.64898/2026.04.21.717342v2: `intake-652-20261217-source-h2o-a-foundation-model-bridging-histopathology-to-spatial-mu`, SHA-256 6d924dee8472532658d5980ff8d04b7d266e671e50bb1391288de389d70525be, text/html
- https://www.biorxiv.org/content/10.64898/2026.04.21.717342v1: not opened (HTTP 429)

## Not added

- None.

## Links

- None.

Proposed but not written:

- H2O family e1: not supported at a location in a source
- H2O variant_of e1: not supported at a location in a source
- H2O alias_of e1: not supported at a location in a source

## Possible duplicates in the store

- None.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| H2O | source | https://www.biorxiv.org/content/10.64898/2026.04.21.717342v1.full.pdf | No |
| H2O | source |   | Yes |
| H2O | version |   | No |
| H2O | access |   | No |
| H2O | licence |   | No |
| H2O | training_data | 1.3 million paired H&E and spatial transcriptomics patches from 1,229 HEST-1k ST-WSI samples across 25 organs; image enc | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2641 | 26000 | 82855 | 7023 | 0 | 3 | $0.0393 |
| claude-haiku-5-5 | 7483 | 0 | 0 | 1998 | 0 | 0 | $0.0017 |
| claude-sonnet-5-5 | 4 | 16224 | 0 | 1443 | 0 | 0 | $0.0550 |
| Total | | | | | | | $0.0960 |
