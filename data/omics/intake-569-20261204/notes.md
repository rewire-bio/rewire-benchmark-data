# Intake for issue #569

Add discovered model Zo-1: Zo-1: predicts gene expression changes from perturbations in unseen cell contexts

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-04. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-569-20261204-model-zo1` (model, depth tier 3)

## Sources

- https://huggingface.co/zolabs/zo1: `intake-569-20261204-source-zolabs-zo1-hugging-face`, SHA-256 1aa90018c9325f21c6e9118f22a6b1111ddee8dac9712f473fda76fab5566aac, text/html
- https://github.com/Zo-Labs/zo-1: `intake-569-20261204-source-github-zo-labs-zo-1-github`, SHA-256 e0af054e43f53bba9e36b500c9857b0e21967cf8c7153082ac54eb0c1afb84b5, text/html
- https://huggingface.co/dbrilli/zo1: `intake-569-20261204-source-zolabs-zo1-hugging-face-2`, SHA-256 c2324ee6c5422fed1c788edc725a35e9f51eb8fb38e591f32167d42ed0c2d8d2, text/html
- https://arxiv.org/abs/2612.04139v1: `intake-569-20261204-source-2612-04139v1-retrieval-not-pretraining-zo-1-sets-the-state-o`, SHA-256 51ca4469930dd895435bce4a6c326b71dde65d7d9c852228bc3569d17cff73b0, text/html
- https://arxiv.org/abs/2612.04139: `intake-569-20261204-source-2612-04139-retrieval-not-pretraining-zo-1-sets-the-state-of`, SHA-256 e2df799392ed03aec3f8f306413050b01478cad4fcd31a8372464acd36993e06, text/html
- https://arxiv.org/pdf/2612.04139: `intake-569-20261204-source-arxiv-org-pdf-2612-04139`, SHA-256 f60af2ce8d98b679254a9a78d567e92e32be7f0419b916b274d0b61a259a114d, application/pdf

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
| zo1 | source |   | Yes |
| zo1 | source |   | Yes |
| zo1 | version |   | No |
| zo1 | access | Hugging Face repository zolabs/zo1 is gated; the card says access is reviewed manually and is free. Weights folders: wei | Yes |
| zo1 | licence | Apache-2.0 | No |
| zo1 | training_data | Replogle et al. 2022 K562 and RPE1 Perturb-seq (CC-BY-4.0); Replogle 2022 supplementary annotations (CC0); Nadig et al.  | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2875 | 18700 | 266420 | 6735 | 0 | 3 | $0.0433 |
| claude-haiku-5-5 | 8028 | 0 | 0 | 3727 | 0 | 0 | $0.0027 |
| claude-sonnet-5-5 | 4 | 6209 | 10695 | 1785 | 0 | 0 | $0.0345 |
| Total | | | | | | | $0.0804 |
