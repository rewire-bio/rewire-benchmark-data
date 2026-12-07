# Intake for issue #578

Add discovered benchmark AbGround: AbGround: lab benchmark of AI-designed VHH antibodies

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-05. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-578-20261205-benchmark-abground` (benchmark, depth tier 3)

## Sources

- https://github.com/SpiriteinTech/AbGround: `intake-578-20261205-source-github-spiriteintech-abground-github`, SHA-256 201fa2df8bae6893c71478956b89df82ea0b7d5ef2b8a79d49c694fdd6e43759, text/html
- https://www.biorxiv.org/content/10.64898/2026.11.30.770269v1: not opened (HTTP 403)
- https://jclub.com.au/a/10.64898/2026.11.30.770269: `intake-578-20261205-source-abground-independent-benchmarking-of-ai-designed-vhh-antibod`, SHA-256 12111373ec1fe55086cb45cf46b0ed1d4531d7472ead6a12e492468061976801, text/html
- https://research.draconitic.com/paper/7y6fs6nh349sm: `intake-578-20261205-source-abground-independent-benchmarking-of-ai-designed-vhh-antibod-2`, SHA-256 d179e2cb3e01d1e1fba9c5568480f11f92048d68c47bfb40e6c353a85fb093c7, text/html

## Not added

- None.

## Links

- None.

## Possible duplicates in the store

- AbGround against `torchcraft-20261115-benchmark-vhh-15-target` ("TorchCraft 15-target VHH design benchmark"): distinct, The stored record is a computational comparison of VHH design methods over 15 targets, scored by TorchScore and sequence perplexity, citing TorchX and arXiv 2609.19770. AbGround is a wet-lab experimental benchmark. Its GitHub README says it covers IL-7Rα and PD-L1 under standardized assay conditions. The two share no address.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| AbGround | source |   | Yes |
| AbGround | version |   | No |
| AbGround | task | Evaluate binding kinetics, target specificity and biophysical developability of AI-designed VHHs under standardized wet- | Yes |
| AbGround | scope_note | The code covers the IL-7Rα (IL7RA) campaign only. | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2685 | 9425 | 92303 | 5983 | 0 | 3 | $0.0268 |
| claude-haiku-5-5 | 7602 | 0 | 0 | 2719 | 0 | 0 | $0.0021 |
| claude-sonnet-5-5 | 466 | 15917 | 15917 | 1736 | 0 | 0 | $0.0597 |
| Total | | | | | | | $0.0886 |
