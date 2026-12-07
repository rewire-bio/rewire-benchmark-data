# Paper Intake Benchmark

This document describes the reproducible benchmark harness for the paper intake pipeline (`kb/ingest.py`, `kb/promote.py`, `kb/ground.py`, `kb/paper_pipeline.py`, `kb/verify.py`, `kb/discrepancies.py`, and the TypeScript store validators `C14` to `C16`).

The full list of measures the pipeline should be held to, and which of them this benchmark covers so far, is in [intake-benchmark-measures.md](intake-benchmark-measures.md).

## Goal

Prior automated tests verified only synthetic fixtures and seven structured-text parity sources. This benchmark measures extraction, attachment, entity grounding, automated quality checks, repeatability, and cost across 121 stratified papers already checked into the store (40 `dev`, 81 held-back `test`), plus store-wide grounding and known-finding gold sets.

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
- Seen in development: `9` held-back papers share a DOI with a Stage 5 known finding that ran on pull requests before cohort v2 (or, for one cohort v1 paper, with a negative control that did), so their Stage 5 outcomes were visible during development. They keep their hash split, carry `seen_in_development: true` in `papers.jsonl`, and the scorecard reports held-back totals separately for the `72` clean papers and for these `9` (`metrics.held_back`). The clean headline is the held-back figure to quote, and `check.py` gates it. The split is reported for full runs only, and only when both groups hold at least 3 papers.
- No committed figure may let a held-back paper's own result be read or worked out. A figure about held-back papers must cover at least 3 of them, and two figures must not differ by 1 or 2 held-back papers, across every committed baseline. `check.py --audit-held-back` enforces this on `baseline*.json`, CI runs it, and `--write-baseline` refuses a baseline that fails it.
- To meet that rule, a committed set that includes held-back papers keeps:
  - one digest over the held-back papers' Stage 6 hashes (`stage6.held_back_hashes`) instead of per-paper hashes, since an empty-input hash shows that a paper produced nothing;
  - coarse Stage 3 drop-reason totals only, never the exact reason strings, which quote table headers and cell values;
  - Stage 1 stratum rows only for strata with 0 or at least 3 held-back papers;
  - Stage 5 seeded-fault and clean-paper flag counts only when at least 3 held-back papers are eligible;
  - Stage 5 category rows only when the category's held-back findings come from 0 or at least 3 papers.
- This document reports `test` totals in aggregate only and omits all per-paper `test` scores, failure examples, and drop breakdowns. The repository is public, so CI logs, summaries and artifacts are too: a run that includes held-back papers prints and uploads only the redacted scorecard (`check.py --redact-to`).
- Committed adjudication samples (`kb/benchmark/adjudication/*.jsonl`) contain only `dev` and external non-test rows.
- Every sample row checks `_is_open_access_source(obj_meta, source_rec)` (`visibility == "public"` and `archive_tier` in `{"t0-public", "t1-public-nc"}` without `"all rights reserved"`, `"no reuse"`, `"publisher copyright"`, or `"nd"` restrictions) and strips `table_text` on non-open-access sources (`t3-verbatim-nd-nc`, `t4-private`, or restricted licences).

## Stages and Gold Rules

1. **Coverage (Stage 1).** Share of papers yielding at least one table and at least one numeric candidate per stratum and overall. Zero-yield runs are classified into `no_machine_readable_layer`, `layer_present_but_no_grid`, `fetch_refused`, or `cache_missing`.

