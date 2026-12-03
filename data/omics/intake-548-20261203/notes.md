# Intake for issue #548

Add discovered method CYTAP: Per-cell cytokine response inference from single-cell RNA-seq embeddings

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-03. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-548-20261203-method-cytap` (method, depth tier 3)

## Sources

- https://github.com/CB-postech/CYTAP: `intake-548-20261203-source-github-cb-postech-cytap-github`, SHA-256 368700353330685b15bb7bf47a41248497ae8c408ac745f8c05b21524ebeb457, text/html
- https://www.biorxiv.org/content/10.64898/2026.11.26.769597v1: `intake-548-20261203-source-task-aligned-foundation-model-representations-enable-single`, SHA-256 e676a51232732aeab073c70c9fcee0d9cfb1a7ce4a7f0473c4dbc2e8df1daae5, text/html
- https://github.com/CB-postech/CYTAP-paper: `intake-548-20261203-source-github-cb-postech-cytap-paper-github`, SHA-256 78ef5c0044552c6e9ef06ca569c9bd12e48b8b78bf4749a61c8c45b2682269b6, text/html
- https://doi.org/10.5281/zenodo.24012390: `intake-548-20261203-source-cytap-zenodo`, SHA-256 5650ecb029c7a42c31138ebb0c3aa726840a82306a687f01752c5242f317d51a, text/html

## Not added

- None.

## Links

- None.

## Possible duplicates in the store

- CYTAP against `brca-20261009-method-align-gvgd` ("Align-GVGD"): distinct, Align-GVGD is a variant-classification method built on sequence alignment and physicochemical distance; CYTAP is a single-cell cytokine response method. They share no address or name. The stored record was not looked up, so this ruling rests on the name and general knowledge of Align-GVGD.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| CYTAP | source |   | Yes |
| CYTAP | version |   | No |
| CYTAP | access | pip install git+https://github.com/CB-postech/CYTAP.git. Python 3.9 or later, PyTorch 2.0 or later, GPU optional. Model  | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2409 | 15392 | 146990 | 7166 | 0 | 3 | $0.0361 |
| claude-haiku-5-5 | 8284 | 0 | 0 | 2877 | 0 | 0 | $0.0023 |
| claude-sonnet-5-5 | 4 | 7869 | 10695 | 1984 | 0 | 0 | $0.0406 |
| Total | | | | | | | $0.0789 |
