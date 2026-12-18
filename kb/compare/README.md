# Compare a rebuilt store with the current one

Stage 5 eval of the rebuild. `compare.py` reads two record stores and reports whether the rebuilt
one still supports what the current one serves. See the module docstring for the measures.

    python kb/compare/compare.py                      # the current store against itself: the bar
    python kb/compare/compare.py --new <rebuilt root> --json report.json

`compare_paper(work_id, records)` does the same for one paper's rebuilt records and is the function
the pipeline's compare stage calls. The command exits 1 when a pinned result is changed or missing. Measured on 18 December 2026, current store
against itself: 9,051 pinned evaluations, 28,102 pinned reviewed results, all reproduced; 38,277 of
53,318 results (71.8%) are ready for comparison. Of the rest, 10,352 have a system that does not
resolve to a model, method, pipeline or service record, 2,747 a metric with no direction and 2,164
an evaluation with no stated origin.

Not yet compared: boards, discrepancy findings, audit findings and locator coverage before and
after. Those builders read a store root too, so they are the next measures to add here.

Why this gate exists: `/docs/use-cases.md` (pins) and
`research/downstream-requirements-2026-12-18.md` in the project files.
