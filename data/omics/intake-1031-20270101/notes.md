# Intake for issue #1031

Add discovered benchmark Codar-DNA-Bench: Codar-DNA-Bench: testing DNA models on near-identical gene copies

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2027-01-01. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-1031-20270101-benchmark-codar-dna-bench` (benchmark, depth tier 1)

## Sources

- https://arxiv.org/abs/2612.44391: `intake-1031-20270101-source-2612-44391-codar-dna-bench-systematic-evaluation-of-dna-lang`, SHA-256 4b1a071dcd524b7089a208ccdc2196f89b2a2992dc2303ebc4465bc86f0d0229, text/html
- https://speedai.com/research/codar-dna-bench: `intake-1031-20270101-source-speedai-ai`, SHA-256 ba04f3bf6ed7eb4b344807713dff7d471c870012955dec6abde420ab20aca8a3, text/html

## Not added

- None.

## Links

- None.

Proposed but not written:

- Codar-DNA-Bench part_of : not supported at a location in a source
- Codar-DNA-Bench evaluates_task : not supported at a location in a source
- Codar-DNA-Bench uses_data : not supported at a location in a source

## Possible duplicates in the store

- Codar-DNA-Bench against `lit-agents-20261013-biomlbench-benchmark-biomlbench` ("BioML-bench"): distinct, Stored record describes a benchmark of autonomous LLM agents on end-to-end biomedical machine learning and cites the science-machine/biomlbench repository (ground: different_resource). Codar-DNA-Bench tests DNA language models on homologous and repetitive human regions and its only source is arXiv 2612.44391; the two share no address and no name words.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| Codar-DNA-Bench | version |   | No |
| Codar-DNA-Bench | task | Distinguishing near-identical copies of a gene in human DNA: locating each copy, identifying differences between copies  | Yes |
| Codar-DNA-Bench | scope_note | Five categories (paralog discrimination, copy localization, rearrangements, haplotype recombination, tandem repeats), 55 | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2179 | 11811 | 109393 | 5050 | 0 | 3 | $0.0266 |
| claude-haiku-5-5 | 7316 | 0 | 0 | 2510 | 0 | 0 | $0.0020 |
| claude-sonnet-5-5 | 1376 | 3975 | 25365 | 1698 | 0 | 0 | $0.0322 |
| Total | | | | | | | $0.0608 |
