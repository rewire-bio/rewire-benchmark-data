# Paper Intake Benchmark

This document describes the reproducible benchmark harness for the paper intake pipeline (`kb/ingest.py`, `kb/promote.py`, `kb/ground.py`, `kb/paper_pipeline.py`, `kb/verify.py`, `kb/discrepancies.py`, and the TypeScript store validators `C14` to `C16`).

## Goal

Prior automated tests verified only synthetic fixtures and seven structured-text parity sources. This benchmark measures extraction, attachment, entity grounding, automated quality checks, repeatability, and cost across 40 held-out and stratified papers already checked into the store, plus store-wide grounding and known-finding gold sets.

All runs are deterministic and offline once archived source bytes are present in `data/archive/cache/`. No language model calls are made (`use_label_stage=False`). Where a metric cannot be measured (for example `0` items eligible or a field the pipeline does not produce), the scorecard reports `not measured` with the reason and never substitutes `0.0%`.

## Command Line Interface

```bash
# List archive source IDs required for the full benchmark
python3 kb/benchmark/run.py --set all --list-sources "$RUNNER_TEMP/bench-sources.txt"

# Run the benchmark over dev, test, or all (stages 1 to 7) with resume and 4 workers
python3 kb/benchmark/run.py --set all --workers 4 --resume --out "$RUNNER_TEMP/intake-benchmark-out"

# Check a scorecard against the committed baseline
python3 kb/benchmark/check.py --scorecard "$RUNNER_TEMP/intake-benchmark-out/scorecard.json" --baseline kb/benchmark/baseline.json

# Update baseline and dev-only adjudication samples from verified CI outputs
python3 kb/benchmark/check.py --write-baseline --scorecard <all-scorecard.json> --dev-scorecard <dev-scorecard.json>
python3 kb/benchmark/check.py --samples-dir <dev-samples-dir> --write-adjudication-dev kb/benchmark/adjudication
```

Each finished stage writes `stage-<n>.json` and updates `scorecard.json` and `scorecard.md` immediately, and each completed paper writes `papers/<source_id>.json` (and `stage5_kf/<source_id>_<hash12>.json` for Stage 5 known findings) so `--resume` skips completed stages and papers whose input hashes match. Both `scorecard.json` and `baseline.json` record `input_hashes` (`store_sha256` and `code_sha256`). If any stage raises, the harness records the error in `stage-<n>.json` and `scorecard.json`, continues the remaining stages, and exits non-zero at the end.

Run `python3 kb/benchmark/select_papers.py` to regenerate `kb/benchmark/papers.jsonl` deterministically from store metadata.

## Paper Set and Dev/Test Separation (`kb/benchmark/papers.jsonl`)

Each selected source has at least 10 results with status `source_checked` or `reproduced`, zero results written by `kb/promote.py`, a non-empty DOI, and at least one archived object. Duplicate DOIs and previously used reader-parity, fixture, or MassSpecGym design papers are excluded from sampling, except the two reader-development JATS XML papers (`2ome-lm-2025` and `clape-smb-2024`), which are pinned to `dev` and excluded from `test`.

All remaining eligible candidates are assigned to `dev` or `test` by a fixed parity check on the SHA-256 hash of their lowercase DOI (`int(sha256(doi)[:8], 16) % 2`), then ordered deterministically by `sha256("bench-v1:" + stratum + ":" + source_id)` within fixed stratum and subtype quotas totaling 40 unique DOIs (20 `dev`, 20 `test`):

- `jats_xml` (12 papers: 7 `dev` including the 2 pinned papers, 5 `test`): mixes articles with `jats-table-grid@1` tables (8) and full-text XML articles without table grids (4).
- `html` (6 papers: 2 `dev`, 4 `test`): mixes HTML pages carrying `html-table-grid@1` tables (4) and full-text HTML without HTML tables (2). Repository landing pages such as Zenodo file listings are excluded so the stratum measures article HTML.
- `html_403` (3 papers: 1 `dev`, 2 `test`): all three interstitial or challenge HTML captures among eligible DOI-bearing sources (PubMed Central browser-verification pages).
- `spreadsheet_or_csv` (11 papers: 6 `dev`, 5 `test`): mixes `.xlsx` workbooks (`ooxml-sheet-tsv@1`, 8), plain delimited `.csv` supplements (`text-utf8@1`, 1), and `.zip` supplementary containers (2).
- `pdf_only` (8 papers: 4 `dev`, 4 `test`): papers where every archived object across all sources sharing the DOI is a PDF (`pdf-text-layer@1`).

To keep held-out `test` details isolated:

