# Intake for issue #629

Add discovered method DEEPNET-LLM: De novo metabolite structure annotation from MS/MS via GNPS neighbourhood and LLM

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-13. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-629-20261213-method-deepnet-llm` (method, depth tier 3)

## Sources

- https://www.biorxiv.org/content/10.64898/2026.10.28.762558v1: not opened (HTTP 403)
- https://www.biorxiv.org/content/10.64898/2026.10.28.762558v1.full.pdf: `intake-629-20261213-source-www-biorxiv-org-content-10-64898-2026-10-28-762558v1-full-pd`, SHA-256 ce595dea7daf7983a468c1aab1126b1e0b37288da9e4fa92f995530e7bb8c3ba, application/pdf

## Not added

- None.

## Links

- None.

## Possible duplicates in the store

- DEEPNET-LLM against `tgtval-20261009-method-llm-ensemble` ("LLM Ensemble"): distinct, Stored description is 'Algorithmic ensemble over several language-model rankings' and its only source is the AssayBench paper. DEEPNET-LLM predicts metabolite structures from spectra and has a different source (https://www.biorxiv.org/content/10.64898/2026.10.28.762558v1.full.pdf, Introduction and Results: 'propagation neighbourhood of the GNPS molecular community network').

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| DEEPNET-LLM | version |   | No |
| DEEPNET-LLM | access |   | No |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2784 | 46755 | 308055 | 6802 | 0 | 3 | $0.0630 |
| claude-haiku-5-5 | 7658 | 0 | 0 | 2877 | 0 | 0 | $0.0022 |
| claude-sonnet-5-5 | 18 | 8427 | 113282 | 2830 | 0 | 4 | $0.0607 |
| Total | | | | | | | $0.1260 |
