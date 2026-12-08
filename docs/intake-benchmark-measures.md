# Intake benchmark: what is measured and why

`docs/intake-benchmark.md` describes how the benchmark runs and what its scorecard holds today. This
page is the wider map: every measure the intake pipeline should be held to, the capability each one
supports, and which of them the benchmark measures so far. A measure marked "not measured" is a gap
in the benchmark, not a zero.

## Capabilities the store has to support

| | Capability | What it needs from ingestion |
| --- | --- | --- |
| K1 | Accurate benchmark numbers | The right value, with metric, unit and direction, traceable to a cell |
| K2 | Leaderboards per use case | Results linked to canonical model, dataset, split and protocol so they can be compared |
| K3 | Use-case pages that recommend | Coverage of the studies for a use case, and correct ordering |
| K4 | Model pages | Every result for a model found under one model record, variants kept apart |
| K5 | Discrepancy investigations and automatic QC | Checks that flag real problems and stay quiet on clean papers |
| K6 | Rebuild from scratch, about 1,000 papers | Stored answers replay exactly; a fresh run with a model in it agrees closely (measured, not required to be identical); every paper ends in a stated outcome; known cost and speed |
| K7 | Sharing entries with developers | Provenance a developer can check: source file, table, row, column |
| K8 | Community and reproduced results | The same intake path works for a submitted table as for a paper |
| K9 | Test-data contamination | For each model and benchmark, whether the benchmark's test data was in the model's training data: needs models linked to training datasets, benchmarks linked to their datasets, and dataset lineage |

Out of scope for ingestion measures: model page prose (purpose, architecture, how to run), Rewire's
own benchmarks, consultancy and the blog. Model pages are served here only through K4: all of a
model's results sitting under one record.

## What a leaderboard row needs, and what the pipeline produces today

From `kb/board.py` (`GROUP_QUERY` over `observation_v`, `kb/migrate.py`). A result reaches a board
only when every link below is present and right. This chain is what "canonical linking" means here,
and each link gets its own coverage and accuracy measure in section D.

| Link | Where the store holds it | Pipeline today |
| --- | --- | --- |
| Value, metric, direction (must be higher or lower), unit | result attributes | Produced; agreement 97 to 100% on matched cells |
| Result to evaluation | `evaluation` link | Produced (new evaluation each time) |
| Evaluation to configuration | `system` link | Produced |
| Configuration to parent model | `configuration_of`, `variant_of`, `alias_of`, `family` | `kb/ground.py` runs; not yet scored on pipeline output |
| Evaluation to protocol, task or benchmark | `assessment` link | A new protocol unless the reader has already decided an existing one; how often that happens is not measured |
| Protocol to task | `evaluates_task` | Only when exactly one task follows from a linked dataset |
| Dataset | `data` links, `same_data_as` | New caption-named subset; linked to an existing one for 1 of 813 |
| Split and conditions | `attributes.comparison.split`, `conditions` (conditions enter the grouping; split is not a grouping key of its own) | Not produced |
| Assessment to use case | use case `assessed_by` plus a claim with relevance direct or proxy | Not produced (curated only) |
| Public and current | the result, evaluation, assessment and parent are public; the result is not disputed, excluded or superseded | Promoted results are not public until verified |
| Study | `source_ids` grouped by DOI | Produced |

Consequence: a pipeline result is rarely comparable with anything, because it usually sits on its
own new protocol and dataset subset. Reading more cells will not move the leaderboards until the
protocol and dataset links are made. This is the main thing the current benchmark does not show.

## The measures

Status: M = measured today, P = partly, N = not measured. "Now" is the latest value where one exists,
as of 4 December 2026, with its set: (40) the benchmark's 40 papers on main, run 47289817209; (dev20) its development half on the PDF
reader's pull request, run 47297637186, not yet on main; (sample) a one-off local count over the 139
development-half sources, not a benchmark run. Values marked "ceiling" come from a substring
test and overstate.
Each measure is reported for rules only and for rules plus agent, on the development half and as
totals on the held-back half.

### A. Gathering: did we collect the publication's files

