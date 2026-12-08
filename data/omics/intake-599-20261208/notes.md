# Intake for issue #599

Add discovered benchmark Dream-Folding-Bench: Coding agents predicting protein structures from sequence (GDT_TS benchmark)

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-08. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-599-20261208-benchmark-dream-folding-bench` (benchmark, depth tier 2)

## Sources

- https://arxiv.org/pdf/2612.05675: `intake-599-20261208-source-arxiv-org-pdf-2612-05675`, SHA-256 6b8175cf590a5e954565e91f986ff80a8c932f0a365cf038dd457eaa942c11f7, application/pdf

## Not added

- None.

## Links

- None.

Proposed but not written:

- Dream-Folding-Bench part_of : not supported at a location in a source
- Dream-Folding-Bench evaluates_task : not supported at a location in a source
- Dream-Folding-Bench uses_data : not supported at a location in a source

## Possible duplicates in the store

- Dream-Folding-Bench against `lit-agents-20261013-biomlbench-benchmark-biomlbench` ("BioML-bench"): distinct, Stored record describes a benchmark of LLM agents on biomedical ML tasks built from science-machine/biomlbench, graded on public human leaderboards; new record is a CASP16 protein-fold benchmark with its own paper, 2612.05675 Section 2. The two share no source address.

## Fields

Each proposed field and whether the verification pass confirmed it. An empty kept value is in `missing_metadata` with reason `unextracted`.

| Entity | Field | Proposed | Kept |
| --- | --- | --- | --- |
| Dream-Folding-Bench | version |   | No |
| Dream-Folding-Bench | task | Predict the tertiary structure of one protein chain from its amino acid sequence, writing model.pdb with all heavy atoms | Yes |
| Dream-Folding-Bench | scope_note | 60 CASP16 (2024) targets screened for single-chain tertiary structure; 7 excluded after a bio-safety review; 53 targets, | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 (prompt over 100k) | 2327 | 111959 | 915266 | 6859 | 0 | 2 | $0.1340 |
| claude-haiku-5-5 | 8611 | 0 | 0 | 4034 | 0 | 0 | $0.0029 |
| claude-sonnet-5-5 | 18 | 20467 | 152288 | 3941 | 0 | 1 | $0.1058 |
| Total | | | | | | | $0.2428 |
