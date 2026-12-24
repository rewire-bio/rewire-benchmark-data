# Merges, 24 December 2026

Tim approved these on 24 December 2026 ("Merge and remove the copies"): each paper filed under both
a `pmc:` and a `doi:` id becomes one work under the `doi:` id, and each unidentified work that is a
byte copy of a file a paper already holds is removed. Specification section 4.9.

Each line is the work that goes, the work that stays and the reason, tab separated.

- `trial.tsv`: one pair, run first.
- `twins.tsv`: the 80 papers filed twice, the trial pair included. A pair already merged is skipped.

The build is `archive-build.yml` with `merge=maintenance/merges-2026-12-24/<list>`.