| Measure | Definition | Serves | Status | Now |
| --- | --- | --- | --- | --- |
| A1 Value in archive | Share of store results whose printed value is in an archived file of its sources, next to a token of its row or column label; reported separately for values of four or more significant characters | K1 K3 K6 | P (one-off, value only) | ceiling 79% (sample); so at least 15% absent |
| A2 Referenced tables archived | Of the tables and supplementary tables a paper's text names, share found in an archived file | K1 K3 | N | |
| A3 Inventory recall | Of files the publication offers (formats, supplements, data deposits), share archived; hand-listed gold for a sample | K3 K6 | N | |
| A4 Stated outcome | Share of fetch failures with a recorded reason (refused, login, not offered) | K6 | P | 3 of 40 refused |
| A5 Right version | Archived copy is the version the store cites (version of record or the stated preprint version) | K1 K7 | N | |

### B. Reading: did we get the tables and cells

| Measure | Definition | Serves | Status | Now |
| --- | --- | --- | --- | --- |
| B1 Papers with a table read | | K6 | M | 21 of 40 |
| B2 Cell recall | Store results found at the right table, row and column (a minority pair by a value unique in its table, not by position) | K1 | M | 26.1% (40); 32.6% (dev20) |
| B3 Row and column fidelity | Value found but row label lost, or column differs | K1 K7 | M | 54 and 32 (40); 1,595 and 73 (dev20) |
| B4 Cell precision | Of cells read, share that are correct transcriptions; adjudicated sample per file type | K1 | N | |
| B5 Text-layer confirmation | For model-read tables, share of returned rows the source text confirms | K1 K6 | P (in reader stats) | 2,763 of 3,053 rows (sample). The "99% of values read" figure is a value-only ceiling: on the one paper CI scored, all values were read and 59 of 2,464 paired |
| B6 Caption and header captured | Tables with caption, full header path and compound row label | K2 | N | |
| B7 Uncertainty read | Intervals, plus or minus, n read where printed | K1 K5 | N | |

### C. Interpretation: is the cell turned into the right result

| Measure | Definition | Serves | Status | Now |
| --- | --- | --- | --- | --- |
| C1 Promotion yield | Found cells that become a result | K1 K6 | M | 928 of 2,374 (40) |
| C2 Field agreement | Metric, direction, unit, reported name against the store | K1 | M | 99.4, 100, 97.4, 99.5% (40) |
| C3 Dataset, split, conditions | Same, for dataset or subset, split and stated conditions | K2 | N ("not measured") | |
| C4 Refusal correctness | Of refused tables, share that are truly not result tables; adjudicated | K1 K6 | N | |
| C5 Result precision | Of promoted results, share correct on value, metric, unit and system; adjudicated sample | K1 | P (20 cells once) | 11 of 20 |
| C6 Variant kept apart | Ablation, backbone and size variants not credited to the parent | K4 | N | |

### D. Canonical linking: is it attached to the right records