2. **Cells (Stage 2).** Non-circular recall against `source_checked` and `reproduced` store results (excluding `promoted_by`) using position-first 1-to-1 pairing:
   - **Position-matched recall (`position_matched`):** both the gold result and pipeline candidate have cell positions (sheet plus cell reference, or normalised row label plus column header / leaf suffix) and they agree. Cell references inside `mean`/`value`/`est` parentheses (for example `Sheet1!A38:E38 (mean D38, SD E38)`), standalone `fig2hi!K7`, prefix forms such as `S1 Table cell B5` and `SuppS2`, zip `container_path` resolved via `layer_sha256`, leading-decimal values such as `.615 (.294-1.28)` on both sides, and single-sheet `Sheet1` fallback are parsed.
   - **Unique-value recall (`unique_value_matched`):** position is absent on at least one side, and the normalised table plus numeric/printed value appears once on the gold side and once in compatible pipeline tables.
   - **Headline recall:** `position_matched + unique_value_matched` divided by `gold_results_total`. Remaining unmatched gold cells whose table and value match a pipeline candidate are classified outside recall into `ambiguous` (position collisions or unresolved ambiguity), `same_row_value_col_differs` ("same row and value, column label differs", for example gold `"column 2: UniProtSMB test split Recall"` against printed `"Rec"`), and `value_found_row_lost` ("value found in the table, row label lost").
   - Any gold locator still lacking a table or sheet token is reported in `unparsed_gold_locators` with counts by form and non-test examples. Development headline recall is also reported excluding the three largest development papers by match count, so large spreadsheets do not mask behaviour across the rest of the set. It is computed over development papers only, in every set, because the same figure over held-back papers would let single held-back papers be recovered by subtraction.
   - Promoted output cells without gold matches are sampled stratified round-robin by paper and table (`60` `dev`, `60` `test` in `all` CI artifacts), alongside unmatched raw candidates (`20` `dev`, `20` `test`), with `table_text` included only when `_is_open_access_source` is true.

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
   - Targets are deduplicated to one entry per known issue (`17` items across `11` unique papers in `all`, `15` items across `9` unique papers in `dev`): `1` is a confirmed error (`discrepancy-52a714eb6bb63442`, Alavi 2026 AlphaGenome, deduplicated with `alphagenome_off_by_one` and its `evidence_concerns` entry), `1` is a known copy (`bergquist_copy_of_pejaver`), and the remaining `15` are reviewer concerns (`evidence_concerns` classified as `numeric-pattern`). At load time, `derive_implemented_check_keys` compares each target's `expected_checks` against the check keys derived from `kb/paper_pipeline.py`, `kb/discrepancies.py`, and `scripts/omics/checks/*.ts`; targets none of whose expected checks exist (`6` targets listing only `table-arithmetic-consistency`) are reported separately as `no_check_implemented` with the missing check names, outside the recall denominator. The remaining `11` targets in `all` (`9` in `dev`) form the implemented-check recall denominator. The `17` resolved discrepancy reviews (`13` `explained`, `4` `false-positive`) form a separate negative-control set where raised checks count as false alarms. MassSpecGym design papers remain reported on their own excluded row.
   - Because the `discrepancy_review` bucket was originally surfaced by `kb/discrepancies.py`, those cases verify that the isolated paper pipeline path reproduces the finder rather than serving as an independent test of finder validity.
   - Each finding runs in an isolated workspace stripping only the evaluated paper's own study (`{sid}` and its `companion_of` sources), preserving companion study results from other studies referenced on discrepancy claims.
   - Per-category known-finding results (`known_findings_by_category`) are committed and printed for the `dev` set only. Several categories hold findings from one or two papers, so a held-back category row would be a per-paper score. Two categories are now held-back only: `alphagenome_off_by_one` (Alavi 2026, a cohort v2 `test` paper by the DOI rule) and `bergquist_copy_of_pejaver`. They are not committed per category. Full runs on `main` and nightly gate every category against the previous full run's scorecard, which is kept in the Actions cache encrypted with a secret that pull requests from forks do not receive (`check.py --previous-scorecard`). The overall known-finding recall stays in the committed baseline.
   - Each finding is tracked through a four-step funnel: `paper_readable`, `tables_extracted`, `cells_promoted`, and `expected_check_raised` (requiring an expected check rule to match the named target record IDs or target values rather than counting any unrelated flag on the paper).
   - Seeded single faults are a smoke test, not a general detection rate: fixed-seed faults are injected into unmodified promoted batches of clean eligible `dev` papers (`eligible_dev_papers`, `eligible_test_papers`), judged strictly on findings referencing the injected or mutated record IDs (never merely on rule name presence elsewhere in the batch), and reported as `"fault injectors detected: X of Y (smoke test on n development papers)"` alongside per-fault injection counts and check hits.

6. **Repeatability (Stage 6).** Runs every selected paper twice in isolated directories and reports both end-to-end repeatability and per-step repeatability (`extraction`, `promotion`, `grounding`). Steps with zero papers producing output report `not measured: 0 papers produced <step> output` rather than `0.0%`. In a normal run an ingest step that times out (for example `pdftotext` past its 30-second limit on a loaded machine) stops the run with an error instead of being scored, because the timed-out output differs from a normal one and would otherwise count as a repeatability failure.

7. **Cost (Stage 7).** Measures per-paper, per-substep, and per-stage wall-clock seconds, traced Python allocation peak MiB, and process RSS peak MiB outside the hashed scorecard payload.

## Regression Gate and Tolerances

`kb/benchmark/check.py` compares `scorecard.json` against the matching split entry (`dev` or `all`) in `kb/benchmark/baseline.json` and exits non-zero on any regression or structural failure:

