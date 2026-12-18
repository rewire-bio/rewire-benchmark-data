# Intake for issue #591

Add discovered model RIBOSPAN: RIBOSPAN: RNA foundation model with native 10K-nt context

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-07. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-591-20261207-model-ribospan-10k-15` (model, depth tier 1)
- `intake-591-20261207-model-ribospan-1k-15` (model, depth tier 1)
- `intake-591-20261207-model-ribospan-1k-40` (model, depth tier 1)
- `intake-591-20261207-dataset-ribospan-fm-corpus` (dataset)
- `intake-591-20261207-benchmark-long-context-representation-benchmark` (benchmark, depth tier 1)

## Sources

- https://arxiv.org/pdf/2608.22849: `intake-591-20261207-source-arxiv-org-pdf-2608-22849`, SHA-256 b177ba57a3774f39309823c30a01d74dbd31e49ea1022f39f63d9c46a1b936c9, application/pdf
- https://huggingface.co/SII-GAIR-NLP/RIBOSPAN-FM: `intake-591-20261207-source-sii-gair-nlp-ribospan-fm-hugging-face`, SHA-256 406d9da03d3b9b6bff6177d705d29441da9ff022a86de722e7f40f35837db751, text/html
- https://github.com/GAIR-NLP/RIBOSPAN-FM: `intake-591-20261207-source-github-gair-nlp-ribospan-fm-ribospan-a-long-context-rna-foun`, SHA-256 dc4f92dd28d23a4f2b6268ec0673e0e50a02a985ec45b298fc9a044e2360aa7d, text/html
- https://huggingface.co/papers/2608.22849: `intake-591-20261207-source-paper-page-ribospan-a-long-context-rna-foundation-model-for`, SHA-256 1a3b2134f2d8dc48dfeab28bcabe8e3df86c25bed6d03811f203b22131347427, text/html
- https://huggingface.co/SII-GAIR-NLP/RIBOSPAN-10K-15: `intake-591-20261207-source-sii-gair-nlp-ribospan-10k-15-hugging-face`, SHA-256 32bdfc072972e212d6be004f0b30478a831e0339b7f1b73715bb518db8d07cff, text/html
- https://huggingface.co/datasets/SII-GAIR-NLP/RIBOSPAN-FM-Corpus: `intake-591-20261207-source-sii-gair-nlp-ribospan-fm-corpus-datasets-at-hugging-face`, SHA-256 7aa58a98bc4af0c23db483788f86687d94b2b02b9b7cbe444101b686515b4f80, text/html
- https://huggingface.co/SII-GAIR-NLP/RIBOSPAN-1K-15: `intake-591-20261207-source-sii-gair-nlp-ribospan-1k-15-hugging-face`, SHA-256 e8903272510a27d83b85eca837ef1032ae5d921124a5b268b7a10753ed1a9ecc, text/html
- https://huggingface.co/SII-GAIR-NLP/RIBOSPAN-1K-40: `intake-591-20261207-source-sii-gair-nlp-ribospan-1k-40-hugging-face`, SHA-256 7bff945b7c8edb0b1a8538a04be396133a41769ce1cd3f1be16bd0113b05ffae, text/html
- https://huggingface.co/spaces/Ziyuan-Wang/RIBOSPAN-FM-Inference: `intake-591-20261207-source-ribospan-fm-inference-a-hugging-face-space-by-ziyuan-wang`, SHA-256 1f9bf00aa8fcf751d9e6d53f44bef0c11b04b06d8947423cee8c49ead99cf6fe, text/html

## Not added

- 1 more: over the per-issue cap of 6
- RIBOSPAN: possible duplicate in the store with no ruling: lit-rna-20261011-rnalm-zeroshot-model-plantrna-fm ("PlantRNA-FM"), catalog-model-rna-fm ("RNA-FM"), catalog-model-mrna-fm ("mRNA-FM")

## Links

- None.

Proposed but not written:

- RIBOSPAN-10K-15 family e1: the target entity was not added
- RIBOSPAN-10K-15 variant_of e1: not supported at a location in a source
- RIBOSPAN-1K-15 family e1: the target entity was not added
- RIBOSPAN-1K-40 family e1: the target entity was not added

## Possible duplicates in the store

- None.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| RIBOSPAN-10K-15 | source | https://huggingface.co/SII-GAIR-NLP/RIBOSPAN-FM | No |
| RIBOSPAN-10K-15 | source |   | Yes |
| RIBOSPAN-10K-15 | source |   | Yes |
| RIBOSPAN-10K-15 | version |   | No |
| RIBOSPAN-10K-15 | access | Gated, access upon request via its Hugging Face page. | Yes |
| RIBOSPAN-10K-15 | licence | RIBOSPAN Non-Commercial Model License 1.0 (weights). | Yes |
| RIBOSPAN-10K-15 | training_data |   | No |
| RIBOSPAN-1K-15 | source |   | Yes |
| RIBOSPAN-1K-15 | version |   | No |
| RIBOSPAN-1K-15 | access | Public on Hugging Face. | Yes |
| RIBOSPAN-1K-15 | licence | RIBOSPAN Non-Commercial Model License 1.0 (weights). | Yes |
| RIBOSPAN-1K-15 | training_data |   | No |
| RIBOSPAN-1K-40 | source |   | Yes |
| RIBOSPAN-1K-40 | version |   | No |
| RIBOSPAN-1K-40 | access | Public on Hugging Face. | Yes |
| RIBOSPAN-1K-40 | licence | RIBOSPAN Non-Commercial Model License 1.0 (weights). | Yes |
| RIBOSPAN-1K-40 | training_data |   | No |
| RIBOSPAN-FM-Corpus | source | https://huggingface.co/SII-GAIR-NLP/RIBOSPAN-FM | No |
| RIBOSPAN-FM-Corpus | source |   | Yes |
| RIBOSPAN-FM-Corpus | source |   | Yes |
| RIBOSPAN-FM-Corpus | version |   | No |
| RIBOSPAN-FM-Corpus | access | Unknown; dataset card not opened. | No |
| RIBOSPAN-FM-Corpus | species | vertebrates, plants, fungi, metazoans and protists | No |
| RIBOSPAN-FM-Corpus | scope_note | Name comes from the model card; the paper gives no repository name. Keep only if the dataset card supports the record. P | No |
| Long-Context Representation Benchmark | version |   | No |
| Long-Context Representation Benchmark | task | Centred interval rearrangement with composition preserved; metrics include context separation, cross-context and distal- | Yes |
| Long-Context Representation Benchmark | scope_note |   | No |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 3526 | 31630 | 669954 | 15749 | 0 | 3 | $0.0944 |
| claude-haiku-5-5 | 12984 | 0 | 0 | 11504 | 0 | 0 | $0.0071 |
| claude-sonnet-5-5 | 7735 | 19784 | 245812 | 5881 | 0 | 1 | $0.1483 |
| Total | | | | | | | $0.2498 |
