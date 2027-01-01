# Intake for issue #1023

Update DPLM: repository archived

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2027-01-01. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `hyplm-flash-20261106-model-dplm (updated: access)` (model, depth tier 2)

## Sources

- https://github.com/bytedance/dplm: already in the store as `model-pages-20261126-batch5-dplm-source-install`, reused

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
| DPLM | access | Public checkpoints, used by the HyPLM report through thin adapters around their reference implementations. The GitHub re | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-sonnet-5-5 | 517 | 21041 | 16518 | 624 | 0 | 1 | $0.0615 |
| claude-haiku-5-5 | 1013 | 0 | 0 | 659 | 0 | 0 | $0.0004 |
| Total | | | | | | | $0.0620 |

**Field-level diff of `hyplm-flash-20261106-model-dplm`** (base SHA-256 `66f5223330538ae3142a033f1e7d8cc95d99732e662d80b8a202305b921f12f2`, changed `e17d25b84c5a695add4c7cbdb8d6d4b949f58497c6d40ab2463b6538577065b1`; made by rdf-kg-mcp draft_change):

| Path | Change | Before | After |
| --- | --- | --- | --- |
| `/attributes/access` | changed | Public checkpoints, used by the HyPLM report through thin adapters around their reference implementations. | Public checkpoints, used by the HyPLM report through thin adapters around their reference implementations. The GitHub repository was archived (read-only) by its owner. |
| `/attributes/source_locator` | changed | Technical report Section 4, Appendix A 'Models', Table 1 and references | Technical report Section 4, Appendix A 'Models', Table 1 and references; Updated from issue rewire-bio/rewire-benchmark-data#1023 by the intake agent on 2027-01-01: access: https://github.com/bytedance/dplm: archive banner above the repository navigation (archived Oct 29, 2026, read-only), 'Public archive' in the repository header, and README section 'Model Checkpoints' |
