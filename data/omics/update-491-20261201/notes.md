# Intake for issue #491

Update GPN-Star: licence

Added by the intake agent (`.github/workflows/intake.yml`, prompt `agents/intake.md`) on 2026-12-01. Entities only: no evaluation, result or claim was extracted. Every record has status `discovered` until an independent review.

## Records

- `vep-uc-20261014-model-gpn-star (updated: licence)` (model, depth tier 1)

## Sources

- https://huggingface.co/songlab/gpn-star-hg38-v100-200m: already in the store as `model-pages-20261126-batch1-gpn-star-source-hf-api`, reused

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
| GPN-Star | licence | MIT (Hugging Face repository songlab/gpn-star-hg38-v100-200m, a GPN-Star checkpoint). The captured source does not state | Yes |

## Cost

| Model | Input | Cache write | Cache read | Output | Web searches | Web fetches | Estimated cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| claude-sonnet-5-5 | 588 | 2633 | 16518 | 647 | 0 | 1 | $0.0159 |
| claude-haiku-5-5 | 1024 | 0 | 0 | 158 | 0 | 0 | $0.0002 |
| Total | | | | | | | $0.0161 |

**Field-level diff of `vep-uc-20261014-model-gpn-star`** (base SHA-256 `18a7c125ffb232500bcad947bedb556d46392c392f37436aadeab25215705ceb`, changed `5ab70954f2120c8129347f213ef69d051df15fb5a220261f925a707ed2f75876`; made by rdf-kg-mcp draft_change):

| Path | Change | Before | After |
| --- | --- | --- | --- |
| `/attributes/source_locator` | changed | Abstract; availability statements | Abstract; availability statements; Updated from issue rewire-bio/rewire-benchmark-data#491 by the intake agent on 2026-12-01: licence: https://huggingface.co/songlab/gpn-star-hg38-v100-200m, repository header under the title and tags ("License: mit"); model card README is empty |
| `/attributes/licence` | changed | Not stated for the model in the captured source | MIT (licence tag of the Hugging Face repository songlab/gpn-star-hg38-v100-200m, the gpn-star-hg38-v100-200m checkpoint) |
