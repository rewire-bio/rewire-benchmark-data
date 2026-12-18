# Evaluation comparison objects in one shape

18 December 2026. Applied with `npm run records -- change` from a changes file written by
`python -m kb.format normalise` (kb/format/normalise.py).

## What changed

[record-contract.md](../record-contract.md) gives an evaluation's `comparison` nine fields
(`protocol_id`, `dataset_version`, `split`, `population`, `inputs`, `adaptation`,
`metric_implementation`, `aggregation`, `budget`), null when unknown. 8,137 of 25,269 evaluations
lacked one or more of them: 5,473 carried only `protocol_id` and `metric_implementation`, others two,
four, five or seven fields, from batches written before the contract settled.

This change appends each missing field as null on the 5,779 of those evaluations that no use-case
judgement pins. Fields already present keep their value and their place. A missing field and a null
one mean the same to every reader (`shared/omics/catalogue-query.ts` treats both as unknown, and an
unknown field blocks automatic comparison), so no comparison verdict changes.

Three MFASS v2 evaluations had `protocol_id` `mfass-v2`, which names no record; their assessment link
is `rewire-mfass-v2`, which the value was evidently meant to be. Their `protocol_id` now names it.

## What did not change

- No id, link, status, result or value.
- The 2,358 pinned evaluations (and a fourth MFASS v2 evaluation that is pinned) are left as they
  were, because `attributes.comparison` is a pinned field and changing it would withhold their
  judgements. Doing them needs a reviewed repin (`npm run use-cases:repin`).

## How it was checked

- `python -m kb.format check` before and after: `comparison.missing` 8,137 to 2,358,
  `comparison.protocol` 4 to 1. The baseline in `kb/format/baseline.json` holds the new counts, so
  a new evaluation without the nine fields fails CI.
- `kb/format/store.py` reproduces the provenance digest of all 97,634 records byte for byte, and
  `npm run records -- change` refuses any line whose digest differs from the record it writes.
- `npm run records -- check` passes after the change.
