# Intake for issue #486

Add discovered benchmark DeePEn: DeePEn: fitness prediction at increasing mutational depth

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-11-30. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-486-20261130-benchmark-deepen-a-depth-sensitive-protein-engineering-benchmark` (benchmark, depth tier 2)
- `intake-486-20261130-dataset-deepen` (dataset)

## Sources

- https://github.com/RSchmirler/DeePEn: `intake-486-20261130-source-github-rschmirler-deepen-this-repository-provides-a-protein`, SHA-256 be53001ba1e0637d49e08c2091f23624ce9fe6560e28afce0bfcdd5e0ba2db9a, text/html
- https://huggingface.co/datasets/RobSchmi/DeePEn: `intake-486-20261130-source-robschmi-deepen-datasets-at-hugging-face`, SHA-256 be8470586a17b5fd335ab43312897a353a8a9d29c4150715facf64841f2885d6, text/html
- https://www.biorxiv.org/content/10.64898/2026.06.09.731073v2: not opened (HTTP 429)
- https://www.biorxiv.org/content/10.64898/2026.06.09.731073v1: not opened (HTTP 429)
- https://www.lifescience.net/preprints/20649/deepen-a-depth-sensitive-benchmark-for-protein-eng/: not opened (HTTP 403)

## Not added

- None.

## Links

- `intake-486-20261130-benchmark-deepen-a-depth-sensitive-protein-engineering-benchmark` uses_data `intake-486-20261130-dataset-deepen` (DeePEn), in this batch: https://github.com/RSchmirler/DeePEn README: splits also available as a Hugging Face dataset; https://huggingface.co/datasets/RobSchmi/DeePEn card (Repository and Dataset Summary) state the link

## Possible duplicates in the store

- None.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| DeePEn - A Depth sensitive Protein Engineering benchmark | version |   | No |
| DeePEn - A Depth sensitive Protein Engineering benchmark | task | Predict DMS fitness of protein variants by number of amino acid substitutions from wild type. Train on variants 1 to 3 m | Yes |
| DeePEn - A Depth sensitive Protein Engineering benchmark | scope_note | The Hugging Face card describes the four datasets as a selection from ProteinGym. The retrospective-only evaluation and  | No |
| DeePEn | version |   | No |
| DeePEn | access | Hugging Face dataset RobSchmi/DeePEn; raw files in GitHub data/raw. | Yes |
| DeePEn | species |   | No |
| DeePEn | scope_note |   | No |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2356 | 17084 | 145953 | 8432 | 0 | 3 | $0.0402 |
| claude-haiku-5-5 | 9008 | 0 | 0 | 4705 | 0 | 0 | $0.0033 |
| claude-sonnet-5-5 | 4 | 18216 | 10695 | 2085 | 0 | 0 | $0.0675 |
| Total | | | | | | | $0.1110 |
