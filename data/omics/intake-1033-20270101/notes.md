# Intake for issue #1033

Add discovered benchmark DNA-1000: DNA-1000: species identification from raw coding DNA for general-purpose LLMs

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2027-01-01. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `intake-1033-20270101-benchmark-dna-1000` (benchmark, depth tier 1)

## Sources

- https://www.biorxiv.org/content/10.64898/2026.12.28.777121v1: `intake-1033-20270101-source-how-do-language-models-generalize-from-raw-dna-biorxiv`, SHA-256 8caf12b0c38131a363ae859832b49528a3b3f5d5296eab9485cb9e71914fe6f8, text/html
- https://www.biorxiv.org/content/10.64898/2026.12.28.777121v1.full: `intake-1033-20270101-source-how-do-language-models-generalize-from-raw-dna-biorxiv-2`, SHA-256 45a5c2b21a21d9531e6106d6cc0c6fca2a15c801de0c78e12681dfd1600aaf87, text/html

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
| DNA-1000 | source |   | Yes |
| DNA-1000 | version |   | No |
| DNA-1000 | task | Given a single complete coding DNA sequence and a list of candidate species, name the species the sequence came from. | Yes |
| DNA-1000 | scope_note | 1,000 complete coding sequences from 20 housekeeping gene families, 50 species, three domains of life. | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 9568 | 10076 | 76476 | 7762 | 0 | 2 | $0.0069 |
| claude-sonnet-5-5 | 4 | 5101 | 10695 | 1600 | 0 | 0 | $0.0298 |
| Total | | | | | | | $0.0367 |
