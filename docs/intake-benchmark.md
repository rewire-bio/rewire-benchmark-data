# Paper Intake Benchmark

This document describes the reproducible benchmark harness for the paper intake pipeline (`kb/ingest.py`, `kb/promote.py`, `kb/ground.py`, `kb/paper_pipeline.py`, `kb/verify.py`, `kb/discrepancies.py`, and the TypeScript store validators `C14` to `C16`).

The full list of measures the pipeline should be held to, and which of them this benchmark covers so far, is in [intake-benchmark-measures.md](intake-benchmark-measures.md).

## Goal

Prior automated tests verified only synthetic fixtures and seven structured-text parity sources. This benchmark measures extraction, attachment, entity grounding, automated quality checks, repeatability, and cost across 121 stratified papers already checked into the store (40 `dev`, 77 held-back `test`, and 4 `dev-gold` papers moved out of `test` for the extraction gold standard), plus store-wide grounding and known-finding gold sets.

All runs are deterministic and offline once archived source bytes are present in `data/archive/cache/`. No language model calls are made (`use_label_stage=False`). Where a metric cannot be measured (for example `0` items eligible or a field the pipeline does not produce), the scorecard reports `not measured` with the reason and never substitutes `0.0%`.

## Command Line Interface

```bash
# List archive source IDs required for the full benchmark
python3 kb/benchmark/run.py --set all --list-sources "$RUNNER_TEMP/bench-sources.txt"

# Run the benchmark over dev, test, or all (stages 1 to 7) with resume and 4 workers
python3 kb/benchmark/run.py --set all --workers 4 --resume --out "$RUNNER_TEMP/intake-benchmark-out"

# Check a scorecard against the committed baseline
python3 kb/benchmark/check.py --scorecard "$RUNNER_TEMP/intake-benchmark-out/scorecard.json" --baseline kb/benchmark/baseline.json

# Run the original 40 papers only and compare with the frozen cohort v1 baseline
python3 kb/benchmark/run.py --set dev --cohort v1 --workers 4 --out "$RUNNER_TEMP/intake-benchmark-v1"
python3 kb/benchmark/check.py --scorecard "$RUNNER_TEMP/intake-benchmark-v1/scorecard.json" --baseline kb/benchmark/baseline-v1.json

# Update baseline and dev-only adjudication samples from verified CI outputs
python3 kb/benchmark/check.py --write-baseline --scorecard <all-scorecard.json> --dev-scorecard <dev-scorecard.json>
python3 kb/benchmark/check.py --samples-dir <dev-samples-dir> --write-adjudication-dev kb/benchmark/adjudication
```

Each finished stage writes `stage-<n>.json` and updates `scorecard.json` and `scorecard.md` immediately, and each completed paper writes `papers/<source_id>.json` (and `stage5_kf/<source_id>_<hash12>.json` for Stage 5 known findings) so `--resume` skips completed stages and papers whose input hashes match. Both `scorecard.json` and `baseline.json` record `input_hashes` (`store_sha256` and `code_sha256`). If any stage raises, the harness records the error in `stage-<n>.json` and `scorecard.json`, continues the remaining stages, and exits non-zero at the end.

Run `python3 kb/benchmark/select_papers.py` to regenerate `kb/benchmark/papers.jsonl` deterministically from store metadata. It also prints the eligible pool, the per-stratum targets and the largest gold share per split (counts only for `test`).

## Fast Local Loop

When iterating locally on rules in `kb/promote.py`, `kb/ground.py`, or `scripts/omics/extract`, use `--fast` to score one paper or the 40 development papers with stages `1,2,3,7`, a single pass per paper, and persistent caches under `--cache-dir` (defaulting to `$INTAKE_BENCH_CACHE` or `~/.cache/rewire-intake-bench`):

```bash
# Re-score a single development paper quickly with warm caches
python3 kb/benchmark/run.py --fast --paper <source_id> --out <dir>

# Re-score all 40 development papers across 4 workers
python3 kb/benchmark/run.py --fast --workers 4 --out <dir>
```

Which papers `--fast` accepts: with `--fast`, `--set` defaults to `dev`, and `--paper` must name a development paper. `--fast --set test` and `--fast --set all` are refused unless `--include-held-back` is also given, so that rules are not tuned against the held-back half by accident. Without `--fast`, `--set` still defaults to `all`.

Prerequisites for `--fast`: `node_modules/.bin/tsx` installed via `npm ci`, `pdftotext` on `PATH`, `ARCHIVE_CACHE` unset, and archived objects for the selected papers present under `data/archive/cache/`. Unlike the full CI path, `--fast` aborts immediately instead of silently skipping papers if any dependency or cached object is missing.

Caches belong to `--fast` only. `--cache-dir` without `--fast` is an error, and `INTAKE_BENCH_CACHE` is read only with `--fast`. A run without `--fast` never reads or writes a cache, so its repeat run (Stage 6) and its timings (Stage 7) always execute the pipeline.

