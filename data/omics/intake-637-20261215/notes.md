# Intake for issue #637

Add discovered model BioReason-Pro 2: BioReason-Pro 2: protein function prediction with reasoning traces

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-15. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-637-20261215-model-bioreason-pro-2` (model, depth tier 2)
- `intake-637-20261215-model-bioreason-pro-2-rl` (model, depth tier 2)
- `intake-637-20261215-dataset-wanglab-bioreason-pro-v2` (dataset)

## Sources

- https://huggingface.co/nvidia/BioReason-Pro-2-9B-RL: `intake-637-20261215-source-nvidia-bioreason-pro-2-9b-rl-hugging-face`, SHA-256 c9db55d17436019a1dc53fc76c6fb10fcb3303d7168463247c7a3dacf4c1e3ab, text/html
- https://github.com/NVIDIA-BioNeMo/BioReason-Pro-2: `intake-637-20261215-source-github-nvidia-bionemo-bioreason-pro-2-bioreason-pro-2-multim`, SHA-256 c2dcf1bdfa6f17b390dc3eaa1458464b594a58594e000c4e6e513b271dfef785, text/html
- https://huggingface.co/datasets/wanglab/bioreason-pro-v2: `intake-637-20261215-source-wanglab-bioreason-pro-v2-datasets-at-hugging-face`, SHA-256 3dd62638c792b47751d59e88c5ff7de0cf2c9a494e44e24bcf66dbc54169b9e2, text/html
- https://www.biorxiv.org/content/early/2026/03/20/2026.03.19.712954: `intake-637-20261215-source-bioreason-pro-advancing-protein-function-prediction-with-mul`, SHA-256 2cdb10ea29cc35227d37abbfdf9784865fbdeb98775437961c2d6dfb5da0bb24, text/html
- https://www.goodfire.ai: `intake-637-20261215-source-goodfire-interpretability-to-understand-and-align-ai`, SHA-256 379a9d9ad3f44191c0adef05a2533c282f1df31df06c606d132d1f2c980ef456, text/html

## Not added

- None.

## Links

- `intake-637-20261215-model-bioreason-pro-2-rl` family `intake-637-20261215-model-bioreason-pro-2` (BioReason-Pro 2), in this batch: https://github.com (GitHub Models table lists both checkpoints under BioReason-Pro 2); model card states development as part of the BioReason-Pro model family

## Possible duplicates in the store

- None.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| BioReason-Pro 2 | version |   | No |
| BioReason-Pro 2 | access |   | No |
| BioReason-Pro 2 | licence |   | No |
| BioReason-Pro 2 | training_data |   | No |
| BioReason-Pro 2 RL | source | https://huggingface.co/datasets/wanglab/bioreason-pro-v2 | No |
| BioReason-Pro 2 RL | version |   | No |
| BioReason-Pro 2 RL | access | Weights on Hugging Face at nvidia/BioReason-Pro-2-9B-RL (Safetensors, BF16, 9B parameters). Code at the GitHub repo inst | Yes |
| BioReason-Pro 2 RL | licence | OpenMDW-1.1 | Yes |
| BioReason-Pro 2 RL | training_data | Wang Lab corpus wanglab/bioreason-pro-v2; the card gives 272,688 protein records. The README says RL used 2,905 proteins | Yes |
| wanglab/bioreason-pro-v2 | version |   | No |
| wanglab/bioreason-pro-v2 | access | Hugging Face dataset page, parquet format, Data Studio viewer. | Yes |
| wanglab/bioreason-pro-v2 | species |   | No |
| wanglab/bioreason-pro-v2 | scope_note |   | No |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2774 | 45257 | 474374 | 18212 | 0 | 3 | $0.0989 |
| claude-haiku-5-5 | 11316 | 0 | 0 | 6083 | 0 | 0 | $0.0042 |
| claude-sonnet-5-5 | 20 | 34152 | 299697 | 5557 | 0 | 2 | $0.1710 |
| Total | | | | | | | $0.2741 |
