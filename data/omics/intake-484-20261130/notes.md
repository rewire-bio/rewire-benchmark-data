# Intake for issue #484

Add discovered model ModBERT: ModBERT: DNA language model over allele and methylation distributions

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-11-30. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-484-20261130-model-modbert` (model, depth tier 1)

## Sources

- https://github.com/ay-lab/ModBERT: `intake-484-20261130-source-github-ay-lab-modbert-github`, SHA-256 beeaea33279f34af1bd192e697370419fe5ea52329560262be874489d5447b8c, text/html
- https://www.biorxiv.org/content/10.64898/2026.11.12.766258v1: not opened (HTTP 429)
- https://www.researchgate.net/publication/384572167_High-coverage_nanopore_sequencing_of_samples_from_the_1000_Genomes_Project_to_build_a_comprehensive_catalog_of_human_genetic_variation: not opened (HTTP 403)
- https://academic.oup.com/bioinformatics/article/41/Supplement_1/i294/8199401: not opened (HTTP 403)
- https://www.biorxiv.org/content/10.1101/2025.01.23.634452v2.full.pdf: not opened (HTTP 429)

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
| ModBERT | version |   | No |
| ModBERT | access | Public GitHub repository, main branch; contains finetuning/, preprocessing/, zero_shot/, requirements.txt and README; no | Yes |
| ModBERT | licence | MIT (code licence per repository LICENSE file; weights licence unknown) | No |
| ModBERT | training_data |   | No |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2547 | 19658 | 103954 | 5254 | 0 | 3 | $0.0319 |
| claude-haiku-5-5 | 6963 | 0 | 0 | 2448 | 0 | 0 | $0.0019 |
| claude-sonnet-5-5 | 4 | 12431 | 0 | 904 | 0 | 0 | $0.0401 |
| Total | | | | | | | $0.0739 |