- **Hard structural failures:** any baseline stage missing (`missing_stage`) or marked failed (`failed_stage`), any baseline metric omitted (`missing_metrics`), empty tracked baseline metrics (`empty_baseline_metrics`), any paper or Stage 5 item in `cache_missing` (including missing R2 archive credentials, refusing runs with smaller denominators or `--write-baseline`), any changed metric denominator (`denominator_mismatches`), or any previously `measured` metric becoming `not_measured`.
- **Not-measured transitions:** metrics recorded as `not_measured` remain tracked as `not_measured`; transitioning from `not_measured` to `measured` is reported as a change without failing.
- **Gold movement detection:** `check.py` compares `input_hashes.store_sha256` and `input_hashes.code_sha256` against the baseline and notes when `store_sha256` changed so score or denominator shifts after store data merges are explained.
- **Tolerances:** Stage 1, Stage 2, Stage 3 (`agreement_all`, `agreement_populated`, `dataset_linked_to_existing`), Stage 4 rates, and Stage 5 recall / false-alarm / seeded smoke-test shares allow `0.01`; Stage 3 `matched_and_promoted` allows `-10` (`count_higher_promoted`); `promoted_results` and `promoted_unmatched` are reported and not gated, because a promoted result with no store counterpart is not known to be wrong; Stage 4 `wrong_parent_total` and `wrong_parent_genuinely_wrong` allow `+1`; Stage 5 unmodified clean-paper flags allow `+2`; Stage 6 repeatability tolerance is `0.0`.

## CI Workflow

The `.github/workflows/intake-benchmark.yml` workflow triggers on pull requests and `main` pushes touching `kb/**`, `inbox/**`, `docs/intake-benchmark.md`, `.github/workflows/intake-benchmark.yml`, or a pipeline input outside `kb/` (`shared/**`, `scripts/**`, `lib/**`, `prompts/**`, `data/ontology/**`, `data/vocab/**`, `package.json`, `package-lock.json`, `tsconfig.json`), plus nightly schedule and manual `workflow_dispatch`. Pull requests run `--set dev` and never the held-back set; `main` pushes and nightly runs execute `--set all`, with a 180-minute job limit for the 121 papers. A manual dispatch with `cohort: v1` runs only the original 40 papers and checks them against `kb/benchmark/baseline-v1.json`. Every workflow step passes inputs through `env:`, requires R2 archive credentials (`R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`) before running `run.py`, verifies clean `git status --porcelain`, absent `kb/build`, and unchanged `data/archive/cache` after the benchmark, uploads the full output directory as an artifact, and checks the scorecard against `kb/benchmark/baseline.json` (`kb/benchmark/baseline-v1.json` for a `cohort: v1` dispatch). `check.py` refuses to compare or write a cohort scorecard against any baseline but its own (`baseline-<cohort>.json`), and a full scorecard against a cohort baseline.

## Scorecard Results

### Current baseline (121 papers: 40 `dev`, 81 `test`)

`kb/benchmark/baseline.json` holds local normal runs (zero `cache_missing`, no failed stages, no ingest timeouts) of the pipeline code on `main` at `948b8056`, before the first CI run of the enlarged set. The `dev` run used 4 workers; the `all` run used 2 workers and 1 worker to finish, because on the local machine `pdftotext` hit its 30-second limit on a few PDFs with 4 workers. `main`'s first `--set all` run may differ by machine and need a baseline refresh.

| Measure | `dev` (40) | `test` (81 including the 9 seen in development, aggregate) |
| --- | ---: | ---: |
| Gold results | 11,308 | 12,213 |
| Papers with tables / numeric candidates | 24 / 24 | 40 / 38 |
| Found (position plus unique-value matches) | 2,728 (24.1%) | 3,088 (25.3%) |
| Found and promoted | 1,256 | 755 |
| Promoted total | 9,614 | 4,461 |
| Agreement: `reported_name` / `metric` / `direction` / `unit` | 92.4% / 99.5% / 100.0% / 81.5% | 93.0% / 99.3% / 99.3% / 95.0% |

Held-back totals split by `seen_in_development`:

| Held-back group | Papers | With numeric candidates | Gold | Found | Found and promoted | Promoted total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Clean (the held-back headline) | 72 | 31 | 8,897 | 2,449 (27.5%) | 429 | 4,115 |
| Seen in development | 9 | 7 | 3,316 | 639 (19.3%) | 326 | 346 |

Without `sahraeian2022` (over the 15% cap, `0` found, `0` promoted), `dev` found is `2,728/8,844` (`30.8%`); found and promoted and promoted total are unchanged. No `test` paper is over the cap, so `test` figures are given once. Stage 6 end-to-end repeatability was `40/40` on the `dev` run and `121/121` on the `all` run; every per-step rate was `100%`. Wall time: `471s` for `dev` (4 workers). The 40-paper `dev` benchmark step took 17 min 24 s in CI.

The sections below are the cohort v1 results (40 papers) as they stood before cohort v2. `kb/benchmark/baseline-v1.json` is now the cohort v1 baseline measured with the current code, not that earlier state, which stays in git history.

