# Intake for issue #1024

Update Prosit: repository archived

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2027-01-01. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `lit-otheromics-20261011-pepspecbench-model-prosit (updated: access)` (model, depth tier 2)

## Sources

- https://github.com/kusterlab/prosit: already in the store as `model-pages-20261126-batch6-prosit-source-constants`, reused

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
| Prosit | access | The GitHub repository kusterlab/prosit was archived (read-only) by its owner. | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-sonnet-5-5 | 461 | 10035 | 16518 | 927 | 0 | 1 | $0.0369 |
| claude-haiku-5-5 | 1319 | 0 | 0 | 1025 | 0 | 0 | $0.0006 |
| Total | | | | | | | $0.0376 |

**Field-level diff of `lit-otheromics-20261011-pepspecbench-model-prosit`** (base SHA-256 `c3ad04488808abef71465e2077d691360dc99844d2ef84fa4b7fd56ea1428da6`, changed `af84b8800c8d9fed8cfc176d9b42d13cb726599cc031ab3ebdf9da8ddad6a061`; made by rdf-kg-mcp draft_change):

| Path | Change | Before | After |
| --- | --- | --- | --- |
| `/attributes/source_locator` | changed | Section 3.2 'Baseline Models and Space Alignment' | Section 3.2 'Baseline Models and Space Alignment'; Updated from issue rewire-bio/rewire-benchmark-data#1024 by the intake agent on 2027-01-01: access: https://github.com/kusterlab/prosit: repository page banner (archive status, 'Public archive'); README warning table at top of README (deprecation, Koina and Prosit website); README 'Model' section (figshare download); README 'Installation' and 'Usa |
| `/attributes/access` | added | (none) | The GitHub repository kusterlab/prosit was archived (read-only) by its owner on Aug 30, 2023, and is deprecated. The latest models are on Koina and the Prosit website (proteomicsdb.org/prosit). Pre-trained HCD fragmentation and iRT models can be downloaded from figshare (figshare.com/projects/Prosit/35582). |
