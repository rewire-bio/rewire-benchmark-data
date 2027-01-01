# Intake for issue #1021

Add 4 new checkpoints related to ESMFold

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2027-01-01. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-1021-20270101-model-biohub-esmfold2-1-fast-cutoff2025` (model, depth tier 2)
- `intake-1021-20270101-model-biohub-esmfold2-1-cutoff2025` (model, depth tier 2)
- `intake-1021-20270101-model-biohub-esmfold2-1-fast` (model, depth tier 2)
- `intake-1021-20270101-model-biohub-esmfold2-1` (model, depth tier 2)

## Sources

- https://huggingface.co/biohub/ESMFold2.1-Fast-Cutoff2025: `intake-1021-20270101-source-biohub-esmfold2-1-fast-cutoff2025-hugging-face`, SHA-256 5653e1d73e413178d691d2dec115fec7fac31a0a410316b5e074ad68a97d0e42, text/html
- https://huggingface.co/biohub/ESMFold2.1-Cutoff2025: `intake-1021-20270101-source-biohub-esmfold2-1-cutoff2025-hugging-face`, SHA-256 83c051ff1517380d9bed1d6194a72f8e2cc1a8bb9b12b4f5b022941977d9ef50, text/html
- https://huggingface.co/biohub/ESMFold2.1-Fast: `intake-1021-20270101-source-biohub-esmfold2-1-fast-hugging-face`, SHA-256 1cbdd99043948a9f8d529eb386f4fcf23eb9940bd51d86f38e295b673afc127d, text/html
- https://huggingface.co/biohub/ESMFold2.1: `intake-1021-20270101-source-biohub-esmfold2-1-hugging-face`, SHA-256 3c93ee73fcaf0a827bc86e72fc52f9fbd7c568c1029634ee24a524c39fe9b5c7, text/html
- https://github.com/rewire-bio/rewire-benchmark-data/actions/runs/53144929779: `intake-1021-20270101-source-entity-sweep-rewire-bio-rewire-benchmark-data-ed6bbef-github`, SHA-256 9a3ca7a359047a53924768360a39d4aa2f273a4ffc4839dd6f838001617a5d3a, text/html

## Not added

- None.

## Links

- `intake-1021-20270101-model-biohub-esmfold2-1-fast-cutoff2025` family `discovery-model-esmfold2` (ESMFold2), a record already in the store: https://huggingface.co/biohub/ESMFold2.1-Fast-Cutoff2025 Model Details section uses ESMFold2 as the family name and Model Variants table lists this as a variant
- `intake-1021-20270101-model-biohub-esmfold2-1-cutoff2025` family `discovery-model-esmfold2` (ESMFold2), a record already in the store: https://huggingface.co/biohub/ESMFold2.1-Cutoff2025 Model Details section uses ESMFold2 as the family name and Model Variants table lists this as a variant
- `intake-1021-20270101-model-biohub-esmfold2-1-fast` family `discovery-model-esmfold2` (ESMFold2), a record already in the store: https://huggingface.co/biohub/ESMFold2.1-Fast Model Details section uses ESMFold2 as the family name and Model Variants table lists this as a variant
- `intake-1021-20270101-model-biohub-esmfold2-1` family `discovery-model-esmfold2` (ESMFold2), a record already in the store: https://huggingface.co/biohub/ESMFold2.1 Model Details section uses ESMFold2 as the family name and Model Variants table lists this as a variant

Proposed but not written:

- biohub/ESMFold2.1-Fast-Cutoff2025 variant_of e3: not supported at a location in a source
- biohub/ESMFold2.1-Fast-Cutoff2025 family esmfold2-2026-runs-n-poses-method-esmfold2-fast-single-sequence: not supported at a location in a source
- biohub/ESMFold2.1-Cutoff2025 variant_of e4: not supported at a location in a source
- biohub/ESMFold2.1-Cutoff2025 family esmfold2-2026-runs-n-poses-method-esmfold2-fast-single-sequence: not supported at a location in a source
- biohub/ESMFold2.1-Fast family esmfold2-2026-runs-n-poses-method-esmfold2-fast-single-sequence: not supported at a location in a source
- biohub/ESMFold2.1 variant_of e2: not supported at a location in a source
- biohub/ESMFold2.1 family esmfold2-2026-runs-n-poses-method-esmfold2-fast-single-sequence: not supported at a location in a source

## Possible duplicates in the store

- biohub/ESMFold2.1-Fast-Cutoff2025 against `discovery-model-esmfold2` ("ESMFold2"): distinct, The 2.1 cards' Updates paragraph and Model Variants table show these are separately released 2.1 checkpoints with retrained confidence heads, not the ESMFold2 family record.
- biohub/ESMFold2.1-Cutoff2025 against `discovery-model-esmfold2` ("ESMFold2"): distinct, The 2.1 cards' Updates paragraph and Model Variants table show these are separately released 2.1 checkpoints with retrained confidence heads, not the ESMFold2 family record.
- biohub/ESMFold2.1-Fast against `discovery-model-esmfold2` ("ESMFold2"): distinct, The 2.1 cards' Updates paragraph and Model Variants table show these are separately released 2.1 checkpoints with retrained confidence heads, not the ESMFold2 family record.
- biohub/ESMFold2.1 against `discovery-model-esmfold2` ("ESMFold2"): distinct, The 2.1 cards' Updates paragraph and Model Variants table show these are separately released 2.1 checkpoints with retrained confidence heads, not the ESMFold2 family record.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| biohub/ESMFold2.1-Fast-Cutoff2025 | version |   | No |
| biohub/ESMFold2.1-Fast-Cutoff2025 | access |   | Yes |
| biohub/ESMFold2.1-Fast-Cutoff2025 | licence |   | Yes |
| biohub/ESMFold2.1-Fast-Cutoff2025 | training_data |   | Yes |
| biohub/ESMFold2.1-Cutoff2025 | version |   | No |
| biohub/ESMFold2.1-Cutoff2025 | access |   | Yes |
| biohub/ESMFold2.1-Cutoff2025 | licence |   | Yes |
| biohub/ESMFold2.1-Cutoff2025 | training_data |   | Yes |
| biohub/ESMFold2.1-Fast | version |   | No |
| biohub/ESMFold2.1-Fast | access |   | Yes |
| biohub/ESMFold2.1-Fast | licence |   | No |
| biohub/ESMFold2.1-Fast | training_data |   | Yes |
| biohub/ESMFold2.1 | version |   | No |
| biohub/ESMFold2.1 | access |   | Yes |
| biohub/ESMFold2.1 | licence |   | No |
| biohub/ESMFold2.1 | training_data |   | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 10495 | 3331 | 49452 | 11721 | 0 | 5 | $0.0078 |
| claude-sonnet-5-5 | 12 | 28005 | 154864 | 5363 | 0 | 4 | $0.1392 |
| Total | | | | | | | $0.1470 |

## Revision after review

The reviewer agent requested changes (https://github.com/rewire-bio/rewire-benchmark-data/pull/1027#pullrequestreview-6583653589). The intake agent revised the batch once; it changes only the fields the review did not pass, and it does not revise again.

- `intake-1021-20270101-model-biohub-esmfold2-1-cutoff2025` access: dropped the value.
- `intake-1021-20270101-model-biohub-esmfold2-1-fast-cutoff2025` access: dropped the value.
