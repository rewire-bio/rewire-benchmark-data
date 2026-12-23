# Review: description of the majority-vote method, 2026-12-22

One record changes: `somatic-20261009-method-majority-vote`, the method "Majority-vote consensus of somatic callers". Only its `description` changes. Automated review only; no human review is claimed.

## The change

Before: "Ensemble that keeps a variant when at least a set number of the listed callers report it."

After: the same sentence, followed by "The number is a setting of this method: at least one caller is the union of the callers, every caller is their strict intersection, and a number between is a majority vote."

## Why

The store already files unions and strict intersections under this method. `somatic-20261009-config-wang2020-vote-3callers-min1` ("Union of 3 indel callers (at least 1)") and `somatic-hg008-20261011-config-strictintersection` ("Strict intersection of Mutect2, Strelka2 and DeepSomatic (all three callers)") are both `configuration_of` it, and the description of the second says "a configuration of Majority-vote consensus of somatic callers: Variant kept only when all three ... report it". The method's own description did not say that the two ends of the range belong to it.

That gap cost links. In the linking probe of 22 Dec 2026 (`kb/pipeline/agent/ledger-context.jsonl`), 97 gold values of doi:10.5281/zenodo.22998005 printed under "Union" or "StrictIntersection" were read correctly from the paper and then answered "new", because nothing in the candidate's description said a union is this method with the number set to one.

## What was checked

- The new text states only what the two configuration records above already state: at least one caller is a union, all callers is a strict intersection.
- No link, status, source or attribute changes, and no other record is touched.

## Remaining gaps

The effect on linking is measured by a gold replay of the link stage before and after this change, reported in `kb/pipeline/rounds.md`.
