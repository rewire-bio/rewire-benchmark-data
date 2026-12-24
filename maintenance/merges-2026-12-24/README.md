# Merges, 24 December 2026

Tim approved these on 24 December 2026 ("Merge and remove the copies"): each paper filed under both
a `pmc:` and a `doi:` id becomes one work under the `doi:` id, and each unidentified work that is a
byte copy of a file a paper already holds is removed. Specification section 4.9.

Each line is the work that goes, the work that stays and the reason, tab separated.

- `trial.tsv`: one pair, run first.
- `twins.tsv`: the 80 papers filed twice, the trial pair included. A pair already merged is skipped.

- `copies.tsv`: the 175 unidentified works that are a byte copy of an article PDF a paper holds, from the
  listing of build 51574442154. Run after `twins.tsv`: 4 of them copy a file that only the `pmc:` twin of
  a paper held, and name the `doi:` work it was merged into. One file is held by two papers
  (`doi:10.1101/2022.01.21.22269647` and `doi:10.3390/pathogens11030340`); its copy goes to the second.

The same listing names 36 more unidentified works that copy a supplement or data file a work holds.
They are not on a list: Tim has not been asked about them.

The build is `archive-build.yml` with `merge=maintenance/merges-2026-12-24/<list>`.
