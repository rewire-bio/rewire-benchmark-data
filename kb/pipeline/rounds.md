# End-to-end rounds on the dev gold papers

Each row is one `pipeline run --gold` in the `pipeline.yml` workflow (set gold, limit 0). The
end-to-end score (e2e) is the share of scored cells that are extracted, recorded, linked to the
right system, given the right metric and comparison-ready (`kb/pipeline/e2e.py`). The steps are
cumulative: each column is the share still right after that step.

Rules for a round: change one thing, replay, and keep the change only if its step and e2e rise.
Write the row whether the change is kept or not, so an idea that failed is not tried again. The
run report (artifact of the run) holds the per-paper counts and, since round 9, examples of the
cells each step lost.

| # | Date (UTC) | Run | Change tried | Cells | Extr. | Rec. | Linked | Metric | Ready (e2e) | Kept? |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 19 Dec 00:13 | 50412422737 | first full replay | 11,393 | | | | | 0.0007 | scoring artefact, fixed by PR 707 |
| 2 | 19 Dec 01:36 | 50425647342 | extractor bda1bcefd344 | | 0.88 | 0.84 | 0.61 | | 0.02 | yes |
| 3 | 19 Dec 03:26 | 50437327468 | compare by content, origin and direction (PRs 706, 709, 710) | 1,457 | 0.92 | 0.89 | 0.54 | | 0.06 | yes |
| 4 | 19 Dec 04:43 | 50444522701 | records makes a paper's new systems (PR 716); new-system rule (PR 717) | 1,548 | 0.91 | 0.87 | 0.52 | | 0.13 | yes |
| 5 | 19 Dec 05:19 | 50447967413 | extractor 382a205934ff | | | | 0.64 | | 0.20 | yes |
| 6 | 19 Dec 07:44 | 50461094020 | metric step in e2e, directed cells only (PR 721); extractor e2a2f0778024 | 922 | 0.91 | 0.88 | 0.59 | 0.25 | 0.25 | yes (stricter scoring) |
| 7 | 19 Dec 12:01 | 50484533508 | metric step reads concept names, close metrics count (PRs 728, 730); extractor 3724c8b86e9f | 625 | 0.93 | 0.89 | 0.76 | 0.50 | 0.46 | yes |
| 8 | 19 Dec 13:52 | 50495204154 | link stage with the model matcher (PR 740) | | | | | | | no result: API credit spent |

Stage evals in round 7: extract F1 0.81 (PDF tables 0.50, text 0.67); link found 0.67, wrong 0.05;
records kept 0.89; compare comparison_ready 0.60, pinned kept 0.15.
