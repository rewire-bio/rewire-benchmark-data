# Intake for issue #479

Add discovered model EVA: RNA language model for likelihood scoring and sequence design

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-11-29. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-479-20261129-model-eva` (model, depth tier 1)

## Sources

- https://github.com/GENTEL-lab/EVA: `intake-479-20261129-source-github-gentel-lab-eva-nature-machine-intelligence-spotlight`, SHA-256 a4cd76779351ab67bf119adf59619eb44e4c3673aff78c73e73cde316ac2d840, text/html
- https://www.biorxiv.org/content/10.64898/2026.03.17.712398v1.full: not opened (HTTP 429)
- https://huggingface.co/GENTEL-Lab/EVA: `intake-479-20261129-source-gentel-lab-eva-hugging-face`, SHA-256 0f188f3d3eb701c36293cfbc720b188a2bd142fd26a994a353d3719994305fa3, text/html
- https://www.nature.com/articles/s42256-026-01321-w: `intake-479-20261129-source-client-challenge`, SHA-256 32ed63159c77e21ee19ca1b9aa3213ccf0218eb59539560b132a8e68ef0e18ea, text/html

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
| EVA | version |   | No |
| EVA | access | Public GitHub code. Model weights and large datasets are downloaded separately. Checkpoints are fetched with scripts/dow | Yes |
| EVA | licence | Code: Apache-2.0. Weights licence not stated in any source read. | Yes |
| EVA | training_data | trained on OpenRNA v1 (1.4B flagship model) | No |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2980 | 21680 | 147206 | 7520 | 0 | 3 | $0.0412 |
| claude-haiku-5-5 | 7532 | 0 | 0 | 4213 | 0 | 0 | $0.0029 |
| claude-sonnet-5-5 | 4 | 14261 | 0 | 1583 | 0 | 0 | $0.0515 |
| Total | | | | | | | $0.0956 |