- Pull-request CI runs `--set dev`. Known findings whose sources sit in the held-out `test` split (5 papers) run only in `--set all`.
- This document reports `test` totals in aggregate only and omits all per-paper `test` scores, failure examples, and drop breakdowns.
- Committed adjudication samples (`kb/benchmark/adjudication/*.jsonl`) contain only `dev` and external non-test rows.
- Every sample row checks `_is_open_access_source(obj_meta, source_rec)` (`visibility == "public"` and `archive_tier` in `{"t0-public", "t1-public-nc"}` without `"all rights reserved"`, `"no reuse"`, `"publisher copyright"`, or `"nd"` restrictions) and strips `table_text` on non-open-access sources (`t3-verbatim-nd-nc`, `t4-private`, or restricted licences).

## Stages and Gold Rules

1. **Coverage (Stage 1).** Share of papers yielding at least one table and at least one numeric candidate per stratum and overall. Zero-yield runs are classified into `no_machine_readable_layer`, `layer_present_but_no_grid`, `fetch_refused`, or `cache_missing`.

2. **Cells (Stage 2).** Non-circular recall against `source_checked` and `reproduced` store results (excluding `promoted_by`) using position-first 1-to-1 pairing:
   - **Position-matched recall (`position_matched`):** both the gold result and pipeline candidate have cell positions (sheet plus cell reference, or normalised row label plus column header / leaf suffix) and they agree. Cell references inside `mean`/`value`/`est` parentheses (for example `Sheet1!A38:E38 (mean D38, SD E38)`), standalone `fig2hi!K7`, prefix forms such as `S1 Table cell B5` and `SuppS2`, zip `container_path` resolved via `layer_sha256`, and single-sheet `Sheet1` fallback are parsed.
   - **Unique-value recall (`unique_value_matched`):** position is absent on at least one side, and the normalised table plus numeric/printed value appears once on the gold side and once in compatible pipeline tables.
   - **Headline recall:** `position_matched + unique_value_matched` divided by `gold_results_total`. Remaining matching values in a compatible table that lack unique/position resolution (including position-collision ties) are counted under `ambiguous` and excluded from recall.
   - Any gold locator still lacking a table or sheet token is reported in `unparsed_gold_locators` with counts by form and non-test examples. Headline recall is also reported excluding the three largest papers (`sahraeian2022`, `kedzierska2025`, `ppiemb-source-bbag313`) so large spreadsheets do not mask behaviour across the rest of the cohort.
   - Unmatched raw candidates and promoted cells without gold matches are sampled stratified round-robin across papers (`20 dev`, `40 test` in `all` CI artifacts; half promoted and half unmatched where available) with `table_text` included only when `_is_open_access_source` is true.

3. **Attachment and Promotion Drop Reasons (Stage 3).**
   - Attachment is scored on grounded output (`linked_batch.jsonl` after `ground_promoted_batch`), not pre-grounding `batch_records`.
   - `split` and `dataset_or_subset` are reported as `"not measured: the pipeline does not produce this field"` and excluded from `baseline.json` comparisons, because `kb/promote.py` emits no structured split and always creates a new `dataset_subset` record named from the table caption. They are replaced in tracked metrics by `dataset_linked_to_existing` (`same_data_as` link in `linked_batch.jsonl` pointing to an existing store `dataset` or `dataset_subset` record).
   - Field agreement (`reported_name`, `metric`, `direction`, `unit`, plus `dataset_linked_to_existing`) is reported separately for the two reader-development papers (`2ome-lm-2025`, `clape-smb-2024`) and for all other papers. Both values are preserved on disagreements alongside open-access-gated `table_text`.
   - Promotion drop reasons for matched gold cells are read directly from `promote.json` (`excluded_cells` reasons, table `shape_reason`, and `already_in_store`) per paper and overall.

