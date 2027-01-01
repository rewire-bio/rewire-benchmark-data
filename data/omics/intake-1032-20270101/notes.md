# Intake for issue #1032

Add discovered method PCMDM2: Predict metabolite abundances from gut microbiome profiles with phylogeny-informed deep learning

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2027-01-01. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-1032-20270101-method-pcmdm2` (method, depth tier 3)

## Sources

- https://journals.asm.org/doi/10.1128/msystems.01411-26: not opened (HTTP 403)
- https://github.com/GUT-ShiLab/PCMDM2: `intake-1032-20270101-source-github-gut-shilab-pcmdm2-github`, SHA-256 4755d8576849b02339dbb3df012fab2467ea1a6014425c381c2e0173c1321711, text/html
- https://pubmed.ncbi.nlm.nih.gov/43209820/: not opened (bot check page instead of the source ("Checking your browser..."))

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
| PCMDM2 | source |   | Yes |
| PCMDM2 | version |   | No |
| PCMDM2 | access |   | No |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2275 | 11424 | 141984 | 5097 | 0 | 3 | $0.0281 |
| claude-haiku-5-5 | 6730 | 0 | 0 | 2801 | 0 | 0 | $0.0021 |
| claude-sonnet-5-5 | 4 | 3568 | 10695 | 1247 | 0 | 0 | $0.0225 |
| Total | | | | | | | $0.0527 |