| Measure | Definition | Serves | Status | Now |
| --- | --- | --- | --- | --- |
| D1 Model link coverage | Share of promoted results whose configuration is linked to a parent record | K2 K4 | N on pipeline output | (the grounding rule alone, on the store's 2,921 configurations: 1,028 decided, of which 989 right and 39 not matching; 1,893 undecided) |
| D2 Model link accuracy | Of linked, share on the same parent as the store's matched result; split into wrong model, wrong variant, family only | K2 K4 | N on pipeline output | (rule alone: 99.8% of decisions) |
| D3 Dataset link coverage and accuracy | Linked to an existing dataset record, and to the one the store's matched result uses | K2 K3 | P (coverage only) | 1 of 813 (development half on main) |
| D4 Protocol, task and benchmark link | Evaluation linked to an existing protocol, task or benchmark record, and to the right one | K2 K3 | N | |
| D9 Use-case reach | Results whose assessment is one a use case is assessed by | K3 | N | |
| D5 Metric canonicalised | Header mapped to the right vocabulary concept; ambiguous headers refused | K1 K2 | P (inside C2) | |
| D6 Duplicate creation | New record created for an entity the store already has, per kind | K4 K6 | N | |
| D7 False merge | Two different entities linked to one record | K4 | N | |
| D8 New-entity precision | Proposed new models and datasets that are genuinely new | K4 K6 | N | |

How C3 and D are scored: for every pair of a store result and its matched pipeline result, walk the
store's chain (configuration, parent, assessment, task, dataset, split) and compare link by link.
Each measure is reported over two denominators: matched and promoted results, and all store results.

From-scratch variant: with no store to link to, linking becomes co-reference. Measured as pairwise
precision and recall of "these two mentions are the same entity" against the store's grouping, per
kind (model, dataset, protocol).

### E. Comparability: does the rebuilt store reproduce the product

| Measure | Definition | Serves | Status | Now |
| --- | --- | --- | --- | --- |
| E1 Leaderboard-ready results | Store results reproduced with value, metric, unit, model, dataset, split and protocol all right. The headline. | K2 K3 | N | expected near zero |
| E2 Group assignment | Results placed in the same comparable group as the store places them | K2 | N | |
| E3 Board reproduction | Per use case: rows reproduced, top-1 and top-3 agreement, rank correlation against the curated board | K2 K3 | N | |
| E4 Use cases covered | Use cases whose board can be rebuilt with at least two studies | K3 | N | |

### F. Quality checks

| Measure | Definition | Serves | Status | Now |
| --- | --- | --- | --- | --- |
| F1 Known-problem recall | Known problems the checks flag | K5 | M | 0 of 7 (development set, 7 December) |
| F2 False alarms | Flags on papers whose discrepancy reviews were resolved as no problem. Few of them promote any result today, so this is a weak test | K5 | M | 0 of 6 (development set, 7 December) |
| F3 Seeded faults | Planted errors detected | K5 | M (smoke test) | 8 of 8 |
| F4 Disagreement recall | Of the store's recorded cross-study disagreements, share re-found from pipeline output alone | K5 | N | |
| F5 Flag precision | Of flags raised on new output, share that are real; adjudicated | K5 K7 | N | 2,326 out-of-range flags on one paper (dev20), read as a real unit error |
| F6 Within-paper checks | Table arithmetic, copied columns, value outside its interval | K5 | N (6 known problems wait on a check that does not exist) | |
| F7 Store audit checks on pipeline output | The ten `kb/audit.py` checks (split studies, unparented configurations, duplicate evaluation metric and others) run on the rebuilt store | K5 K6 | N (not called by the benchmark) | |

### I. Contamination: is a score inflated because the model saw the test data

The store today holds this only as free text on some records (`training_data` 106, `training_overlap`
166, `score_training_overlap` 41 occurrences) and has no link from a model to a dataset it was trained
on. Protocols link to data (`uses_data`, 1,199) and subsets to datasets (`part_of`, `same_data_as`).
So the chain model, training data, lineage, benchmark data cannot be followed by a query yet. A new
link relation (`trained_on`, from model or configuration to dataset, with a role: pretraining,
fine-tuning, validation) and a dataset lineage relation (`derived_from`, `overlaps_with`) are needed
before these can be measured.

| Measure | Definition | Serves | Status | Now |
| --- | --- | --- | --- | --- |
| I1 Training-data link coverage | Models and configurations with at least one `trained_on` link to a dataset record, where the paper states its training data | K9 K4 | N (no such link) | free text on 106 records |
| I2 Training-data link accuracy | Of those links, share to the right dataset and version, against a hand-labelled set | K9 | N | |
| I3 Benchmark-data link coverage and accuracy | Protocols and benchmarks linked to the dataset and split they test on | K9 K2 | P (`uses_data` exists, accuracy unmeasured) | |
| I4 Lineage coverage | Datasets with their parent, version and known overlaps linked (a subset of UniRef, a later ClinVar release) | K9 | N | |
| I5 Contamination status known | Share of leaderboard rows (model on benchmark) where the status is decided: no overlap, overlap, stated by the paper, or unknown | K9 K2 K3 | N | |
| I6 Stated-overlap recall | Of overlaps a paper itself reports (held-out by homology, temporal split, "trained on the test set of"), share captured | K9 K5 | N | |
| I7 Known-leak recall | Of documented contamination cases in the literature for our use cases, share the store flags | K9 K5 | N | |

If low: a board ranks a model first because it memorised the test set, and the site cannot say so.

### G. Provenance and safety

| Measure | Definition | Serves | Status | Now |
| --- | --- | --- | --- | --- |
| G1 Locator resolves | Results whose locator points at a cell span in an archived layer and re-reads to the value | K7 K1 | P | |
| G2 Verifier agreement | Promoted results the verifier passes; verifier's own error rate on a labelled sample | K1 | N | |
| G3 Gate leak | Unverified promoted results reaching public output | K1 | N (a store check enforces it; the scorecard does not report it) | |

### H. Repeatability and operations

| Measure | Definition | Serves | Status | Now |
| --- | --- | --- | --- | --- |
| H1 Replay repeatability | Same paper twice, same output (stored model answers replayed). Must be exact | K6 | M | 40 of 40 |
| H2 Fresh-run agreement | Two runs with no stored answers: share of results identical, and share differing only in a link or label. Tracked with a target, not required to be 100% | K6 | N | |
| H3 Speed | Wall time per paper and per stage (gather, read, promote, link, check); median and 95th percentile; papers per hour at a given concurrency | K6 | P (seconds per stage recorded, not gated) | promote 101 to 139 s on large papers (dev20) |
| H4 Model cost | Calls, input and output tokens, and estimated spend per paper and per stage; spend per result produced; share of calls answered from store | K6 | P (reader only) | about 0.2 cents a PDF page, $1.26 for 24 PDFs (sample) |
| H5 Projected rebuild cost | Time and spend for 1,000 papers, extrapolated from the development tier by file type, with the measured spread | K6 | N | |
| H6 Benchmark's own cost | Wall time and spend of one smoke, development and held-back run | K6 | P | smoke about 15 to 40 minutes |
| H7 Every paper accounted for | Share of papers ending in results or a named reason | K6 | P | |

### What goes wrong when a family is low

| Family | If it is low | K1 | K2 | K3 | K4 | K5 | K6 | K7 | K8 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A Gathering | Results are missing and nobody knows; a use case looks thinner than the literature | x | | x | | | x | | |
| B Reading | Numbers are missing or sit on the wrong row; a wrong number is published | x | | | | | x | x | x |
| C Interpretation | Right number, wrong meaning: accuracy read as F1, percent as fraction | x | x | | x | | | | x |
| D Linking | Results cannot be compared; one model appears as five; variants pollute a parent | | x | x | x | | x | | |
| E Comparability | Boards are empty or ordered wrongly even though the numbers are right | | x | x | | | | | |
| F Checks | Errors reach the site, or reviewers drown in false flags | x | | | | x | | x | |
| G Provenance | A developer cannot check a number; a dispute cannot be settled | x | | | | x | | x | |
| H Operations | A rebuild is not repeatable, too slow or not affordable | | | | | | x | | |
| I Contamination | A model tops a board on data it was trained on and the site cannot say so | | x | x | x | x | | | |

K9 is served by family I, and by D3 and D4, which it depends on.

## Gold sets, samples and tiers

### Three kinds of gold, because the store alone cannot score precision

1. **Store as recall gold** (exists). 53,318 hand-curated results, 25,269 evaluations, 5,686
   configurations, 1,671 protocols, 838 datasets, 407 models. Good for "did we find it"; cannot
   say whether an extra result is wrong.
2. **Exhaustive gold on a small set** (new). 12 development and 12 held-back papers, stratified by
   file type, where every result table is fully transcribed and linked (model, dataset, split,
   protocol, metric, unit). Built by two independent model annotators from the source files, with
   disagreements settled by a third pass. Calibration: the gold
   must reproduce the store's curated results for the same papers, and that rate is reported, since
   model annotators share failure modes with a model reader. Drawn only from papers whose licence
   allows the transcription to be committed to a public repository. This is what makes
   precision (B4, C4, C5), new-entity precision (D8) and duplicates (D6) measurable.
3. **Adjudicated samples** (exists in outline: `kb/benchmark/adjudication/`). A fixed draw per stage
   and file type from each run's output, labelled once and reused while the cell is unchanged.

Plus four special sets: contamination gold (for 30 models, the training datasets their papers
state, hand-labelled, and 20 documented overlap cases between a model's training data and a
benchmark), linking pairs (name to record, from the store's 2,921 parent links and
dataset links, with hard negatives), the store's recorded disagreements as QC gold (F4), and a
hand-listed file inventory for 30 publications (A3).

### Sample and tiers

The split rule stays (DOI hash), so the held-back half is never tuned on.

| Tier | Papers | When | Purpose |
| --- | --- | --- | --- |
| Smoke | the current 40 | every pull request | catch regressions in about 15 minutes |
| Development | all 139 development-half sources | nightly, and on demand | the numbers work is steered by |
| Held-back | all 181 held-back sources | on main, totals only | the honest number |
| Rebuild | whole store, then 1,000 new papers | per milestone | E3 and E4, and cost |

### Comparisons every run reports

Rules only against rules plus agent; per file type; per stage loss (a funnel from "result exists"
to "leaderboard-ready") so the largest loss is always visible.

## What a rebuild seeds

A rebuild keeps the curated entities (models, datasets,
tasks, benchmarks, protocols, use cases and their mappings) and rebuilds the evidence (evaluations
and results) from papers. Linking is then scored against existing records. The from-scratch
co-reference variant is reported beside it, so the cost of not seeding is known.
