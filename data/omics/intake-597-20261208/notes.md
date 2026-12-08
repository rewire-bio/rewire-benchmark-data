# Intake for issue #597

Add discovered benchmark RegBench: RegBench: benchmark and deployment framework for regulatory genomics foundation models

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-08. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-597-20261208-method-s2fgrn` (method, depth tier 1)

## Sources

- https://www.biorxiv.org/content/10.64898/2026.12.02.770952v1: not opened (HTTP 403)
- https://github.com/regulatory-genomics/s2fgrn: `intake-597-20261208-source-github-regulatory-genomics-s2fgrn-github`, SHA-256 2fb717a5fcf678c6626bf9ea16a53ec9773a4ce375b6a358443e9865f58747aa, text/html

## Not added

- RegBench: verification: The README does not mention RegBench, a benchmark, DLMs or S2F benchmarking. No source read supports the entity or its description. The s2fgrn page is a GRN package, not RegBench. The bioRxiv preprint could not be checked.
- AlphaGemini: verification did not confirm an area, so the depth tier cannot be set

## Links

- None.

## Possible duplicates in the store

- None.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| AlphaGemini | source |   | Yes |
| s2fgrn | version |   | No |
| s2fgrn | access | repository | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 10943 | 12088 | 43159 | 10616 | 0 | 3 | $0.0083 |
| claude-sonnet-5-5 | 4 | 15890 | 0 | 2104 | 0 | 0 | $0.0608 |
| Total | | | | | | | $0.0691 |