### Cohort v1 results (40 papers)

The `all` split entry in the cohort v1 baseline (`40` papers) was populated from the Round 4 CI run on commit `367ee5a2` (`4` workers, zero `cache_missing`) :

- Full set (`all`, 40 papers, Round 4): CI run `47225481674` (`workflow_dispatch`, scorecard hash `81fe794d327e2c313ae58e2343c5bc74985acfd07e894727e0939cf857c3c045`, store hash `c7ceb4f01f377214fdae521d3503ff029b8e269597572e7f82cad9b0d4b8a838`, code hash `7ad0110f24dfc8f99962b47cf54021ad68e72343ba0cb888a7a18a177a4b4e58`, total wall time `819.36s`).
- Development set (`dev`, 20 papers, current): populated from `--set dev` CI run `47315217525` on commit `32b1ee6b` (`4` workers, zero `cache_missing`, scorecard hash `d9d2d4c1ed1422b5ae121daa6e09e677913270d5c5a0d34733c345ca041ff138`, store hash `bc3f0434dbf01d9aa60d1d1b51ed830021dd1d6e1eb91845dacbfd85a7142f93`, total wall time `1382.76s`). Earlier Round 4 `dev` baseline (`47225487915` on `367ee5a2`) is kept below where Round 4 `all` comparisons are shown.

#### Stage 1: Coverage (`all`, 40 papers)

Evaluated: `40/40` (`cache_missing: 0`), `Tables >= 1`: `21/40` (`52.5%`), `Numeric candidates >= 1`: `20/40` (`50.0%`). Zero-yield reasons: `no_machine_readable_layer` (`9`), `layer_present_but_no_grid` (`8`), `fetch_refused` (`3`).

| Stratum | Papers | Evaluated | Tables>=1 | Candidates>=1 | Candidate share | Zero-yield reasons |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| html | 6 | 6 | 4 | 4 | 66.7% | `layer_present_but_no_grid: 2` |
| html_403 | 3 | 3 | 0 | 0 | 0.0% | `fetch_refused: 3` |
| jats_xml | 12 | 12 | 8 | 7 | 58.3% | `layer_present_but_no_grid: 5` |
| pdf_only | 8 | 8 | 0 | 0 | 0.0% | `no_machine_readable_layer: 8` |
| spreadsheet_or_csv | 11 | 11 | 9 | 9 | 81.8% | `layer_present_but_no_grid: 1, no_machine_readable_layer: 1` |

On `dev` (`47225487915`): `12/20` (`60.0%`) yielded tables and numeric candidates (`html: 2/2`, `html_403: 0/1`, `jats_xml: 5/7`, `pdf_only: 0/4`, `spreadsheet_or_csv: 5/6`); `test` totals (`20` papers): `9/20` (`45.0%`) yielded tables and `8/20` (`40.0%`) yielded numeric candidates (`fetch_refused: 2`, `layer_present_but_no_grid: 6`, `no_machine_readable_layer: 4`).

#### Stage 2: Cells (`all`, 40 papers)

- Gold store results (non-circular, excluded `promoted_by`: `0`): `9101` (`7121` `dev`, `1980` `test`).
- Position-matched recall: `2128/9101` (`23.4%`; `1846/7121 = 25.9%` `dev`, `282/1980 = 14.2%` `test`).
- Unique-value recall: `246/9101` (`2.7%`; `246/7121 = 3.5%` `dev`, `0/1980 = 0.0%` `test`).
- Headline recall (`position_matched + unique_value_matched`): `2374/9101` (`26.1%`; `2092/7121 = 29.4%` `dev`, `282/1980 = 14.2%` `test`).
- Ambiguous (shared values in compatible tables without position resolution, excluded from recall): `0` (`0` `dev`, `0` `test`).
- Same row and value, column label differs (excluded from recall): `32` (`32` `dev`, `0` `test`).
- Value found in the table, row label lost (excluded from recall): `54` (`54` `dev`, `0` `test`).
- Exact printed value among paired cells: `2026/9101` (`22.3%`; `1764/7121 = 24.8%` `dev`, `262/1980 = 13.2%` `test`).
- Headline without three largest papers (`kedzierska2025`, `cubuk2021`, `devries2021`): `828/7553` (`11.0%`; `582` position-matched, `246` unique-value, `0` ambiguous, `32` same row and value / column differs, `54` value found / row label lost).
- Unparsed gold locators: `258` (`16` `dev`, `242` `test`; by form across `all`: `figure_csv_row_col: 144`, `section_or_prose: 97`, `figure_or_panel: 17`; on `dev`, examples include `'Results, validation data set, paragraph ending 46/135; Figure 4A'` and `"Results 'MetageNN is faster and requires less storage than alignment and k-mer-based tools, respectively' paragraph 3, sentence 5"`).
- Unmatched pipeline cells: `102222` (`54067` on `dev`); promoted output sample pool: `207` (`60` stratified sample in `all` artifact; `20` `dev` rows committed).

