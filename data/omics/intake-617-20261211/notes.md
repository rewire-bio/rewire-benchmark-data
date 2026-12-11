# Intake for issue #617

Add discovered benchmark PRETZEL: Benchmark co-folding models on cyclic peptide-protein structure and validity

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-11. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-617-20261211-benchmark-pretzel` (benchmark, depth tier 2)

## Sources

- https://arxiv.org/abs/2611.31708v1: `intake-617-20261211-source-2611-31708v1-pretzel-a-benchmark-for-cyclic-peptide-structur`, SHA-256 ec39bb7ef2beadb25b5011d28fd58c99a8034f4f0146920728365aa08f11a216, text/html
- https://github.com/yongchand/PRETZEL: `intake-617-20261211-source-github-yongchand-pretzel-github`, SHA-256 a0904bfbac6d3addffc4ed83e79fb90b5e2eb6705ec92a792137279544678e70, text/html
- https://huggingface.co/datasets/yongchand/PRETZEL: `intake-617-20261211-source-yongchand-pretzel-datasets-at-hugging-face`, SHA-256 e4d4a7d26152f7ca92f123a8b40c8d218ea0bdbcd20e4e7241f5a17db93da8aa, text/html
- https://arxiv.org/html/2611.31708v1: `intake-617-20261211-source-pretzel-a-benchmark-for-cyclic-peptide-structure-prediction`, SHA-256 e53dd2b6fa86e093223860ba6dd0c94678e77c121540ca4e41d1241e0e21581a, text/html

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
| PRETZEL | version |   | No |
| PRETZEL | task | Predict 3D structures of cyclic peptide-protein complexes with co-folding models (AlphaFold3, Boltz-2, Protenix, HighFol | Yes |
| PRETZEL | scope_note | 285 curated complexes, three cyclization chemistries, head-to-tail macrocycles and stapled targets. Count reconciliation | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 11086 | 3668 | 39574 | 7512 | 0 | 3 | $0.0057 |
| claude-sonnet-5-5 | 4 | 33370 | 10695 | 2667 | 0 | 0 | $0.1112 |
| Total | | | | | | | $0.1169 |
