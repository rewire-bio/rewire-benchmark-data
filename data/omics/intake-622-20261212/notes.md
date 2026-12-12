# Intake for issue #622

Add discovered model CellGemma: Predicting cell gene expression responses to perturbations with CellGemma

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-12. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-622-20261212-model-cellgemma` (model, depth tier 1)

## Sources

- https://huggingface.co/google/cellgemma-e4b: `intake-622-20261212-source-google-cellgemma-e4b-hugging-face`, SHA-256 17016f804541b91fcf9395400c091ec2f17857cbeb9f8543e62193e356bbd984, text/html
- https://blog.google/innovation-and-ai/models-and-research/google-deepmind/cellgemma/: `intake-622-20261212-source-cellgemma-predicting-cell-responses-to-help-accelerate-cance`, SHA-256 be94320409430c706eac9f7a7be4904d5a6e2c468501e7c9360dbb7551010162, text/html
- https://www.marktechpost.com/2026/12/01/google-deepmind-cellgemma-open-model-cell-response/: not opened (HTTP 403)
- https://www.biorxiv.org/content/10.64898/2026.12.06.771668v1: not opened (HTTP 403)
- https://www.biorxiv.org/content/10.64898/2026.12.06.771718v1: not opened (HTTP 403)
- https://github.com/ZhaojieC/cellgemma-bench: `intake-622-20261212-source-github-zhaojiec-cellgemma-bench-every-answer-behind-auditing`, SHA-256 3eb3a2f0aa91b20b0ec6133179ecce2fdc28a058efa2cd9154e8bc04eed5c88a, text/html
- https://ingenix.substack.com/p/modality-fusion-against-a-purpose: not opened (HTTP 403)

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
| CellGemma | version |   | No |
| CellGemma | access | Weights and pretrained decoders are in the Hugging Face repository google/cellgemma-e4b. Decoders are under decoders/<da | Yes |
| CellGemma | licence | Apache 2.0 | Yes |
| CellGemma | training_data | Pretraining on unperturbed single-cell data: CZ CELLxGENE Discover, Human Cell Atlas, scBaseCount (24 species) and WikiC | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 3461 | 34287 | 485402 | 16000 | 0 | 3 | $0.0874 |
| claude-haiku-5-5 | 9628 | 0 | 0 | 4100 | 0 | 0 | $0.0030 |
| claude-sonnet-5-5 | 4 | 36844 | 0 | 1701 | 0 | 0 | $0.1091 |
| Total | | | | | | | $0.1996 |
