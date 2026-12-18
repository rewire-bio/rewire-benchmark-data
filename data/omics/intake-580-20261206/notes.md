# Intake for issue #580

Add discovered model BridgeRNA: BridgeRNA: masked-expression foundation model for bulk RNA-seq

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-06. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-580-20261206-model-bridgerna` (model, depth tier 1)

## Sources

- https://science.nasa.gov/science-research/biological-foundation-model-open-source/: `intake-580-20261206-source-nasa-launches-foundation-model-to-support-medical-research-n`, SHA-256 66d5f445b481f0158cdc7161b7192cb17594f909ad36851ccdabb097032125be, text/html
- https://huggingface.co/nasa-compbio/NASA-BridgeRNA-Foundation-Model: `intake-580-20261206-source-nasa-compbio-nasa-bridgerna-foundation-model-hugging-face`, SHA-256 a5d580ec647d8772bc962c3f34fa256e05844ac5cff924ee5e3f4a4578f2acef, text/html
- https://github.com/nasa/AI4LS/tree/bridgerna-release/BridgeRNA: `intake-580-20261206-source-ai4ls-bridgerna-at-bridgerna-release-nasa-ai4ls-github`, SHA-256 d876978de08902dbc546bc8af09db8551cf2ef126bd6ba99f9ce22ab4ea4483f, text/html
- https://github.com/nasa/AI4LS/tree/main/BridgeRNA/benchmarks: `intake-580-20261206-source-ai4ls-bridgerna-benchmarks-at-main-nasa-ai4ls-github`, SHA-256 49e9d86385aac4bb548dae094a883f8018f6a3b45c83095a6e18229bb69a6f8e, text/html
- https://visualization.osdr.nasa.gov/bridgerna/: `intake-580-20261206-source-bridgerna`, SHA-256 da4cc46acbdef70584b6996a9c6de9f76ba246324c2e21cfbd09840ec2a1fa7f, text/html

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
| BridgeRNA | source | https://github.com/nasa/AI4LS/tree/main/BridgeRNA/benchmarks | No |
| BridgeRNA | source | https://visualization.osdr.nasa.gov/bridgerna/ | No |
| BridgeRNA | version | r7hnr92k | Yes |
| BridgeRNA | access | Hugging Face weights (huggingface.co/nasa-compbio/NASA-BridgeRNA-Foundation-Model); code in the AI4LS GitHub repository  | Yes |
| BridgeRNA | licence | Code Apache 2.0 and weights Apache 2.0, per issue (unverified against model card). | Yes |
| BridgeRNA | training_data | Not confirmed. Config reports 640,000 training plus 160,000 validation samples per issue, versus 'nearly one million' in | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 10885 | 11858 | 19792 | 8497 | 0 | 3 | $0.0070 |
| claude-sonnet-5-5 | 4 | 20915 | 0 | 2071 | 0 | 0 | $0.0730 |
| Total | | | | | | | $0.0800 |

## Revision after review

The reviewer agent requested changes (https://github.com/rewire-bio/rewire-benchmark-data/pull/583#pullrequestreview-6413064283). The intake agent revised the batch once; it changes only the fields the review did not pass, and it does not revise again.

- `intake-580-20261206-model-bridgerna` version: dropped the value.
- `intake-580-20261206-model-bridgerna` access: dropped the value.