Per-paper Stage 2 outcomes on `dev` (`20` papers) plus aggregate `test` totals (`20` papers):

| Paper (`dev` rows + `test` totals) | Split | Stratum | Gold | Cands | Pos | Uniq | Headline | Ambig | ColDiff | RowLost | Unparsed |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `gfm-guides-20261014-kedzierska2025-source-additional-file-1` | dev | spreadsheet_or_csv | 776 | 1410 | 776 | 0 | 776 (100.0%) | 0 | 0 | 0 | 0 |
| `brca-20261009-source-cubuk2021-supplementary-tables` | dev | spreadsheet_or_csv | 473 | 18603 | 473 | 0 | 473 (100.0%) | 0 | 0 | 0 | 0 |
| `rna-pathogen-20261009-source-devries2021-supp` | dev | spreadsheet_or_csv | 299 | 914 | 297 | 0 | 297 (99.3%) | 0 | 0 | 0 | 0 |
| `lit-interactions-20261011-ppiemb-source-bbag313` | dev | jats_xml | 308 | 318 | 0 | 244 | 244 (79.2%) | 0 | 10 | 54 | 0 |
| `source-alphagenome-nature2026-tables` | dev | spreadsheet_or_csv | 130 | 31563 | 130 | 0 | 130 (100.0%) | 0 | 0 | 0 | 0 |
| `2ome-lm-2025` | dev | jats_xml | 84 | 126 | 83 | 1 | 84 (100.0%) | 0 | 0 | 0 | 0 |
| `model-coverage-rhofold-2024-fig2-source` | dev | spreadsheet_or_csv | 112 | 2643 | 56 | 0 | 56 (50.0%) | 0 | 0 | 0 | 0 |
| `clape-smb-2024` | dev | jats_xml | 45 | 87 | 19 | 1 | 20 (44.4%) | 0 | 22 | 0 | 0 |
| `dna-pathogen-20261012-metagenn-source` | dev | jats_xml | 24 | 12 | 12 | 0 | 12 (50.0%) | 0 | 0 | 0 | 12 |
| `ctdnalit-20261011-helzer2025-source-article` | dev | jats_xml | 790 | 0 | 0 | 0 | 0 (0.0%) | 0 | 0 | 0 | 0 |
| `gfm2-20261011-you2026-source` | dev | pdf_only | 154 | 0 | 0 | 0 | 0 (0.0%) | 0 | 0 | 0 | 0 |
| `lit-cells-networks-20261011-perturbench-v4-source-wu2025` | dev | html | 340 | 421 | 0 | 0 | 0 (0.0%) | 0 | 0 | 0 | 0 |
| `model-execution-20261009-source-franzoso2025` | dev | jats_xml | 38 | 0 | 0 | 0 | 0 (0.0%) | 0 | 0 | 0 | 0 |
| `model-execution-20261009-source-oconnell2023` | dev | pdf_only | 252 | 0 | 0 | 0 | 0 (0.0%) | 0 | 0 | 0 | 0 |
| `perturbation-response-20261009-source-csendes2025-supp` | dev | pdf_only | 352 | 0 | 0 | 0 | 0 (0.0%) | 0 | 0 | 0 | 0 |
| `somatic-20261009-source-guille2025` | dev | jats_xml | 198 | 30 | 0 | 0 | 0 (0.0%) | 0 | 0 | 0 | 0 |
| `somatic-hg008-20261011-source-hasan2026-zenodo` | dev | spreadsheet_or_csv | 144 | 0 | 0 | 0 | 0 (0.0%) | 0 | 0 | 0 | 0 |
| `somatic-neusomatic-20261010-source-sahraeian2022-additional-file-2` | dev | pdf_only | 2464 | 0 | 0 | 0 | 0 (0.0%) | 0 | 0 | 0 | 0 |
| `uc-clinical-20260930-source-oncovi` | dev | html | 27 | 32 | 0 | 0 | 0 (0.0%) | 0 | 0 | 0 | 4 |
| `ucc-docking-cluspro-bm5-2020-source` | dev | html_403 | 111 | 0 | 0 | 0 | 0 (0.0%) | 0 | 0 | 0 | 0 |
| `test (aggregate totals, 20 papers)` | test | all | 1980 | 48437 | 282 | 0 | 282 (14.2%) | 0 | 0 | 0 | 242 |

