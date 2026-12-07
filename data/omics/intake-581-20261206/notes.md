# Intake for issue #581

Add discovered model OpenDDE-v2: OpenDDE-v2: all-atom co-folding and constraint-conditioned binder design model

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-06. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-581-20261206-model-opendde-v2` (model, depth tier 2)

## Sources

- https://pypi.org/project/opendde/: `intake-581-20261206-source-client-challenge`, SHA-256 32ed63159c77e21ee19ca1b9aa3213ccf0218eb59539560b132a8e68ef0e18ea, text/html
- https://www.alphaxiv.org/abs/2612.opendde-v2: `intake-581-20261206-source-opendde-v2-closing-the-loop-for-recursive-learning-on-biolog`, SHA-256 325f1ac69d53d66c61ac79dea885af641e4f3165ad86523083dc1c171f4a7fd9, text/html
- https://github.com/aurekaresearch/OpenDDE: `intake-581-20261206-source-github-aurekaresearch-opendde-an-open-source-drug-discovery`, SHA-256 1fdbb2d13ae2fbfce7f9e534be4d033e85030570faedef1cb74640b58f56a93d, text/html
- https://pypi.org/project/opendde/assets/OpenDDE_v2.pdf: `intake-581-20261206-source-client-challenge-2`, SHA-256 32ed63159c77e21ee19ca1b9aa3213ccf0218eb59539560b132a8e68ef0e18ea, text/html
- https://arxiv.org/abs/2607.03787: `intake-581-20261206-source-2607-03787-folding-reasoning-and-scaling-with-open-source-dr`, SHA-256 b1382a76483d4a6826038fe7bd7ca58a23511f7081e4c9c752e4fdc9263acc6d, text/html

## Not added

- None.

## Links

- None.

## Possible duplicates in the store

- OpenDDE-v2 against `hyinv-20261106-model-proteinzero-v2` ("ProteinZero V2"): distinct, Name is a different resource, and no opened source links OpenDDE-v2 to ProteinZero. The stored description was not read (kg_describe not called), so this rests on the name and the absence of links.
- OpenDDE-v2 against `catalog-model-nt-v2` ("Nucleotide Transformer v2"): distinct, Nucleotide Transformer v2 is a DNA language model; OpenDDE-v2 is an all-atom structure and design model. The sources never mention Nucleotide Transformer.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| OpenDDE-v2 | source |   | Yes |
| OpenDDE-v2 | source |   | Yes |
| OpenDDE-v2 | version | 2.0.0 | Yes |
| OpenDDE-v2 | access | Install from PyPI (opendde, 2.0.0) or source at https://github.com/aurekaresearch/OpenDDE.git; Docker image aurekaresear | Yes |
| OpenDDE-v2 | licence | Apache-2.0 for the inference codebase, tooling and documentation; OpenDDE-v2 Community License for the opendde_v2 weight | Yes |
| OpenDDE-v2 | training_data |   | No |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2862 | 13836 | 155406 | 7820 | 0 | 3 | $0.0374 |
| claude-haiku-5-5 | 8699 | 0 | 0 | 4126 | 0 | 0 | $0.0029 |
| claude-sonnet-5-5 | 4 | 12024 | 10695 | 2168 | 0 | 0 | $0.0528 |
| Total | | | | | | | $0.0931 |
