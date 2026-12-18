# Intake for issue #630

Add discovered benchmark UNICORNE-BENCH-1: Sequence-to-ensemble benchmark for recovering experimental protein conformations

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-13. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-630-20261213-benchmark-unicorne-bench-1` (benchmark, depth tier 2)

## Sources

- https://zenodo.org/records/24026394: `intake-630-20261213-source-unicorne-bench-1-benchmark-data-for-sequence-to-ensemble-pro`, SHA-256 fca6c5ca9e7265609ae56485268a168cc4be5853a4cd72fa0cbbc022acc20646, text/html
- https://github.com/OliverLaboratory/UNICORNE-BENCH: `intake-630-20261213-source-github-oliverlaboratory-unicorne-bench-code-and-data-to-repr`, SHA-256 d70a41d47f3d62060288f66dfbfee670ea04225e9786e831b90c335e61af1a7e, text/html
- https://unicornedb.org/: `intake-630-20261213-source-unicorne-unified-conformational-ensemble-database`, SHA-256 011eb1b9173cada109970b21169991c99fd86abaab8d1adcb970f47cf8c24d14, text/html
- https://zenodo.org/records/23928693: `intake-630-20261213-source-unicorne-bench-1-benchmark-data-for-sequence-to-ensemble-pro-2`, SHA-256 a08b5797b4a900f3d5e91c040827a71b73d4c705cf2e474a6e3d1ef9b24fb602, text/html

## Not added

- None.

## Links

- None.

## Possible duplicates in the store

- UNICORNE-BENCH-1 against `lit-agents-20261013-biomlbench-benchmark-biomlbench` ("BioML-bench"): distinct, BioML-bench is an agent benchmark on drug discovery and ML tasks; UNICORNE-BENCH-1 scores protein conformational-ensemble predictors (Zenodo 24026394, Description).
- UNICORNE-BENCH-1 against `benchbench-cloning-20261106-benchmark-suite` ("BenchBench-Cloning"): distinct, BenchBench-Cloning is a cloning and construct-design benchmark with a cloning simulator among its evaluators; unrelated to protein conformations.
- UNICORNE-BENCH-1 against `benchbench-cloning-20261106-benchmark-protocol-development` ("BenchBench-Cloning protocol-development set"): distinct, It is a subset of a cloning benchmark, so it is a different resource.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| UNICORNE-BENCH-1 | source | https://unicornedb.org/ | No |
| UNICORNE-BENCH-1 | source |   | Yes |
| UNICORNE-BENCH-1 | version | 1.1 | Yes |
| UNICORNE-BENCH-1 | task | Sequence-to-ensemble prediction. Predictors receive a sequence from the 829-entry FASTA file (60-300 residues, UniProt a | Yes |
| UNICORNE-BENCH-1 | scope_note | UniProt-grouped entries with at least two experimentally resolved conformations; 839 evaluated, 829 after fold-quality r | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2603 | 22765 | 208724 | 8771 | 0 | 3 | $0.0479 |
| claude-haiku-5-5 | 9117 | 0 | 0 | 4258 | 0 | 0 | $0.0030 |
| claude-sonnet-5-5 | 4 | 13303 | 10695 | 2505 | 0 | 0 | $0.0594 |
| Total | | | | | | | $0.1103 |
