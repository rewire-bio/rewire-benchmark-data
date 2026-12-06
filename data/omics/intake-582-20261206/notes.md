# Intake for issue #582

Add discovered benchmark SAbDab2-Bench: Antibody-antigen complex structure prediction and interface judgement benchmark

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-06. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-582-20261206-benchmark-sabdab2-bench` (benchmark, depth tier 2)

## Sources

- https://pmc.ncbi.nlm.nih.gov/articles/PMC13761387/: `intake-582-20261206-source-beyond-alphafold-3-a-standardised-benchmark-of-open-source-c`, SHA-256 913dfc13a5dbd05b11c7e89ed43e049fb8881438fbc3ed7c6a899dd5323e7b3a, text/html
- https://zenodo.org/records/22874923: `intake-582-20261206-source-predicted-structures-in-34-beyond-alphafold-3-a-standardised`, SHA-256 2c3668164c3fdae10a6d84a4d3ca9a61b97c54bb3f6306b963a58f9c8e0e69dd, text/html
- https://pmc.ncbi.nlm.nih.gov/articles/PMC13761387/pdf/KMAB_18_2760737.pdf: `intake-582-20261206-source-preparing-to-download`, SHA-256 15e9915e2b35e71cb2588d8e19eef525ecdcd83ccce025778a98f8a527f1d277, text/html
- https://www.tandfonline.com/doi/full/10.1080/19420862.2026.2760737: not opened (HTTP 403)
- https://pubmed.ncbi.nlm.nih.gov/43018143/: not opened (bot check page instead of the source ("Checking your browser..."))
- https://www.nature.com/articles/s41467-025-67127-3: `intake-582-20261206-source-client-challenge`, SHA-256 32ed63159c77e21ee19ca1b9aa3213ccf0218eb59539560b132a8e68ef0e18ea, text/html
- https://arxiv.org/pdf/2609.15552: `intake-582-20261206-source-arxiv-org-pdf-2609-15552`, SHA-256 44eb05b4c379e1e3072c7ddda78d5e95b1cfefd32e9f1b93e4a91d9fbeb5c2ec, application/pdf

## Not added

- None.

## Links

- None.

## Possible duplicates in the store

- SAbDab2-Bench against `lit-agents-20261013-biomlbench-benchmark-biomlbench` ("BioML-bench"): distinct, different_resource: stored description says it tests LLM agents on end-to-end biomedical machine learning tasks graded against human leaderboards; SAbDab2-Bench is a set of 88 antibody-antigen complexes for co-folding evaluation (PMC article, section 2.1)
- SAbDab2-Bench against `benchbench-cloning-20261106-benchmark-suite` ("BenchBench-Cloning"): distinct, different_resource: stored description gives 65 molecular cloning tasks for language-model agents
- SAbDab2-Bench against `benchbench-cloning-20261106-benchmark-protocol-development` ("BenchBench-Cloning protocol-development set"): distinct, different_resource: stored description gives 50 cloning-protocol tasks and its source is arXiv:2610.33355, not this paper

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| SAbDab2-Bench | version |   | No |
| SAbDab2-Bench | task | Predict antibody-antigen complex structures for Fv (VH-VL) and VHH antigen complexes, score the binder-target interface  | Yes |
| SAbDab2-Bench | scope_note | 88 complexes, deposited after the 2024 FoldBench window. Together with Ab-FoldBench (112 complexes), the pooled evaluati | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 3036 | 45866 | 325028 | 9931 | 0 | 3 | $0.0713 |
| claude-haiku-5-5 | 9214 | 0 | 0 | 4216 | 0 | 0 | $0.0030 |
| claude-sonnet-5-5 | 4023 | 29662 | 78849 | 4160 | 0 | 1 | $0.1317 |
| Total | | | | | | | $0.2060 |
