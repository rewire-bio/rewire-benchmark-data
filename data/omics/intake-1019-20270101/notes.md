# Intake for issue #1019

Add new checkpoint songlab/gpn-star-hg38-m447-25m-top20 related to GPN-Star

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2027-01-01. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-1019-20270101-model-songlab-gpn-star-hg38-m447-25m-top20` (model, depth tier 1)

## Sources

- https://huggingface.co/songlab/gpn-star-hg38-m447-25m-top20: `intake-1019-20270101-source-songlab-gpn-star-hg38-m447-25m-top20-hugging-face`, SHA-256 36d55a62cfe1c373d116d11ede3f1bebaae39275db435ae752c20a4e9cf61f46, text/html
- https://github.com/rewire-bio/rewire-benchmark-data/actions/runs/53144929779: `intake-1019-20270101-source-entity-sweep-rewire-bio-rewire-benchmark-data-ed6bbef-github`, SHA-256 c3d0aa5e6c97ec7c72a05594790b7a52441300592e52f63e64c90d9a7640d495, text/html

## Not added

- None.

## Links

- `intake-1019-20270101-model-songlab-gpn-star-hg38-m447-25m-top20` family `vep-uc-20261014-model-gpn-star` (GPN-Star), a record already in the store: Hugging Face model card title and opening paragraph (retraining of the alignment-conditioned GPN-Star M447 25M model); Files and provenance section (cites GPN-Star paper, Ye et al., Nature 2026)

## Possible duplicates in the store

- songlab/gpn-star-hg38-m447-25m-top20 against `vep-uc-20261014-model-gpn-star` ("GPN-Star"): distinct, The store record is the GPN-Star family, covering vertebrate, mammal and primate timescales and five model organisms. The new record is one experimental checkpoint. The card says it does not replace the original published checkpoint.
- songlab/gpn-star-hg38-m447-25m-top20 against `traitgym-20261116-model-gpn-promoter` ("GPN-Promoter"): distinct, The store description says it is trained on 512-bp windows at TSS of 434 animal genomes. The new entity is alignment-conditioned GPN-Star on 256-bp conserved windows.
- songlab/gpn-star-hg38-m447-25m-top20 against `regulatory-variant-20261009-model-gpn` ("GPN"): distinct, The store record is the original single-sequence masked DNA language model (GPN). The card says this is not a single-sequence model.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| songlab/gpn-star-hg38-m447-25m-top20 | version | v1.0.0 | Yes |
| songlab/gpn-star-hg38-m447-25m-top20 | access | Hugging Face Hub, hf download songlab/gpn-star-hg38-m447-25m-top20. Pin to v1.0.0 or a commit SHA. | Yes |
| songlab/gpn-star-hg38-m447-25m-top20 | licence | MIT | Yes |
| songlab/gpn-star-hg38-m447-25m-top20 | training_data | hg38 windows from chromosomes 1-20, X and Y, selected as the top 20% by phastCons470way conservation (75th percentile wi | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 8786 | 19897 | 77278 | 9001 | 0 | 3 | $0.0086 |
| claude-sonnet-5-5 | 1834 | 19266 | 19266 | 2114 | 0 | 0 | $0.0749 |
| Total | | | | | | | $0.0835 |
