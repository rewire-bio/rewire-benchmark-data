# Comparison shape on pinned evaluations, and the repin it needs

18 December 2026. Second stage of [2026-12-18-comparison-shape.md](2026-12-18-comparison-shape.md),
approved by Tim the same day ("Both, staged" on the storage review).

## What changed

The 2,358 evaluations that use-case judgements pin, and whose `comparison` lacked some of the nine
contract fields, get the missing fields as null, present fields untouched and in place. One pinned
MFASS v2 evaluation (`rewire-evaluation-baseline-kmer-position-v2`) had `protocol_id` `mfass-v2`,
which names no record; it now names its assessment `rewire-mfass-v2`. Written by
`python -m kb.format normalise --include-pinned`, applied with `npm run records -- change`.

This is a change of form, not of meaning: a missing comparison field and a null one are both
unknown to every reader, and no comparison verdict changes. So the judgements that rest on these
evaluations still hold, and they are re-pinned against the store as it now is.

## Which judgements were re-pinned

Only the claims whose pins changed because of this change, named one by one with
`npm run use-cases:repin -- <this review> <claim-id>...`. A claim is named when every record its
pins now report as changed is one of the evaluations changed here. Not `--all`: the 21 claims
that were already withheld before this change (their use case or protocol changed earlier) stay
withheld until they are reviewed again.

126 claims were re-pinned. Six more pin a changed evaluation but have status `excluded`, so the
repin tool refuses them and the release does not serve them; their pins are left as they were.

## How it was checked

- Before the change, every pinned claim's pins were compared with the store (`changedPins`): 858
  matched, 21 already differed.
- After the change and the repin, the same comparison: the same 21 differ, with the same records,
  plus the six excluded claims above; every other claim matches.
- `npm run records -- check` passes; `python -m kb.format check` reports `comparison.missing` 0
  and `comparison.protocol` 0, and the baseline is lowered to match.