4. **Grounding (Stage 4).**
   - Gold configurations come from `e8832746^` carrying `configuration_of` or `variant_of`, traced to active canonical roots (`model`, `method`, `pipeline`, `service`) on `main` (`pre554_configurations`, `2921` evaluated).
   - `curation_grounding` (`kb/curation/grounding.jsonl`) is dropped rather than scored as a second gold dataset: all `120` unique configuration IDs in that file already appear in `pre554_configurations` (merely weighted by observation count to `465` rows), and its `system_key` encodes sub-entity checkpoint/variant slugs rather than canonical root IDs.
   - `gold_parent_links_provenance`: inspection of the `2921` gold configurations at `e8832746^` shows their parent links were created primarily by paper-reading extraction batches (`2,627` `records:add`, `243` `addUseCaseCoverage`, and `50` other review batches) plus targeted agent remediation batches (`amp-feng-parent-links`, `alphagenome-comparators`), not by a bulk name-matching script.
   - All non-matching `decide_configuration` predictions are classified into three buckets: `uses_model_target` (predicted ID equals the configuration's own `uses_model` target), `variant_or_family_related` (`variant_of` ancestor or descendant of the gold parent), and `wrong` (unrelated entity).
   - `_reported_name_matches_parent` is scored in both default (`strict=False`) and strict (`strict=True`) modes. Default mode is labeled `tuned on this gold` because its normalization rules were tuned against these store configurations.

5. **Quality Checks (Stage 5).** Evaluates all 10 checks in `run_paper_qc`, `kb/discrepancies.py`, and TypeScript store validators `C14` to `C16` (when `node_modules/.bin/tsx` is present):
   - Known-finding targets and discrepancy negative controls are committed in `kb/benchmark/known_findings.jsonl`, backed by `kb/benchmark/evidence_concerns_classification.jsonl` which classifies all `64` store `evidence_concerns` entries into `numeric-pattern` (`12`), `prose-versus-table` (`16`), `methodology` (`33`), `licensing` (`1`), and `other` (`2`).
   - Targets are deduplicated to one finding per real error (`14` items in `all`, `8` items in `dev`): only discrepancy reviews whose latest claim outcome is `confirmed-error` or `awaiting-correction` (`1` unique discrepancy of `20`, `discrepancy-52a714eb6bb63442`, deduplicated with `alphagenome_off_by_one` and its `evidence_concerns` entry so Alavi counts once), `bergquist_copy_of_pejaver` (`1` item), and the `12` `numeric-pattern` evidence concerns. The `17` resolved discrepancy reviews (`13` `explained`, `4` `false-positive`) form a separate negative-control set where raised checks count as false alarms. MassSpecGym design papers remain reported on their own excluded row.
   - Because the `discrepancy_review` bucket was originally surfaced by `kb/discrepancies.py`, those cases verify that the isolated paper pipeline path reproduces the finder rather than serving as an independent test of finder validity.
   - Each finding runs in an isolated workspace stripping only the evaluated paper's own study (`{sid}` and its `companion_of` sources), preserving companion study results from other studies referenced on discrepancy claims.
   - Each finding is tracked through a four-step funnel: `paper_readable`, `tables_extracted`, `cells_promoted`, and `expected_check_raised` (requiring an expected check rule to match the named target record IDs or target values rather than counting any unrelated flag on the paper).
   - Seeded single faults are injected with fixed seed into unmodified promoted batches of every clean eligible paper that retains cells (`dev` or `test`). The scorecard reports `n papers eligible` (`eligible_dev_papers`, `eligible_test_papers`) and prints `test_half_status: not measured: 0 test papers kept promoted cells` whenever zero clean `test` papers retain cells.

6. **Repeatability (Stage 6).** Runs every selected paper twice in isolated directories and reports both end-to-end repeatability and per-step repeatability (`extraction`, `promotion`, `grounding`). Steps with zero papers producing output report `not measured: 0 papers produced <step> output` rather than `0.0%`.

7. **Cost (Stage 7).** Measures per-paper, per-substep, and per-stage wall-clock seconds, traced Python allocation peak MiB, and process RSS peak MiB outside the hashed scorecard payload.

## Regression Gate and Tolerances

`kb/benchmark/check.py` compares `scorecard.json` against the matching split entry (`dev` or `all`) in `kb/benchmark/baseline.json` and exits non-zero on any regression or structural failure:

- **Hard structural failures:** any baseline stage missing (`missing_stage`) or marked failed (`failed_stage`), any baseline metric omitted (`missing_metrics`), empty tracked baseline metrics (`empty_baseline_metrics`), any paper or Stage 5 item in `cache_missing` (including missing R2 archive credentials, refusing runs with smaller denominators or `--write-baseline`), any changed metric denominator (`denominator_mismatches`), or any previously `measured` metric becoming `not_measured`.
- **Not-measured transitions:** metrics recorded as `not_measured` remain tracked as `not_measured`; transitioning from `not_measured` to `measured` is reported as a change without failing.
- **Gold movement detection:** `check.py` compares `input_hashes.store_sha256` and `input_hashes.code_sha256` against the baseline and notes when `store_sha256` changed so score or denominator shifts after store data merges are explained.
- **Tolerances:** Stage 1, Stage 2, Stage 3 (`agreement_all`, `agreement_populated`, `dataset_linked_to_existing`), Stage 4 rates, and Stage 5 recall / false-alarm / seeded rates allow `0.01`; Stage 4 `wrong_parent_total` and `wrong_parent_genuinely_wrong` allow `+1`; Stage 5 unmodified clean-paper flags allow `+2`; Stage 6 repeatability tolerance is `0.0`.

## CI Workflow

The `.github/workflows/intake-benchmark.yml` workflow triggers on pull requests and `main` pushes touching `kb/**`, `inbox/**`, `docs/intake-benchmark.md`, or `.github/workflows/intake-benchmark.yml`, plus nightly schedule and manual `workflow_dispatch`. Pull requests run `--set dev`; `main` pushes and nightly runs execute `--set all`. Every workflow step passes inputs through `env:`, requires R2 archive credentials (`R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`) before running `run.py`, verifies clean `git status --porcelain`, absent `kb/build`, and unchanged `data/archive/cache` after the benchmark, uploads the full output directory as an artifact, and checks the scorecard against `kb/benchmark/baseline.json`.

## Live Scorecard Results

Pending verified Round 3 GitHub Actions CI runs on branch `intake-benchmark` (results from both `--set all` and `--set dev` will be populated here and committed in `kb/benchmark/baseline.json` after the CI measurement runs complete).

### Performance History Context

| Phase / Stage | Round 1 `dev` (`011f389`, 1 worker, run `47153314818`) | Round 2 `dev` (`d3b616e`, 4 workers, run `47168483107`) | Round 2 `all` (`d3b616e`, 4 workers, run `47168498157`) |
| --- | ---: | ---: | ---: |
| `base_db_build` | 12.93s | 7.59s | 10.83s |
| `papers_1_2_3_6_7` | 1825.90s | 339.52s | 597.56s |
| `stage4` | 139.37s | 43.73s | 54.30s |
| `stage5` | 1218.22s | 198.52s | 233.65s |
| Total wall seconds | 3199.30s | 591.58s | 899.33s |
| Max Python alloc / RSS | 1201.25 MiB / 3745.74 MiB | 840.27 MiB / 3273.73 MiB | 840.33 MiB / 3389.57 MiB |

## What Each Number Does Not Tell You

- **Stage 1 table and candidate share:** measures only whether `kb/ingest.py` emits at least one structured table and numeric token on the single primary archived artifact selected for each source. It says nothing about whether all tables in a paper or separate supplementary spreadsheets were captured, nor whether optical tables inside PDFs (`pdf_only`) or `<graphic>` images could be read.
- **Stage 2 cell recall and ambiguous count:** measures alignment against checked store results on the selected primary artifact. Results located in figures, prose, or separate supplementary files (`unparsed_gold_locators` and cross-file splits such as `somatic-20261009-source-guille2025`) remain in the recall denominator so completeness gaps are visible. Conversely, `position_matched + unique_value_matched` excludes `ambiguous` table-plus-value collisions rather than guessing row assignments, and precision over unmatched candidates is only bounded by manual adjudication of a 60-cell stratified sample.
- **Stage 3 attachment and promotion drop reasons:** attachment agreement outside `2ome-lm-2025` and `clape-smb-2024` reflects only the tiny fraction of matched cells that survive `kb/promote.py`, so low non-dev sample counts have wide uncertainty. Likewise, `dataset_linked_to_existing` tests automatic linking against store datasets/subsets while `split` and `dataset_or_subset` agreement stay `not measured` until `kb/promote.py` emits structured split extraction and stops always minting caption-named `dataset_subset` records.
- **Stage 4 grounding accuracy and verifier pass rates:** `decide_configuration` abstains on roughly two thirds of `pre554_configurations`, so high accuracy among non-abstained predictions leaves coverage unmeasured for most legacy names; `verify_name_rule` default mode is explicitly tuned on this gold, so its pass rate cannot be interpreted as held-out generalization.
- **Stage 5 known findings and seeded faults:** discrepancy-review recall tests whether the isolated paper pipeline path reproduces `kb/discrepancies.py`, not whether `kb/discrepancies.py` itself avoids false assumptions or covers every error type; `17` resolved discrepancy reviews only bound false alarms on known past disputes. Seeded faults cannot measure held-out `test` detection while zero clean `test` papers keep promoted cells (`use_label_stage=False`).
- **Stage 6 per-step repeatability:** end-to-end equality can look near `100%` simply because papers fail early with empty promotion or grounding outputs; per-step `by_step` rates mark zero-output steps as `not measured` instead of conflating trivial empty runs with deterministic promotion or grounding.
