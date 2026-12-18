# Intake for issue #636

Add discovered method GPT-6 as a Universal Foundation Model for Protein Biology: Beyond Specialized Models: GPT-6 language model for protein backbone, sequence and docking tasks

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-15. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-636-20261215-model-gpt-6` (model, depth tier 2)

## Sources

- https://openai.com/index/gpt-6-models-demonstrate-intrinsic-protein-design-capabilities/: `intake-636-20261215-source-gpt-6-models-demonstrate-intrinsic-protein-design-capabiliti`, SHA-256 50f250e6c240439a95e075a46502fe4bd8ac9c3ad0116a37726b3a09f8516d26, text/html
- https://cdn.openai.com/pdf/gpt-6-a-universal-foundation-model-for-protein-biology.pdf: not opened (over 52428800 bytes)

## Not added

- None.

## Links

- None.

## Possible duplicates in the store

- GPT-6 as a Universal Foundation Model for Protein Biology: Beyond Specialized Models against `benchbench-cloning-20261106-model-gpt-6-astra` ("GPT-6 Astra"): distinct, The store record describes gpt-6-astra, served over the API to plan molecular cloning experiments and to grade construction plans. The new record is the GPT-6 family used for protein design.
- GPT-6 as a Universal Foundation Model for Protein Biology: Beyond Specialized Models against `ucpheno-20261022-model-gpt-5-6-sol` ("GPT-5.6 Sol"): distinct, The store record is the hosted GPT-5.6 Sol, a different model generation. The OpenAI page mentions GPT-5.6 only as a comparison.
- GPT-6 as a Universal Foundation Model for Protein Biology: Beyond Specialized Models against `benchbench-cloning-20261106-model-gpt-6-1-sol` ("GPT-6.1 Sol"): distinct, The store record is gpt-6.1-sol, a specific API-served model used for cloning planning. The new entity is the GPT-6 family.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| GPT-6 as a Universal Foundation Model for Protein Biology: Beyond Specialized Models | name | GPT-6 as a Universal Foundation Model for Protein Biology: Beyond Specialized Models | Yes |
| GPT-6 as a Universal Foundation Model for Protein Biology: Beyond Specialized Models | version |   | No |
| GPT-6 as a Universal Foundation Model for Protein Biology: Beyond Specialized Models | access | No weights released; the model family is closed. Code: a linked GitHub repository is reported but could not be opened. D | No |
| GPT-6 as a Universal Foundation Model for Protein Biology: Beyond Specialized Models | licence |   | No |
| GPT-6 as a Universal Foundation Model for Protein Biology: Beyond Specialized Models | training_data |   | No |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 10458 | 4427 | 41076 | 8089 | 0 | 3 | $0.0061 |
| claude-sonnet-5-5 | 826 | 10345 | 31735 | 2318 | 0 | 0 | $0.0539 |
| Total | | | | | | | $0.0599 |