Audit of papers that previously had candidates and zero matches:
- `dev` (`5` papers): `rna-pathogen-20261009-source-devries2021-supp` was a harness alignment fault (fixed via `SuppS2`/`SuppS4` sheet matching, recovering `297/299`; the remaining `2` cells are non-numeric threshold strings); `model-coverage-rhofold-2024-fig2-source` was a partial harness fault (fixed via `fig2hi!CELL` sheet notation for `56/112` sheet cells, while the remaining `56` have Angstrom units refused by `value.ts` in the reader); `lit-cells-networks-20261011-perturbench-v4-source-wu2025` (the HTML reader emitted `421` candidates, including gold values, but `html-table-grid@1` left `<label>` and `<caption>` empty so tables lack numbers to align), `uc-clinical-20260930-source-oncovi` (the HTML reader left `<label>` and `<caption>` empty on `32` inline candidates, while gold results sit in Supplemental Table S6 and `4` figure/prose locators), and `somatic-20261009-source-guille2025` (benchmarked XML covers main Tables 1 and 2 while gold results sit in supplementary Excel) remain pipeline or source-scope gaps.
- `test` (`6` papers, reported in aggregate only): `2` papers had harness container or single-sheet alignment faults that are now fixed, while `4` remain pipeline or source-scope gaps (`2` HTML papers whose `html-table-grid@1` output emitted candidates with empty `<label>` and `<caption>`, a `<graphic>` image table in JATS XML, and an aggregated-means gold sheet versus raw per-seed spreadsheet rows).

#### Stage 3: Attachment and Promotion Drop Reasons (`all`, 40 papers)

Scored on `linked_batch.jsonl`: `2374` matched cells, `110` matched and promoted (all on `dev`: `84` from `2ome-lm-2025`, `20` from `clape-smb-2024`, `6` from `dna-pathogen-20261012-metagenn-source`), `2264` dropped in `kb/promote.py` (`1982` `dev`, `282` `test`). `dataset linked to an existing store dataset or subset record`: `1/110` (`0.9%`). `2ome-lm-2025` Table 1 swapped-cell disagreements dropped from `4` to `0`.

| Field | Agree | Disagree | Both missing | Agreement (all) | Agreement (populated) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `reported_name` | 109 | 1 | 0 | 99.1% | 99.1% |
| `metric` | 104 | 6 | 0 | 94.5% | 94.5% |
| `direction` | 110 | 0 | 0 | 100.0% | 100.0% |
| `unit` | 110 | 0 | 0 | 100.0% | 100.0% |
| `split` | - | - | - | not measured | not measured: the pipeline does not produce this field |
| `dataset_or_subset` | - | - | - | not measured | not measured: the pipeline does not produce this field |

Cohort split:
- Development papers (`2ome-lm-2025`, `clape-smb-2024`): `104` matched, `104` promoted, `0` dropped, `dataset_linked: 1/104` (`reported_name: 103/104 = 99.0%`, `metric: 104/104 = 100.0%`, `direction: 104/104 = 100.0%`, `unit: 104/104 = 100.0%`).
- Other papers: `2270` matched (`1988` `dev`, `282` `test`), `6` promoted (`metagenn`), `2264` dropped, `dataset_linked: 0/6` (`reported_name: 6/6 = 100.0%`, `metric: 0/6 = 0.0%` due to `'Speed (reads/sec)'` and `'Memory (GB)'`, `direction: 6/6 = 100.0%`, `unit: 6/6 = 100.0%`).

Promotion drop reasons read directly from `promote.json` (`tables`): across `all`, `no_metric_axis: 2143`, `row_axis_not_identified: 115` (all in held-out `test`), `unresolved_metric: 6`. On `dev` (`1982` dropped) and `test` aggregate (`282` dropped):

| Paper (`dev` rows + `test` totals) | Split | Matched | Promoted | Dropped | Promote reasons (`promote.json`) |
| --- | --- | ---: | ---: | ---: | --- |
| `gfm-guides-20261014-kedzierska2025-source-additional-file-1` | dev | 776 | 0 | 776 | `no_metric_axis: 776` |
| `brca-20261009-source-cubuk2021-supplementary-tables` | dev | 473 | 0 | 473 | `no_metric_axis: 473` |
| `rna-pathogen-20261009-source-devries2021-supp` | dev | 297 | 0 | 297 | `no_metric_axis: 297` |
| `lit-interactions-20261011-ppiemb-source-bbag313` | dev | 244 | 0 | 244 | `no_metric_axis: 244` |
| `source-alphagenome-nature2026-tables` | dev | 130 | 0 | 130 | `no_metric_axis: 130` |
| `model-coverage-rhofold-2024-fig2-source` | dev | 56 | 0 | 56 | `no_metric_axis: 56` |
| `dna-pathogen-20261012-metagenn-source` | dev | 12 | 6 | 6 | `unresolved_metric: 6` |
| `test (aggregate totals across 4 papers with drops)` | test | 282 | 0 | 282 | `no_metric_axis: 167, row_axis_not_identified: 115` |

