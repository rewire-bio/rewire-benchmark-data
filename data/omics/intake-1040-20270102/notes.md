# Intake for issue #1040

Add discovered benchmark BioVirtualCellBench: Benchmark: LLM agents predict single-cell responses to genetic perturbation

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2027-01-02. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-1040-20270102-benchmark-biovirtualcellbench` (benchmark, depth tier 3)

## Sources

- https://arxiv.org/pdf/2612.30162: `intake-1040-20270102-source-arxiv-org-pdf-2612-30162`, SHA-256 b9a0c4d7491e1a84ee2b03b600d2bf0dfab6284fedfeee575592d56aa44dc6c1, application/pdf
- https://huggingface.co/datasets/human-intelligence-ai/BioVirtualCellBench: `intake-1040-20270102-source-human-intelligence-ai-biovirtualcellbench-datasets-at-huggin`, SHA-256 9a35d5fca9c4083f5548b6e7eaf640d15143488d2facb8ce38af2d7c193830d6, text/html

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
| BioVirtualCellBench | version |   | No |
| BioVirtualCellBench | task | Predict the single-cell expression response to a genetic perturbation (CRISPRi, CRISPRa, ORF overexpression or Cas13 RNA | Yes |
| BioVirtualCellBench | scope_note | 100 tasks (50 single-gene, 50 two-gene) from 15 public datasets across 9 studies, covering nine cell types (Table 1). K5 | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2642 | 28299 | 213008 | 10571 | 0 | 2 | $0.0561 |
| claude-haiku-5-5 | 8099 | 0 | 0 | 3903 | 0 | 0 | $0.0028 |
| claude-sonnet-5-5 | 10 | 21230 | 105718 | 1843 | 0 | 3 | $0.0821 |
| Total | | | | | | | $0.1409 |
