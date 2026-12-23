# Intake for issue #642

Add discovered model RiboLoop: RiboLoop: looped RNA foundation model family with benchmarks and SAE interpretability

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-16. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-642-20261216-model-riboloop` (model, depth tier 1)

## Sources

- https://arxiv.org/abs/2612.12434: `intake-642-20261216-source-2612-12434-riboloop-a-parameter-efficient-and-interpretable`, SHA-256 d241d095a38f3d33f6058af909386cb6d14177eb249b2a954c4663a13e150538, text/html
- https://arxiv.org/pdf/2612.12434: `intake-642-20261216-source-arxiv-org-pdf-2612-12434`, SHA-256 d9c523dd03257bd4cb820b107a4e20f227a793872a6c014a0bd766f504620e0f, application/pdf
- https://arxiv.org/html/2612.12434v1: `intake-642-20261216-source-riboloop-a-parameter-efficient-and-interpretable-rna-foundat`, SHA-256 9399000dbe5bc21620e4e18c5e8807269bd5622f3e9d2d08c1cf143dfe5b0488, text/html
- https://github.com/mbzuai-pai/RiboLoop: `intake-642-20261216-source-github-mbzuai-pai-riboloop-recurrent-rna-language-models-inf`, SHA-256 c727e50fe7b748d8ddde8ed621ff083e9500909f53b904d9c5d92ddebf8ee056, text/html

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
| RiboLoop | version |   | No |
| RiboLoop | access |   | Yes |
| RiboLoop | licence | PolyForm Noncommercial 1.0.0 for code and CC BY-NC 4.0 for weights, both as reported in the README (unverified; LICENSE  | Yes |
| RiboLoop | training_data | Non-coding RNA sequences (from issue text, unverified) | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 10089 | 3495 | 39549 | 7497 | 0 | 3 | $0.0056 |
| claude-sonnet-5-5 | 4 | 22407 | 10695 | 1822 | 0 | 0 | $0.0753 |
| Total | | | | | | | $0.0809 |