#### Stage 4: Grounding (`pre554_configurations`)

Exclusions when building non-circular gold: `pre554_configurations` started from `5686` configs at `e8832746^` and excluded `2764` without a direct parent link and `1` with no active canonical root on `main` (`2921` evaluated). `curation_grounding` was dropped (all `120` unique configurations already appear in `pre554_configurations`, and `system_key` names sub-entity variant slugs). Wrong-parent breakdown across all `39` non-matching `decide_configuration` predictions: `uses_model_target: 32`, `variant_or_family_related: 5`, `wrong: 2`.

| Implementation | Gold dataset | Total | Correct | Wrong (`uses_model` / `family` / `wrong`) | Abstained | Raw accuracy | Adjusted accuracy | Abstention rate |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `decide_configuration` | `pre554_configurations` | 2921 | 989 | 39 (32 / 5 / 2) | 1893 | 96.2% | 99.8% (2/1028 wrong) | 64.8% |
| `verify_name_rule` (`default`, tuned on this gold) | `pre554_configurations` | 2921 | 1785 | 1136 | 0 | 61.1% | - | 0.0% |
| `verify_name_rule` (`strict=True`) | `pre554_configurations` | 2921 | 1608 | 1313 | 0 | 55.0% | - | 0.0% |

#### Stage 5: Quality Checks (`all` and `dev`)

TypeScript store checks (`C14` to `C16`) available: `True`. Discrepancy review claim outcomes across all `26` claims (`explained: 14`, `investigating: 5`, `false-positive: 4`, `confirmed-error: 2`, `awaiting-correction: 1`), collapsing across latest outcome per unique discrepancy (`20` unique) to `confirmed-error: 1`, `investigating: 2`, `explained: 13`, `false-positive: 4`. The three `confirmed-error` / `awaiting-correction` claims belong to one discrepancy (`discrepancy-52a714eb6bb63442`, Alavi 2026 AlphaGenome), deduplicated with `alphagenome_off_by_one` and its evidence concern. All `64` store `evidence_concerns` entries are classified in `kb/benchmark/evidence_concerns_classification.jsonl` (`numeric-pattern: 15`, `prose-versus-table: 14`, `methodology: 32`, `licensing: 1`, `other: 2`).

In `all` (`47225481674`), known-issue target recall over targets with an implemented check (`8` unique papers): `0/11` (`0.0%`; funnel: `11` total, `11` readable, `3` with extracted tables, `0` promoted, `0` expected check raised), with `6` targets reported outside recall as `no check implemented` (`table-arithmetic-consistency: 6` across `hyenadna`, `virobench#0`, and `afesmfold #0, #2, #3, #4`). On `dev` (`47225487915`), `3` findings whose sources belong to the `test` split (`bergquist`, `ahlmann ed-fig8#0`, and `1` negative control) were skipped, yielding `0/9` (`0.0%`; `6` unique papers; funnel: `9` total, `9` readable, `1` with extracted tables, `0` promoted, `0` expected check raised) plus `6` `no check implemented`.

| Category (`all`) | Eval | No check impl | Readable | Tables | Promoted | Expected raised | Recall |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `alphagenome_off_by_one` | 1 | 0 | 1 | 0 | 0 | 0 | 0.0% |
| `bergquist_copy_of_pejaver` | 1 | 0 | 1 | 1 | 0 | 0 | 0.0% |
| `evidence_concern_numeric` | 9 | 6 | 9 | 2 | 0 | 0 | 0.0% |
| `negative_controls` (`explained` + `false-positive`) | 17 | 0 | 17 | 14 | 2 | 0 (false alarms) | 0.0% |
| `massspecgym_design_set` (excluded from recall) | 12 | 0 | 12 | 10 | 0 | 0 | 0.0% |

Seeded faults smoke test (`4` clean `dev` papers eligible, `0` `test` papers eligible): `fault injectors detected: 8 of 8 (smoke test on 4 development papers)` (`32/32` injections triggered their expected check on the injected record IDs; `4/4` on each of the 8 injectors); `test_half_status`: `not measured: 0 test papers kept promoted cells`. Unmodified clean-paper non-error info flags: `4` across `4` eligible `dev` papers (`use-case-pitfall-checklist: 4`, `0` high or medium flags).

#### Stage 6: Repeatability