What `--fast` caches (`<checkout>` is a tag derived from the repository path, so several working copies can share one cache directory without removing each other's files):

- Stat-checked store hash (`store_hash_stat_<checkout>.json`), falling back to a full SHA-256 read if any store file size or timestamp changes.
- Persistent base SQLite database (`base/<checkout>/<key>.sqlite`), keyed on `store_sha256` and the Python import closure of `kb/migrate.py`. A miss removes older files of the same checkout only.
- Pickled base snapshot and parsed store index bundle (`base_cache/<checkout>/<key>.meta.pkl` and `.kb.pkl`), skipping `StoreSnapshot.load` and initial DB scans on warm runs.
- Manifest-verified per-paper ingest outputs (`ingest/<key>/`), keyed on source ID, target path, object metadata, raw bytes, `BENCHMARK_DATE`, tool versions, the TypeScript and JSON files under `scripts/`, `shared/` and `lib/`, the ontology and vocabulary trees, lockfiles, and `kb/ingest.py` / `kb/identity.py` imports (excluding `kb/extract.py` when `tsx` is active). An entry that fails verification is not served; the paper is ingested again and the entry replaced.
- Per-paper split batch audit memos (`audit/before_<key>.json` and `audit/full_<key>.json`) with after-first before-pass reduction. The reduction gives the same findings as the two full audit passes (before and after the insert) that `kb/promote.py` runs, with less work. A run without `--fast` runs the two full passes, so its Stage 7 timings and memory measure the same work as production.

Pruning: each `--fast` run first removes cache entries not used for 14 days, then the least recently used ones until the cache holds at most 5 GB. Using an entry marks it as used. A run records itself under `active/` while it runs; while that process is alive, pruning by another run keeps the base files of its checkout and every entry it has used since it started. Pruning and registration share a lock file (`.lock`) in the cache directory, and each entry's last use is read again just before it is removed. Pruning never follows a symlink and never removes anything outside the cache directory, so a cache subdirectory linked to another disk is left alone.

Timeouts: an ingest in which any step timed out (a refusal in `ingest.json` or a row in the run's `data/omics/layers/unsupported.jsonl` naming a timeout) is never saved to the cache. `--fast` runs such a paper once more and records `ingest_timeout_retried` in its cost row. A run without `--fast` does not retry: the first attempt is the one that is scored, repeated and timed.

Every `scorecard.json` carries `run_mode` (`fast`, `paper_filter`, `cache`), outside the hashed part, and `scorecard.md` names the mode when it is not a normal run. `kb/benchmark/check.py --write-baseline` refuses a scorecard produced with `--fast`, with `--paper`, or with caches.

What stays CI-only: Stage 4 (grounding benchmark), Stage 5 (known findings, TypeScript checks, and seeded faults), Stage 6 (repeat-run determinism verification), `tracemalloc` memory measurement, the held-back half (`--set test` and `--set all`, unless `--include-held-back` is given), the `kb/benchmark/check.py` regression gate, and the pull request `fast-loop-equality` job.

The `fast-loop-equality` job checks two things with `kb/benchmark/compare_runs.py`:

- Fast equals normal: the cold and warm `--fast` runs of the development papers give the same per-paper outputs, Stage 1 to 3 metrics and samples as a normal run of the development papers on the same commit. The two single-paper `--fast` runs are compared with `--subset`: their per-paper outputs must equal that paper's output in the normal run and their caches must have been warm; their metrics and samples cover one paper and are not compared. A comparison that compared no paper fails.
- Normal equals main (`kb/benchmark/normal_path_check.py`): each development paper's `tool_agnostic_sha256` from that normal run is compared with the base commit's `kb/benchmark/baseline.json` (never the pull request's copy). Equal hashes on the store the baseline was written from settle it. Otherwise the job checks out the base commit, gives it the pull request's store, runs its normal path over the development papers and compares with that run. It does so when the store has changed, when main changed its output and the baseline was not refreshed yet, and always when the pull request changes `baseline.json` or a pipeline input the store hash does not cover (`package.json`, `package-lock.json`, `tsconfig.json`, `data/ontology/`, `data/vocab/` outside the store, `prompts/`, `kb/benchmark/papers.jsonl`). The base commit runs with its own npm dependencies: this checkout's `node_modules` when the package files are unchanged, otherwise a fresh `npm ci` from the base's lock file. The comparison is skipped, with a warning, only when every changed path (a rename counts by its old and new path) is a store file or a path the benchmark never reads (`docs/`, `website/`, `tests/`, `inbox/`, `maintenance/`, agent folders, `.github/` other than this workflow, and the top-level read-me and licence files). The development papers of the run must be those in the base commit's baseline; a pull request that adds or removes development papers needs the label `intake-output-change`, and the job summary lists the added and removed papers. A pull request that is meant to change the output carries the same label, which turns the failure into a warning and lists the papers whose output changed in the job summary; the baseline is then refreshed after the merge. `pipeline_output_sha256` also covers tool versions, so a difference in it alone is reported and does not fail.

## Paper Set and Dev/Test Separation (`kb/benchmark/papers.jsonl`)

Each selected source has at least 10 results with status `source_checked` or `reproduced`, zero results written by `kb/promote.py`, a non-empty DOI, and at least one archived object. Duplicate DOIs and previously used reader-parity, fixture, or MassSpecGym design papers are excluded from sampling, except the two reader-development JATS XML papers (`2ome-lm-2025` and `clape-smb-2024`), which are pinned to `dev` and excluded from `test`.

All other eligible candidates are assigned to `dev` or `test` by a fixed parity check on the SHA-256 hash of their lowercase DOI (`int(sha256(doi)[:8], 16) % 2`) and ordered within a stratum by `sha256("bench-v1:" + stratum + ":" + subtype + ":" + source_id)`. Every row carries a `cohort` field.

### Cohort v1 (40 papers: 20 `dev`, 20 `test`)

The original set, filled by fixed stratum and subtype quotas. It is kept unchanged so earlier numbers stay comparable. `run.py --cohort v1` reruns only these papers, and `kb/benchmark/baseline-v1.json` is the baseline for that run, measured with the same code as `baseline.json` (`948b8056`). Under a cohort filter a development paper of the other cohort counts as external, but a held-back paper stays held back, so a cohort run never sends a held-back finding through the development set. The numbers as they stood before cohort v2 remain in git history and under Cohort v1 results below.

- `jats_xml` (12 papers: 7 `dev` including the 2 pinned papers, 5 `test`): mixes articles with `jats-table-grid@1` tables (8) and full-text XML articles without table grids (4).
- `html` (6 papers: 2 `dev`, 4 `test`): mixes HTML pages carrying `html-table-grid@1` tables (4) and full-text HTML without HTML tables (2). Repository landing pages such as Zenodo file listings are excluded so the stratum measures article HTML.
- `html_403` (3 papers: 1 `dev`, 2 `test`): all three interstitial or challenge HTML captures among eligible DOI-bearing sources (PubMed Central browser-verification pages).
- `spreadsheet_or_csv` (11 papers: 6 `dev`, 5 `test`): mixes `.xlsx` workbooks (`ooxml-sheet-tsv@1`, 8), plain delimited `.csv` supplements (`text-utf8@1`, 1), and `.zip` supplementary containers (2).
- `pdf_only` (8 papers: 4 `dev`, 4 `test`): papers where every archived object across all sources sharing the DOI is a PDF (`pdf-text-layer@1`).

### Cohort v2 (81 papers: 20 `dev`, 61 `test`)

Cohort v2 adds papers from the eligible pool left after cohort v1, under the same eligibility and split rules, until `dev` reaches 40 and `test` reaches 100 or the pool runs out.

- Each DOI is counted once. A DOI whose objects fall in several strata takes the first of `html_403`, `html`, `jats_xml`, `pdf_only`, `spreadsheet_or_csv` (the order cohort v1 filled its quotas in), and within that stratum the source with the lowest ordering key.
- Per-stratum targets are proportional to the eligible pool of the split (cohort v1 papers plus new candidates), by largest remainder, with a floor of 4 papers where the pool allows. A target never falls below the cohort v1 papers a stratum already holds.
- The eligible pool on the store at `65fef009` was 82 `dev` DOIs and 81 `test` DOIs. `test` therefore holds every eligible paper, 19 short of 100; eligibility was not loosened. Lowering the gold minimum from 10 to 5 would add at most 6 `test` sources, and the 71 sources with 10 or more gold results but no DOI cannot be placed by the DOI split rule.
- `dev` targets for 40 papers: `jats_xml` 21, `pdf_only` 10, `spreadsheet_or_csv` 6, `html` 2, `html_403` 1 (pool: 45, 23, 11, 2, 1). No new `dev` candidates exist in `html` or `html_403`, so both stay below the floor.
- `test` (all 81 eligible): `jats_xml` 36, `pdf_only` 25, `spreadsheet_or_csv` 11, `html` 7, `html_403` 2.

Gold results: `11,308` `dev` (`7,121` cohort v1, `4,187` cohort v2) and `12,213` `test`. No paper should hold more than 15% of its split's gold results. A paper over that share stays in the set and is reported, with headline figures given both with and without it: on `dev`, `somatic-neusomatic-20261010-source-sahraeian2022-additional-file-2` holds `2,464` (`21.8%`). The largest single `test` paper holds `9.7%` of `test` gold.

To keep held-out `test` details isolated:

- Pull-request CI runs `--set dev`. The held-back `test` set runs only on `main` pushes, the nightly schedule, and manual dispatch. Known findings that touch the held-out `test` split (`19` findings with `12` primary sources in `kb/benchmark/known_findings.jsonl`: `8` known-issue targets and `11` negative controls) run only in the `all` set. A finding is held back when its source, or any source in its `all_source_ids`, is a `test` paper or shares a DOI with one; `papers.jsonl` decides this even where a committed known-finding row says otherwise.
- Seen in development: `9` held-back papers share a DOI with a Stage 5 known finding that ran on pull requests before cohort v2 (or, for one cohort v1 paper, with a negative control that did), so their Stage 5 outcomes were visible during development. They keep their hash split and carry `seen_in_development: true` in `papers.jsonl`. They are left out of every committed and published held-back figure; a CI log may give their number only.
- Held-back results leave a run only as an allowlist of totals over the whole clean held-back set (`kb/benchmark/publish.py`): papers, gold results, found, headline recall, found and promoted, promoted total, the four field-agreement rates, the repeatability count, and one digest over the papers' Stage 6 hashes. No strata, categories, stages, reasons, costs, per-paper hashes or seen-paper figures. The committed `all` entry of `kb/benchmark/baseline.json` is exactly that block, and `kb/benchmark/baseline-v1.json` (cohort v1) holds the `dev` set only.
- The repository is public, so CI logs, summaries and artifacts are too. A run that includes held-back papers prints and uploads only the same allowlist (`check.py --publish-to`). Everything else about the held-back half stays in the run's own uncommitted scorecard, and on `main` in an encrypted reference (see CI Workflow).
- `check.py --audit-held-back` fails when a committed baseline carries any held-back key outside the allowlist or names a held-back paper, or when this document mentions a held-back paper by its source id or author and year. CI runs it on every event, and `--write-baseline` refuses a baseline that fails it.
- This document reports held-back results only as the allowlisted clean totals.
- Committed adjudication samples (`kb/benchmark/adjudication/*.jsonl`) contain only `dev` and external non-test rows.
- Every sample row checks `_is_open_access_source(obj_meta, source_rec)` (`visibility == "public"` and `archive_tier` in `{"t0-public", "t1-public-nc"}` without `"all rights reserved"`, `"no reuse"`, `"publisher copyright"`, or `"nd"` restrictions) and strips `table_text` on non-open-access sources (`t3-verbatim-nd-nc`, `t4-private`, or restricted licences).

## Stages and Gold Rules

1. **Coverage (Stage 1).** Share of papers yielding at least one table and at least one numeric candidate per stratum and overall. Zero-yield runs are classified into `no_machine_readable_layer`, `layer_present_but_no_grid`, `fetch_refused`, or `cache_missing`.

2. **Cells (Stage 2).** Non-circular recall against `source_checked` and `reproduced` store results (excluding `promoted_by`) using position-first 1-to-1 pairing:
   - **Position-matched recall (`position_matched`):** both the gold result and pipeline candidate have cell positions (sheet plus cell reference, or normalised row label plus column header / leaf suffix) and they agree. Cell references inside `mean`/`value`/`est` parentheses (for example `Sheet1!A38:E38 (mean D38, SD E38)`), standalone `fig2hi!K7`, prefix forms such as `S1 Table cell B5` and `SuppS2`, zip `container_path` resolved via `layer_sha256`, leading-decimal values such as `.615 (.294-1.28)` on both sides, and single-sheet `Sheet1` fallback are parsed.
   - **Unique-value recall (`unique_value_matched`):** position is absent on at least one side, and the normalised table plus numeric/printed value appears once on the gold side and once in compatible pipeline tables.
   - **Headline recall:** `position_matched + unique_value_matched` divided by `gold_results_total`. Remaining unmatched gold cells whose table and value match a pipeline candidate are classified outside recall into `ambiguous` (position collisions or unresolved ambiguity), `same_row_value_col_differs` ("same row and value, column label differs", for example gold `"column 2: UniProtSMB test split Recall"` against printed `"Rec"`), and `value_found_row_lost` ("value found in the table, row label lost").
   - Any gold locator still lacking a table or sheet token is reported in `unparsed_gold_locators` with counts by form and non-test examples. Development headline recall is also reported excluding the three largest development papers by match count, so large spreadsheets do not mask behaviour across the rest of the set. It is computed over development papers only, in every set, because the same figure over held-back papers would let single held-back papers be recovered by subtraction.
   - Promoted output cells without gold matches are sampled stratified round-robin by paper and table (`60` per split, kept in the run's own output; only `dev` samples are uploaded or committed), alongside unmatched raw candidates (`20` per split), with `table_text` included only when `_is_open_access_source` is true.

3. **Attachment and Promotion Drop Reasons (Stage 3).**
   - Stage 3 reports, overall, by cohort, by split, and per development paper (`stage3.per_paper`, with `test` per-paper rows redacted from committed `baseline.json` and `scorecard.md` while keeping `test` split totals): total promoted results (`promoted_results`), promoted results matched to a store result (`matched_and_promoted`), and promoted results with no store counterpart (`promoted_unmatched`).
   - Attachment is scored on grounded output (`linked_batch.jsonl` after `ground_promoted_batch`), not pre-grounding `batch_records`.
   - `split` and `dataset_or_subset` are reported as `"not measured: the pipeline does not produce this field"` and excluded from `baseline.json` comparisons, because `kb/promote.py` emits no structured split and always creates a new `dataset_subset` record named from the table caption. They are replaced in tracked metrics by `dataset_linked_to_existing` (`same_data_as` link in `linked_batch.jsonl` pointing to an existing store `dataset` or `dataset_subset` record).
   - Field agreement (`reported_name`, `metric`, `direction`, `unit`, plus `dataset_linked_to_existing`) is reported separately for the two reader-development papers (`2ome-lm-2025`, `clape-smb-2024`) and for all other papers. Both values are preserved on disagreements alongside open-access-gated `table_text`.
   - Promotion drop reasons for matched gold cells are read directly from `promote.json` (`excluded_cells` reasons, table `shape_reason`, and `already_in_store`) per paper and overall.

4. **Grounding (Stage 4).**
   - Gold configurations come from `e8832746^` carrying `configuration_of` or `variant_of`, traced to active canonical roots (`model`, `method`, `pipeline`, `service`) on `main` (`pre554_configurations`, `2921` evaluated).
   - `curation_grounding` (`kb/curation/grounding.jsonl`) is dropped rather than scored as a second gold dataset: all `120` unique configuration IDs in that file already appear in `pre554_configurations` (merely weighted by observation count to `465` rows), and its `system_key` encodes sub-entity checkpoint/variant slugs rather than canonical root IDs.
   - `gold_parent_links_provenance` (counted `2026-12-03` from `data/provenance/records`, and computed dynamically from `data/provenance/records` at benchmark run time with zero hard-coded counts in `kb/benchmark/stages.py`): inspection of the `2921` gold configurations at `e8832746^` shows their parent links were created primarily by paper-reading extraction batches (`2,626` `records:add`, `243` `addUseCaseCoverage`, `50` other extraction and review batches, and `2` `base:migrated`) plus targeted agent remediation batches (`amp-feng-parent-links`, `alphagenome-comparators`), not by a bulk name-matching script.
   - All non-matching `decide_configuration` predictions are classified into three buckets: `uses_model_target` (predicted ID equals the configuration's own `uses_model` target), `variant_or_family_related` (`variant_of` ancestor or descendant of the gold parent), and `wrong` (unrelated entity). Both raw `accuracy_among_decisions` (`correct / decisions`) and adjusted accuracy (`1 - wrong / decisions`, showing `uses_model_target` and `variant_or_family_related` separately) are reported.
   - `_reported_name_matches_parent` is scored in both default (`strict=False`) and strict (`strict=True`) modes. Default mode is labeled `tuned on this gold` because its normalization rules were tuned against these store configurations.

5. **Quality Checks (Stage 5).** Evaluates all checks derived from source code in `run_paper_qc`, `kb/discrepancies.py`, and TypeScript store validators `C14` to `C16` (when `node_modules/.bin/tsx` is present):
   - Known-issue targets and discrepancy negative controls are committed in `kb/benchmark/known_findings.jsonl`, backed by `kb/benchmark/evidence_concerns_classification.jsonl` which classifies all `64` store `evidence_concerns` entries into `numeric-pattern` (`15`), `prose-versus-table` (`14`), `methodology` (`32`), `licensing` (`1`), and `other` (`2`).
   - Targets are deduplicated to one entry per known issue (`17` targets in `all`, `9` in `dev`): `1` confirmed error found by the discrepancy finder, `1` known copy of another paper's table, and `15` reviewer concerns (`evidence_concerns` classified as `numeric-pattern`). At load time, `derive_implemented_check_keys` compares each target's `expected_checks` against the check keys derived from `kb/paper_pipeline.py`, `kb/discrepancies.py`, and `scripts/omics/checks/*.ts`; targets none of whose expected checks exist (those listing only `table-arithmetic-consistency`) are reported separately as `no_check_implemented`, outside the recall denominator. The rest (`11` in `all`, `7` in `dev`) form the implemented-check recall denominator. The `17` resolved discrepancy reviews (`13` `explained`, `4` `false-positive`) form a separate negative-control set where raised checks count as false alarms. MassSpecGym design papers remain reported on their own excluded row.
   - Because the `discrepancy_review` bucket was originally surfaced by `kb/discrepancies.py`, those cases verify that the isolated paper pipeline path reproduces the finder rather than serving as an independent test of finder validity.
   - Each finding runs in an isolated workspace stripping only the evaluated paper's own study (`{sid}` and its `companion_of` sources), preserving companion study results from other studies referenced on discrepancy claims.
   - Per-category known-finding results are committed for the `dev` set only. Two categories now hold held-back findings only; they, and every other held-back figure finer than the allowlist, are gated on `main` against the encrypted reference rather than a committed value. The development gate on the AlphaGenome off-by-one category was removed on purpose: its one finding's paper is held back under the DOI rule.
   - Each finding is tracked through a four-step funnel: `paper_readable`, `tables_extracted`, `cells_promoted`, and `expected_check_raised` (requiring an expected check rule to match the named target record IDs or target values rather than counting any unrelated flag on the paper).
   - Seeded single faults are a smoke test, not a general detection rate: fixed-seed faults are injected into unmodified promoted batches of clean eligible `dev` papers (`eligible_dev_papers`, `eligible_test_papers`), judged strictly on findings referencing the injected or mutated record IDs (never merely on rule name presence elsewhere in the batch), and reported as `"fault injectors detected: X of Y (smoke test on n development papers)"` alongside per-fault injection counts and check hits.

   - A resumed run reuses a Stage 5 checkpoint only if the papers' promoted batches it read are the same as now, so a Stage 5 result computed while some papers were missing or had failed is recomputed.

6. **Repeatability (Stage 6).** Runs every selected paper twice in isolated directories and reports both end-to-end repeatability and per-step repeatability (`extraction`, `promotion`, `grounding`). Steps with zero papers producing output report `not measured: 0 papers produced <step> output` rather than `0.0%`. In a normal run an ingest step that times out (for example `pdftotext` past its 30-second limit on a loaded machine) stops the run with an error instead of being scored, because the timed-out output differs from a normal one and would otherwise count as a repeatability failure.

7. **Cost (Stage 7).** Measures per-paper, per-substep, and per-stage wall-clock seconds, traced Python allocation peak MiB, and process RSS peak MiB outside the hashed scorecard payload.

## Regression Gate and Tolerances

`kb/benchmark/check.py` compares `scorecard.json` against the matching split entry (`dev` or `all`) in `kb/benchmark/baseline.json` and exits non-zero on any regression or structural failure:

- **Hard structural failures:** any baseline stage missing (`missing_stage`) or marked failed (`failed_stage`), any baseline metric omitted (`missing_metrics`), empty tracked baseline metrics (`empty_baseline_metrics`), any paper or Stage 5 item in `cache_missing` (including missing R2 archive credentials, refusing runs with smaller denominators or `--write-baseline`), any changed metric denominator (`denominator_mismatches`), or any previously `measured` metric becoming `not_measured`.
- **Held-back totals:** for a set that includes held-back papers, the committed gate covers the clean held-back block only: the paper count and gold results must match; headline recall and the four agreement rates allow `0.01`; found and promoted allows `-10`; every clean paper must repeat exactly. A change in the output digest or in the promoted total is noted, not failed.
- **Not-measured transitions:** metrics recorded as `not_measured` remain tracked as `not_measured`; transitioning from `not_measured` to `measured` is reported as a change without failing.
- **Gold movement detection:** `check.py` compares `input_hashes.store_sha256` and `input_hashes.code_sha256` against the baseline and notes when `store_sha256` changed so score or denominator shifts after store data merges are explained.
- **Tolerances:** Stage 1, Stage 2, Stage 3 (`agreement_all`, `agreement_populated`, `dataset_linked_to_existing`), Stage 4 rates, and Stage 5 recall / false-alarm / seeded smoke-test shares allow `0.01`; Stage 3 `matched_and_promoted` allows `-10` (`count_higher_promoted`); `promoted_results` and `promoted_unmatched` are reported and not gated, because a promoted result with no store counterpart is not known to be wrong; Stage 4 `wrong_parent_total` and `wrong_parent_genuinely_wrong` allow `+1`; Stage 5 unmodified clean-paper flags allow `+2`; Stage 6 repeatability tolerance is `0.0`.

## CI Workflow

The `.github/workflows/intake-benchmark.yml` workflow triggers on pull requests and `main` pushes touching `kb/**`, `inbox/**`, `docs/intake-benchmark.md`, `.github/workflows/intake-benchmark.yml`, or a pipeline input outside `kb/` (`shared/**`, `scripts/**`, `lib/**`, `prompts/**`, `data/ontology/**`, `data/vocab/**`, `package.json`, `package-lock.json`, `tsconfig.json`), plus nightly schedule and manual `workflow_dispatch`.

- Pull requests run `--set dev` and never the held-back set. `main` pushes and nightly runs execute `--set all`, with a 180-minute job limit for the 121 papers. A manual dispatch with `cohort: v1` runs the original 20 development papers only and checks them against `kb/benchmark/baseline-v1.json`.
- Every step passes inputs through `env:` and requires R2 archive credentials (`R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`) before running `run.py`. After the run it verifies a clean `git status --porcelain`, an absent `kb/build`, and an unchanged `data/archive/cache`.
- A `dev` run uploads its whole output directory as an artifact. A run that includes held-back papers uploads, prints and summarises only the allowlisted totals (`check.py --publish-to`).
- `check.py --audit-held-back` runs on every event.
- The scorecard is checked against `kb/benchmark/baseline.json` (`baseline-v1.json` for a `cohort: v1` dispatch). For `all`, that check covers the allowlisted clean held-back totals only. `check.py` refuses to compare or write a cohort scorecard against any baseline but its own (`baseline-<cohort>.json`).
- Full runs on `main` (all stages, all cohorts, not a pull request) are also checked on every tracked metric, held-back detail included, against a reference scorecard (`check.py --previous-scorecard`). The log prints counts only, so to see which metric failed, reproduce the run locally.
  - The reference holds held-back detail, so it is never committed or published. It is kept in the Actions cache, encrypted with the `INTAKE_BENCH_REFERENCE_KEY` repository secret (`openssl enc -aes-256-cbc -pbkdf2 -iter 600000`). Pull requests from forks can restore the ciphertext but do not receive the key, so the key must be random: create it with `openssl rand -base64 32`.
  - The reference is fixed: ordinary green runs do not replace it, so the gate cannot drift. Unlike `main`'s earlier committed baseline, a change to it leaves no reviewable diff; instead each reseed is logged in the job summary with who dispatched it and when.
  - A missing secret, a missing reference or one that cannot be decrypted fails the run.
  - To create or replace the reference (first run, a deliberate gold or known-finding change, or a key rotation), dispatch the workflow on `main` with `set: all` and `reseed_reference: true`. That run skips the reference gate, but must pass the structural checks, the committed clean held-back totals and the committed development baseline (rechecked from the same run's development papers) before it is stored.
- Held-back totals are published or compared only when the run covers exactly the committed clean set (same count and membership digest). Otherwise the run fails, saying only how many clean papers are missing, and prints no totals. `--write-baseline` refuses a run that misses a clean paper.
- `check.py --audit-held-back --base-ref origin/main` also requires the committed `held_back` membership digest to match the clean set in `papers.jsonl`, allows a `held_back` block in `kb/benchmark/baseline.json` only, and compares that block with the one on `main`.
- Changing the clean held-back set (a paper added, removed or flagged `seen_in_development`) by 3 or more papers needs only a normal baseline refresh. A change by 1 or 2 papers would let the old and new totals give those papers' own figures, so it is refused unless:
  - the same change moves gold results by more than the changed papers explain (for example a store update lands in the same pull request); or
  - the baseline is written with `check.py --write-baseline --accept-membership-change`. That write commits the new count and membership digest with the totals withheld.
- Totals stay withheld until the clean set differs by 3 or more papers from the last write that carried totals, however many withheld writes came between. `--write-baseline` and `--audit-held-back --base-ref` both find that last full write in the git history of `kb/benchmark/baseline.json`, with the `papers.jsonl` of the same commit.
- On a reseed, the job summary also gives how many tracked metrics fell against the reference being replaced, and how many fell beyond tolerance (counts, no values). A metric whose denominator changed is not counted as a fall. A reseed with any fall beyond tolerance is refused unless the dispatch also sets `accept_lower_reference: true`, which the job summary records with the dispatcher's name.

## Disclosures

Earlier commits of pull request 576, which stay readable through `refs/pull/576`, and the full-output artifacts uploaded by `main` runs before it carry held-back pipeline outputs: per-paper Stage 6 hashes for up to 81 held-back papers, exact Stage 3 drop reasons and cell values for held-back tables, small-group and single-paper Stage 1 to 3 and Stage 5 figures for about a dozen held-back papers, and per-paper results for the 20 cohort v1 held-back papers. They are pipeline outputs, not anything the pipeline was tuned on, so those papers stay held back.

## Scorecard Results

### Current baseline (121 papers: 40 `dev`, 81 `test`)

`kb/benchmark/baseline.json` holds local normal runs (zero `cache_missing`, no failed stages, no ingest timeouts) of the pipeline code on `main` at `948b8056` with this benchmark harness, before the first CI run of the enlarged set. The `dev` run used 4 workers; the `all` run used 2 workers, because on the local machine `pdftotext` hit its 30-second limit on a few PDFs with 4 workers. `main`'s first `--set all` run may differ by machine and need a baseline refresh.

| Measure | `dev` (40) |
| --- | ---: |
| Gold results | 11,308 |
| Papers with tables / numeric candidates | 24 / 24 |
| Found (position plus unique-value matches) | 2,728 (24.1%) |
| Found and promoted | 1,256 |
| Promoted total | 9,614 |
| Agreement: `reported_name` / `metric` / `direction` / `unit` | 92.4% / 99.5% / 100.0% / 81.5% |
| Repeatability | 40 / 40 |

Clean held-back totals (`72` papers; the `9` seen in development are left out):

| Measure | Clean held-back (72) |
| --- | ---: |
| Gold results | 8,897 |
| Found | 2,449 (27.5%) |
| Found and promoted | 429 |
| Promoted total | 4,115 |
| Agreement: `reported_name` / `metric` / `direction` / `unit` | 90.9% / 98.8% / 98.8% / 91.1% |
| Repeatability | 72 / 72 |

Without `sahraeian2022` (over the 15% cap, `0` found, `0` promoted), `dev` found is `2,728/8,844` (`30.8%`); found and promoted and promoted total are unchanged. No held-back paper is over the cap. Wall time: `504s` for `dev` (4 workers) and `1,618s` for `all` (2 workers). The 40-paper `dev` benchmark step took 17 min 24 s in CI.

Results for the original 40 papers before cohort v2, including their earlier per-paper `dev` tables, are in this document's git history. `kb/benchmark/baseline-v1.json` is the cohort v1 `dev` baseline measured with the current code.

## Adjudication Samples

The committed samples under `kb/benchmark/adjudication/` are exported strictly from `dev` (`47315217525`) with `table_text` stripped on all non-open-access sources (`0` test-split rows, `0` restricted-text leaks):

- `kb/benchmark/adjudication/precision_cells.jsonl` (`80` `dev` cells across `11` papers: `60` unmatched `promoted_output` rows stratified by paper and table across the `3` papers with unmatched promoted cells, plus `20` `unmatched_raw_candidate` rows; `66` open-access rows retain `table_text`, `14` restricted/ND rows strip it).
- `kb/benchmark/adjudication/attachment_disagreements.jsonl` (`28` disagreements across `dev` promoted matched cells: `22` `unit` mismatches in `clape-smb-2024` Tables 2 to 4 where Precision and Recall emit `fraction` against store `unitless`, and `6` `metric` mismatches in `dna-pathogen-20261012-metagenn-source` Table 1; `0` swaps in `2ome-lm-2025`).
- `kb/benchmark/adjudication/grounding_wrong_parents.jsonl` (`39` wrong-parent predictions from `decide_configuration` on `pre554_configurations`, broken down into `32` `uses_model_target`, `5` `variant_or_family_related`, and `2` `wrong`).
- `kb/benchmark/adjudication/qc_false_alarms.jsonl` (`7` info-level `use-case-pitfall-checklist` flags on unmodified clean `dev` papers; `0` high or medium flags).

## What Each Number Does Not Tell You

- **Stage 1 table and candidate share:** measures only whether `kb/ingest.py` emits at least one structured table and numeric token on the single primary archived artifact selected for each source. It says nothing about whether all tables in a paper or separate supplementary spreadsheets were captured, nor whether optical tables inside PDFs (`pdf_only`) or `<graphic>` images could be read.
- **Stage 2 cell recall and non-recall value buckets:** measures alignment against checked store results on the selected primary artifact. Results located in figures, prose, or separate supplementary files (`unparsed_gold_locators` and cross-file splits such as `somatic-20261009-source-guille2025`) remain in the recall denominator so completeness gaps are visible. Conversely, `position_matched + unique_value_matched` excludes `ambiguous`, `same_row_value_col_differs`, and `value_found_row_lost` value matches rather than guessing row or column assignments, and precision over unmatched promoted outputs and unmatched raw candidates is only bounded by manual adjudication of stratified samples (`60` unmatched promoted cells and `20` unmatched raw candidates per split).
- **Stage 3 attachment and promotion drop reasons:** attachment agreement outside `2ome-lm-2025` and `clape-smb-2024` reflects only the tiny fraction of matched cells that survive `kb/promote.py`, so low non-dev sample counts have wide uncertainty. Likewise, `dataset_linked_to_existing` tests automatic linking against store datasets/subsets while `split` and `dataset_or_subset` agreement stay `not measured` until `kb/promote.py` emits structured split extraction and stops always minting caption-named `dataset_subset` records.
- **Stage 4 grounding accuracy and verifier pass rates:** `decide_configuration` abstains on roughly two thirds of `pre554_configurations`, so high accuracy among non-abstained predictions leaves coverage unmeasured for most legacy names; `verify_name_rule` default mode is explicitly tuned on this gold, so its pass rate cannot be interpreted as held-out generalization.
- **Stage 5 known-issue targets and seeded faults:** discrepancy-review recall tests whether the isolated paper pipeline path reproduces `kb/discrepancies.py`, not whether `kb/discrepancies.py` itself avoids false assumptions or covers every error type; `17` resolved discrepancy reviews only bound false alarms on known past disputes. Seeded faults are only a smoke test verifying each injector triggers its expected rule on the injected record in clean `dev` papers, not a general detection rate; held-back seeded-fault results stay in the uncommitted reference.
- **Stage 6 per-step repeatability:** end-to-end equality can look near `100%` simply because papers fail early with empty promotion or grounding outputs; per-step `by_step` rates mark zero-output steps as `not measured` instead of conflating trivial empty runs with deterministic promotion or grounding.
