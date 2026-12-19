# Intake for issue #590

Add discovered method DECONVersation: Bulk RNA-seq cell-type deconvolution using scFM embeddings and NNLS

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-07. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-590-20261207-method-deconversation` (method, depth tier 1)

## Sources

- https://github.com/nygenome/DECONVersation: `intake-590-20261207-source-github-nygenome-deconversation-deconversation-deconvolves-bu`, SHA-256 b0d399824586169f98bb6dd29090fad5445605315783d40974c1dc8c8defdcf9, text/html
- https://zenodo.org/records/22949405: `intake-590-20261207-source-deconversation-datasets-repository-with-bulk-data-ground-tru`, SHA-256 72bb746b11331903427010f766252fe5af2f6e713823a310b9a8ff00b9aebfbe, text/html
- https://www.biorxiv.org/content/10.64898/2026.10.02.756356v2: not opened (HTTP 403)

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
| DECONVersation | version | v0.1.0 | Yes |
| DECONVersation | access | Code at github.com/nygenome/DECONVersation; data and containers on Zenodo record 22949405 (about 35 GB); users supply th | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 9071 | 3903 | 40004 | 7228 | 0 | 4 | $0.0054 |
| claude-sonnet-5-5 | 4 | 4812 | 10695 | 1276 | 0 | 0 | $0.0259 |
| Total | | | | | | | $0.0313 |