- `all` (`47225481674`): end-to-end `40/40` equal (`100.0%`); per step: `extraction: 20/20` (`100.0%`), `promotion: 4/4` (`100.0%`), `grounding: 4/4` (`100.0%`).
- `dev` (`47225487915`): end-to-end `20/20` equal (`100.0%`); per step: `extraction: 12/12` (`100.0%`), `promotion: 4/4` (`100.0%`), `grounding: 4/4` (`100.0%`).

#### Stage 7: Cost and Performance Comparison

| Phase / Stage | Round 1 `dev` (`011f389`, 1w, `47153314818`) | Round 2 `dev` (`d3b616e`, 4w, `47168483107`) | Round 4 `dev` (`367ee5a`, 4w, `47225487915`) | Round 4 `all` (`367ee5a`, 4w, `47225481674`) |
| --- | ---: | ---: | ---: | ---: |
| `base_db_build` | 12.93s | 7.59s | 10.92s | 11.15s |
| `papers_1_2_3_6_7` | 1825.90s | 339.52s | 320.50s | 496.18s |
| `stage4` | 139.37s | 43.73s | 55.30s | 55.74s |
| `stage5` | 1218.22s | 198.52s | 240.24s | 253.54s |
| Total wall seconds | 3199.30s | 591.58s | 629.65s | 819.36s |
| Max Python alloc / RSS | 1201.25 / 3745.74 MiB | 840.27 / 3273.73 MiB | 840.27 / 3293.19 MiB | 840.32 / 3439.13 MiB |

In `all` (`47225481674`), the sum of single-pass `run1` paper wall seconds across 40 papers was `1209.99s` (mean `30.25s`, max `97.92s`), split across `promote: 499.02s`, `kb_index: 348.39s`, `ingest: 276.39s`, `ground: 78.46s`, `workspace_prep: 1.09s`, `qc: 0.14s`, plus `repeat_run2: 497.30s`.

#### Development Stage 3 Promoted Counts (`dev`, 20 papers, CI run `47315217525`)

Overall `dev` Stage 3 totals: `promoted_results = 9,062`, `matched_and_promoted = 834` (of `2,114` matched cells; `1,280` dropped), `promoted_unmatched = 8,228`; `dataset_linked_to_existing = 0/834` (`0.0%`); field agreement `reported_name = 834/834` (`100.0%`), `metric = 828/834` (`99.3%`), `direction = 834/834` (`100.0%`), `unit = 812/834` (`97.4%`). By cohort: development papers (`2ome-lm-2025`, `clape-smb-2024`) `promoted_results = 158`, `matched = 126`, `matched_and_promoted = 125`, `promoted_unmatched = 33`, `dropped = 1`; other papers `promoted_results = 8,904`, `matched = 1,988`, `matched_and_promoted = 709`, `promoted_unmatched = 8,195`, `dropped = 1,279`.

| Paper (`dev`) | Split | Matched | Promoted | Promoted & matched | Promoted unmatched | Dropped |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `brca-20261009-source-cubuk2021-supplementary-tables` | dev | 473 | 8357 | 168 | 8189 | 305 |
| `gfm-guides-20261014-kedzierska2025-source-additional-file-1` | dev | 776 | 464 | 464 | 0 | 312 |
| `2ome-lm-2025` | dev | 84 | 117 | 84 | 33 | 0 |
| `rna-pathogen-20261009-source-devries2021-supp` | dev | 297 | 65 | 65 | 0 | 232 |
| `clape-smb-2024` | dev | 42 | 41 | 41 | 0 | 1 |
| `dna-pathogen-20261012-metagenn-source` | dev | 12 | 12 | 12 | 0 | 0 |
| `model-coverage-rhofold-2024-fig2-source` | dev | 56 | 6 | 0 | 6 | 56 |
| `lit-interactions-20261011-ppiemb-source-bbag313` | dev | 244 | 0 | 0 | 0 | 244 |
| `source-alphagenome-nature2026-tables` | dev | 130 | 0 | 0 | 0 | 130 |
| Remaining 11 `dev` papers with 0 matched and 0 promoted | dev | 0 | 0 | 0 | 0 | 0 |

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
- **Stage 5 known-issue targets and seeded faults:** discrepancy-review recall tests whether the isolated paper pipeline path reproduces `kb/discrepancies.py`, not whether `kb/discrepancies.py` itself avoids false assumptions or covers every error type; `17` resolved discrepancy reviews only bound false alarms on known past disputes. Seeded faults are only a smoke test verifying each injector triggers its expected rule on the injected record in clean `dev` papers, not a general detection rate or held-out `test` measurement while zero clean `test` papers keep promoted cells (`use_label_stage=False`).
- **Stage 6 per-step repeatability:** end-to-end equality can look near `100%` simply because papers fail early with empty promotion or grounding outputs; per-step `by_step` rates mark zero-output steps as `not measured` instead of conflating trivial empty runs with deterministic promotion or grounding.
