# Intake for issue #568

Add discovered model PALM: PALM: per-residue InterPro domain, site and repeat annotation protein language model

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-04. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-568-20261204-model-palm` (model, depth tier 2)

## Sources

- https://github.com/WGLab/PALM: `intake-568-20261204-source-github-wglab-palm-protein-annotation-with-a-language-model-p`, SHA-256 7ad8eb3d8ff8820b5f48e9f9ab09de089c6a14565e1810386cb1b081b5c7171f, text/html
- https://huggingface.co/Wangwpi/PALM: `intake-568-20261204-source-wangwpi-palm-hugging-face`, SHA-256 7179763e6d6da3739fe28df626135cda0d4542cf420f362db8edc657bfb07456, text/html
- https://www.biorxiv.org/content/10.64898/2026.11.03.764008v1: not opened (HTTP 429)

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
| PALM | version |   | No |
| PALM | access | Code at https://github.com/WGLab/PALM. Weights at https://huggingface.co/Wangwpi/PALM. | Yes |
| PALM | licence | Code MIT; weights MIT per the model card. Data has no separate licence. | Yes |
| PALM | training_data | A 2.3 million held-out protein set, InterPro labels, UniRef50 and ClinVar (all unverified). | No |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 9877 | 11845 | 31001 | 6985 | 0 | 3 | $0.0063 |
| claude-sonnet-5-5 | 4 | 17497 | 0 | 1793 | 0 | 0 | $0.0617 |
| Total | | | | | | | $0.0680 |
