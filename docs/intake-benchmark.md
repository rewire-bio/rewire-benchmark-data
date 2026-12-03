# Paper Intake Benchmark

This document describes the reproducible benchmark harness for the paper intake pipeline (`kb/ingest.py`, `kb/promote.py`, `kb/ground.py`, `kb/paper_pipeline.py`, `kb/verify.py`, `kb/discrepancies.py`, and the TypeScript store validators `C14` to `C16`).

## Goal

Prior automated tests verified only synthetic fixtures and seven structured-text parity sources. This benchmark measures extraction, attachment, entity grounding, automated quality checks, repeatability, and cost across 40 held-out and stratified papers already checked into the store, plus store-wide grounding and known-finding gold sets.

All runs are deterministic and offline once archived source bytes are present in `data/archive/cache/`. No language model calls are made (`use_label_stage=False`).

## Command Line Interface

```bash
# List archive source IDs required for the full benchmark
python3 kb/benchmark/run.py --set all --list-sources "$RUNNER_TEMP/bench-sources.txt"

# Run the benchmark over dev, test, or all (stages 1 to 7) with resume and 4 workers
python3 kb/benchmark/run.py --set all --workers 4 --resume --out "$RUNNER_TEMP/intake-benchmark-out"

# Check a scorecard against the committed baseline
python3 kb/benchmark/check.py --scorecard "$RUNNER_TEMP/intake-benchmark-out/scorecard.json" --baseline kb/benchmark/baseline.json
```

Each finished stage writes `stage-<n>.json` and updates `scorecard.json` and `scorecard.md` immediately, and each completed paper writes `papers/<source_id>.json` (and `stage5_kf/<source_id>_<hash12>.json` for Stage 5 known findings) so `--resume` skips completed stages and papers whose input hashes match. If any stage raises, the harness records the error in `stage-<n>.json` and `scorecard.json`, continues the remaining stages, and exits non-zero at the end.

Run `python3 kb/benchmark/select_papers.py` to regenerate `kb/benchmark/papers.jsonl` deterministically from store metadata.

## Paper Set (`kb/benchmark/papers.jsonl`)

Each selected source has at least 10 results with status `source_checked` or `reproduced`, zero results written by `kb/promote.py`, a non-empty DOI, and at least one archived object. Duplicate DOIs and previously used reader-parity, fixture, or MassSpecGym design papers are excluded from sampling, except the two reader-development JATS XML papers (`2ome-lm-2025` and `clape-smb-2024`), which are pinned to `dev` and excluded from `test`.

All remaining eligible candidates are assigned to `dev` or `test` by a fixed parity check on the SHA-256 hash of their lowercase DOI (`int(sha256(doi)[:8], 16) % 2`), then ordered deterministically by `sha256("bench-v1:" + stratum + ":" + source_id)` within fixed stratum and subtype quotas totaling 40 unique DOIs (20 `dev`, 20 `test`):

- `jats_xml` (12 papers: 7 `dev` including the 2 pinned papers, 5 `test`): mixes articles with `jats-table-grid@1` tables (8) and full-text XML articles without table grids (4).
- `html` (6 papers: 2 `dev`, 4 `test`): mixes HTML pages carrying `html-table-grid@1` tables (4) and full-text HTML without HTML tables (2). Repository landing pages such as Zenodo file listings are excluded so the stratum measures article HTML.
- `html_403` (3 papers: 1 `dev`, 2 `test`): all three interstitial or challenge HTML captures among eligible DOI-bearing sources (21 KB PubMed Central browser-verification pages).
- `spreadsheet_or_csv` (11 papers: 6 `dev`, 5 `test`): mixes `.xlsx` workbooks (`ooxml-sheet-tsv@1`, 8), plain delimited `.csv` supplements (`text-utf8@1`, 1), and `.zip` supplementary containers (2).
- `pdf_only` (8 papers: 4 `dev`, 4 `test`): papers where every archived object across all sources sharing the DOI is a PDF (`pdf-text-layer@1`).

## Stages and Gold Rules

1. **Coverage (Stage 1).** Share of papers yielding at least one table and at least one numeric candidate per stratum and overall. Zero-yield runs are classified into `no_machine_readable_layer`, `layer_present_but_no_grid`, `fetch_refused`, or `cache_missing`.
2. **Cells (Stage 2).** Recall against non-promoted `source_checked` and `reproduced` store results for that source using 1-to-1 table-and-value alignment, reported both for exact printed strings and numeric equivalents. Unmatched pipeline cells are counted and sampled with a fixed seed (`20` `dev`, `40` `test`) to `samples/precision_cells.jsonl` alongside table context for independent adjudication.
3. **Attachment (Stage 3).** Field-level agreement across `reported_name`, `metric`, `direction`, `unit`, `split`, and `dataset_or_subset` on Stage 2 matched cells that survive promotion (`kept_cells`). Both values are kept on every disagreement and sampled (`60` items) to `samples/attachment_disagreements.jsonl`.
4. **Grounding (Stage 4).** Non-circular gold comes from two sources: configurations carrying `configuration_of` or `variant_of` at commit `e8832746^` (the last commit before parent-linking rules landed), traced to active canonical roots (`model`, `method`, `pipeline`, `service`) on `main`, and the manually curated rows in `kb/curation/grounding.jsonl`. All parent links and test configuration IDs are hidden from `kb/ground.py` `build_store_index` before scoring `decide_configuration` (`kb/ground.py`) for correct parent, wrong parent, and abstained, and before scoring `_reported_name_matches_parent` (`kb/grounding_rules.py` called by `kb/verify.py`) in both default (`strict=False`) and strict (`strict=True`) modes as a yes or no check on each gold pair. Every wrong-parent prediction is written to `samples/grounding_wrong_parents.jsonl`.
5. **Quality checks (Stage 5).** Evaluates all 10 checks in `run_paper_qc`, `kb/discrepancies.py`, and TypeScript validators `C14` to `C16` (when `node_modules/.bin/tsx` is present) on:
   - Known findings (`discrepancy_review` claims grouped by outcome, the AlphaGenome off-by-one paper and supplement, the Bergquist 2025 copy of Pejaver 2022, and sources with `evidence_concerns`), each run against an isolated `store_minus_paper` view (except Bergquist strips only Bergquist so Pejaver remains in the store). MassSpecGym design papers are reported on their own row and excluded from recall denominators.
   - Seeded single faults injected with fixed seed into clean `test` papers' unmodified promoted batches (reusing ingest and promote outputs and re-running only grounding and checks): point estimate outside CI, value outside metric bounds, inverted top-k curve, GRIM granularity impossibility, copied table from another store paper, copied row with disputed origin, system pair reordered against two other studies, and 30 percent value drift. Flags on unmodified `test` papers are sampled (up to `40`) to `samples/qc_false_alarms.jsonl`.
6. **Repeatability (Stage 6).** Runs every selected paper twice in isolated directories and verifies identical `ingest.json`, `candidates.jsonl`, `batch.jsonl`, `promote.json`, `grounding_changes.jsonl`, `linked_batch.jsonl`, and `pipeline.json` hashes, plus tool-agnostic content hashes across runs.
7. **Cost (Stage 7).** Measures per-paper, per-substep, and per-stage wall-clock seconds, traced Python allocation peak MiB, and process RSS peak MiB outside the hashed scorecard payload.

## Regression Gate and Tolerances

`kb/benchmark/check.py` compares a run's `scorecard.json` against the matching split entry (`dev` or `all`) in `kb/benchmark/baseline.json` (comparing only stages present in the scorecard) and exits `1` if any tracked metric regresses beyond its stated tolerance:

- Stage 1 coverage rates, Stage 2 cell recall, Stage 3 agreement rates, Stage 4 accuracy and inverse abstention rate, and Stage 5 known-finding recall and seeded detection rates: `0.01` (1 percentage point).
- Stage 4 wrong-parent count: `+1`.
- Stage 5 unmodified clean-test flag count: `+2`.
- Stage 6 repeatability (`hashes_equal_rate`): `0.0` (must remain `1.0`).

## CI Workflow

The `.github/workflows/intake-benchmark.yml` workflow triggers `intake-benchmark` on pull requests and `main` pushes touching `kb/**`, `inbox/**`, `docs/intake-benchmark.md`, or `.github/workflows/intake-benchmark.yml`, as well as on a nightly schedule and manual `workflow_dispatch`. Pull requests run `--set dev`; `main` pushes and the nightly schedule run `--set all`. It pulls public objects via GitHub Releases, pulls private objects from Cloudflare R2 when credentials are configured, runs `kb/tests/test_benchmark.py` and `kb/benchmark/run.py`, always uploads the output directory as an artifact, fails if `git status --porcelain` is non-empty, and checks the scorecard against `kb/benchmark/baseline.json`.

## Scorecard Results

The committed baseline in `kb/benchmark/baseline.json` is populated from two GitHub Actions CI runs on commit `d3b616e`:

- Full set (`all`, 40 papers): CI run `47168498157` (manually dispatched `workflow_dispatch`, scorecard hash `6ff7b48f827528ac2d1f4fa77717cc0ef3888d285f36023c94fbf54c1e7baa36`, total benchmark wall time `899.33s` across `4` workers).
- Development set (`dev`, 20 papers): CI run `47168483107` (`pull_request` run, scorecard hash `e4dfeb3339e00cdb8659cf6db57200f793af4d3c727325dac3c4f6c93b625469`, total benchmark wall time `591.58s` across `4` workers).

### Stage 1: Coverage (`all`, 40 papers)

Evaluated: `40/40` (`cache_missing: 0`), `Tables >= 1`: `21/40` (`52.5%`), `Numeric candidates >= 1`: `20/40` (`50.0%`). Zero-yield reasons: `no_machine_readable_layer` (`9`), `layer_present_but_no_grid` (`8`), `fetch_refused` (`3`).

| Stratum | Papers | Evaluated | Tables>=1 | Candidates>=1 | Candidate share | Zero-yield reasons |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| html | 6 | 6 | 4 | 4 | 66.7% | `layer_present_but_no_grid: 2` |
| html_403 | 3 | 3 | 0 | 0 | 0.0% | `fetch_refused: 3` |
| jats_xml | 12 | 12 | 8 | 7 | 58.3% | `layer_present_but_no_grid: 5` |
| pdf_only | 8 | 8 | 0 | 0 | 0.0% | `no_machine_readable_layer: 8` |
| spreadsheet_or_csv | 11 | 11 | 9 | 9 | 81.8% | `layer_present_but_no_grid: 1, no_machine_readable_layer: 1` |

On `dev` alone (run `47168483107`): `12/20` (`60.0%`) yielded tables and numeric candidates (`html: 2/2`, `html_403: 0/1`, `jats_xml: 5/7`, `pdf_only: 0/4`, `spreadsheet_or_csv: 5/6`).

### Stage 2: Cells (`all`, 40 papers)

- Gold store results (non-circular, excluded `promoted_by`: `0`): `9101` (`7121` `dev`, `1980` `test`).
- Matched exact printed: `1663` (`18.3%`; `1514/7121 = 21.3%` on `dev`, `149/1980 = 7.5%` on `test`).
- Matched numeric equivalent (total): `1978` (`21.7%`; `1819/7121 = 25.5%` on `dev`, `159/1980 = 8.0%` on `test`).
- Unmatched pipeline cells: `102618` (`54340` `dev`, `48278` `test`; adjudication sample written: `60`).

### Stage 3: Attachment (`all`, 40 papers)

Matched cells: `1978`, matched and promoted: `132` (`6.7%`), dropped in `kb/promote.py`: `1846` (`93.3%`). All `132` promoted matched cells came from `dev` (`2ome-lm-2025`: `84`, `clape-smb-2024`: `42`, `dna-pathogen-20261012-metagenn-source`: `6`); all `159` matched cells on `test` were dropped in `kb/promote.py`.

| Field | Agree | Disagree | Both missing | Agreement (all) | Agreement (populated) |
| --- | ---: | ---: | ---: | ---: | ---: |
| reported_name | 127 | 5 | 0 | 96.2% | 96.2% |
| metric | 122 | 10 | 0 | 92.4% | 92.4% |
| direction | 132 | 0 | 0 | 100.0% | 100.0% |
| unit | 110 | 22 | 0 | 83.3% | 83.3% |
| split | 0 | 131 | 1 | 0.8% | 0.0% |
| dataset_or_subset | 0 | 132 | 0 | 0.0% | 0.0% |

### Stage 4: Grounding (`pre554_configurations` and `curation_grounding`)

Exclusions when building non-circular gold: `pre554_configurations` started from `5686` configs at `e8832746^` and excluded `2764` without a direct parent link and `1` with no active canonical root on `main` (`2921` evaluated); `curation_grounding` started from `472` rows and excluded `4` already-root systems and `3` without a parent link (`465` evaluated). Wrong-parent predictions written: `39`.

| Implementation | Gold dataset | Total | Correct | Wrong | Abstained | Accuracy (decisions) | Abstention rate |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| decide_configuration | pre554_configurations | 2921 | 989 | 39 | 1893 | 96.2% | 64.8% |
| decide_configuration | curation_grounding | 465 | 293 | 0 | 172 | 100.0% | 37.0% |
| verify_name_rule (default) | pre554_configurations | 2921 | 1785 | 1136 | 0 | 61.1% | 0.0% |
| verify_name_rule (default) | curation_grounding | 465 | 343 | 122 | 0 | 73.8% | 0.0% |
| verify_name_rule (strict=True) | pre554_configurations | 2921 | 1608 | 1313 | 0 | 55.0% | 0.0% |
| verify_name_rule (strict=True) | curation_grounding | 465 | 343 | 122 | 0 | 73.8% | 0.0% |

### Stage 5: Quality Checks (`all`)

TypeScript store checks (`C14` to `C16`) available: `True`. Discrepancy review claim counts across all claims by outcome: `explained: 14`, `investigating: 5`, `false-positive: 4`, `confirmed-error: 2`, `awaiting-correction: 1`.

- Known findings recall (excluding MassSpecGym design set): `0/68` (`0.0%`).

| Category | Total | Evaluated | Cache missing | Found | Missed | Recall |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| discrepancy_review | 20 | 20 | 0 | 0 | 20 | 0.0% |
| alphagenome_off_by_one | 3 | 3 | 0 | 0 | 3 | 0.0% |
| bergquist_copy_of_pejaver | 2 | 2 | 0 | 0 | 2 | 0.0% |
| evidence_concerns | 43 | 43 | 0 | 0 | 43 | 0.0% |
| massspecgym_design_set (excluded from recall) | 12 | 12 | 0 | 0 | 12 | 0.0% |

Miss reasons across the 68 non-MassSpecGym known-finding cases: `no_table_extracted: 33` (`4` `discrepancy_review`, `1` `alphagenome_off_by_one`, `28` `evidence_concerns`), `zero_promoted_results: 32` (`14` `discrepancy_review`, `2` `alphagenome_off_by_one`, `2` `bergquist_copy_of_pejaver`, `14` `evidence_concerns`), and `no_flag_raised: 3` (`2` `discrepancy_review`, `1` `evidence_concerns`).

- Seeded faults on clean `test` papers: `0` papers (`0/0 = 0.0%`) because `0/20` `test` papers retained any promoted cells (`kept_cells == 0` across all 20 `test` papers).
- Unmodified `test` paper flags: `0` across `0` papers.

### Stage 6: Repeatability

- `all` (run `47168498157`): `40/40` equal (`100.0%`), `mismatches: []`.
- `dev` (run `47168483107`): `20/20` equal (`100.0%`), `mismatches: []`.

### Stage 7: Cost and Before/After Performance

In round 1 (`b7e7049`, CI run `47133279662` on `all`), the job ran for 76m 24s before crashing in Stage 5 without saving stage scorecards. Adding stage timing in `011f389` (CI run `47153314818` on `dev`, `workers=1`) showed `dev` alone took `3199.30s` (53m 19s) because each paper and each Stage 5 item copied the ~550 MB SQLite file, rebuilt `KnowledgeBaseIndex` from SQLite queries, copied the DB again for batch audits and `kb/discrepancies.py`, and executed serially.

Replacing per-item DB copies with one in-memory SQLite clone per worker guarded by `SAVEPOINT` rollbacks, pre-parsed `KnowledgeBaseIndex` and discrepancy `Graph` caches, and 4-worker parallel execution (`d3b616e`) brought `dev` down from `53m 19s` to `9m 52s` (target under 12m) and `all` to `14m 59s` (target under 30m):

| Phase / Stage | Before `dev` (`011f389`, 1 worker, run `47153314818`) | After `dev` (`d3b616e`, 4 workers, run `47168483107`) | After `all` (`d3b616e`, 4 workers, run `47168498157`) |
| --- | ---: | ---: | ---: |
| base_db_build | 12.93s | 7.59s | 10.83s |
| papers_1_2_3_6_7 | 1825.90s | 339.52s | 597.56s |
| stage4 | 139.37s | 43.73s | 54.30s |
| stage5 | 1218.22s | 198.52s | 233.65s |
| **Total wall seconds** | **3199.30s (53m 19s)** | **591.58s (9m 52s)** | **899.33s (14m 59s)** |
| Max Python alloc / RSS | 1201.25 MiB / 3745.74 MiB | 840.27 MiB / 3273.73 MiB | 840.33 MiB / 3389.57 MiB |

In `all` (`47168498157`), the sum of single-pass `run1` paper wall seconds across 40 papers was `1207.17s` (mean `30.18s`, max `97.26s`), broken down into `promote: 498.10s`, `kb_index: 347.29s`, `ingest: 275.70s`, `ground: 78.42s`, `workspace_prep: 1.12s`, `qc: 0.14s`, plus `repeat_run2: 484.39s`.

## Five Worst Numbers

1. **Stage 5 Known-Findings Recall: `0/68` (`0.0%`)**
   - `rna-splicing-20261011-alavi2026-source-article` (all article tables): the archived source is a PDF (`pdf-text-layer@1`), so `kb/ingest.py` yielded 0 tables and 0 numeric candidates (`no_table_extracted`).
   - `rna-splicing-20261011-alavi2026-source-supplementary-tables` (3 supplementary workbook tables): `kb/ingest.py` extracted 3 tables and 13 candidates, yet `kb/promote.py` dropped all 13 (`zero_promoted_results`), leaving nothing for grounding or QC checks.
   - `expansion-p3-mrnabench-2025` (Table 2 and 9 other JATS tables, `discrepancy-14ca3a59b4201d63`): `kb/ingest.py` extracted 10 tables (927 candidates) and `kb/promote.py` kept 45 cells, yet `ground_promoted_batch` created unlinked `dataset_subset` and `protocol` records and neither `run_paper_qc` nor `kb/discrepancies.py` raised an actionable flag (`no_flag_raised`).

2. **Stage 3 Attachment `dataset_or_subset` Agreement: `0/132` (`0.0%`)**
   - `2ome-lm-2025`, `Table 2` (row `'H2Opred'`, column `'AUC'`, printed `0.882`): the store records `"Human RNA 2OMe sites, independent test set"`, whereas `kb/promote.py` emitted the table caption `"Performance comparison of 2OMe-LM with existing predictors on the independent test set.a"` as `dataset_subset.name`.
   - `clape-smb-2024`, `Table 4` (row `'DeepProSite'`, column `'Pre'`, printed `0.756 ± 0.005`): the store records `"UniProtSMB test split"`, whereas `kb/promote.py` emitted the caption `"Comparison of CLAPE-SMB with other models on the UniProtSMB"`.
   - `dna-pathogen-20261012-metagenn-source`, `Table 1` (row `'GeNet'`, column `'Memory (GB)'`, printed `0.758`): the store records `"ONT reads from 81 bacterial isolates (Peres da Silva et al. 2024)"`, whereas `kb/promote.py` emitted the caption `"Memory requirements for database storage and speed for each method on ONT data"`.

3. **Stage 3 Attachment `split` Agreement: `0/131` (`0.0%` populated; `1/132 = 0.8%` overall)**
   - `2ome-lm-2025`, `Table 2` (row `'Meta-2OM'`, column `'AUPR'`, printed `0.881`): the store records a held-out test split description (`"41-nt centred RNA windows... Held-out independent test set."`), whereas `kb/promote.py` emitted `None`.
   - `clape-smb-2024`, `Table 3` (row `'P2Rank'`, column `'Rec'`, printed `0.660`): the store records `"Residue-level small-molecule binding-site classification. 80/10/10 train/validation/test partition of nonredundant sequences."`, whereas `kb/promote.py` emitted `None`.
   - `dna-pathogen-20261012-metagenn-source`, `Table 1` (row `'MetaMaps'`, column `'Memory (GB)'`, printed `2.2`): the store records `"Not stated"` on the evaluation comparison split, whereas `kb/promote.py` emitted `None`.

4. **Stage 3 Promotion Retention of Matched Cells: `132/1978` (`6.7%`; `1846` dropped, and `0/20` `test` papers keeping any cells)**
   - `gfm-guides-20261014-kedzierska2025-source-additional-file-1` (`dev`, `TableS1` to `TableS4`): Stage 2 aligned `776/776` gold results (`1410` candidates), yet `kb/promote.py` kept `0` cells (`metric_decided` was `None` and `model_printed` was empty on spreadsheet cells).
   - `lit-interactions-20261011-ppiemb-source-bbag313` (`dev`, `Table 4` to `Table 6`): Stage 2 aligned `308/308` gold results (`318` candidates), yet `kb/promote.py` kept `0` cells.
   - `lit-rna-20261011-rna3d-source-ludaic2026` (`test`, `Table 2`, e.g. row `'DRfold'`, columns `'GDT-TS'`, `'INF'`, `'lDDT'`): Stage 2 aligned `115/190` gold results (`128` candidates), yet `kb/promote.py` kept `0` cells, leaving `0/20` `test` papers available for Stage 5 seeded faults.

5. **Stage 2 Cell Recall: `1978/9101` (`21.7%` numeric equivalent; `1663/9101 = 18.3%` exact printed)**
   - `somatic-neusomatic-20261010-source-sahraeian2022-additional-file-2` (`dev`, `pdf_only`, `Additional file 2 Table S3` and `Table S4`): `0/2464` recalled because the archived PDF (`pdf-text-layer@1`) has no machine-readable table grid, yielding 0 candidates.
   - `lit-cells-networks-20261011-perturbench-v4-source-wu2025` (`dev`, `html`, `Table 7` and `Table 8`): `0/340` recalled despite 421 extracted candidates because `html-table-grid@1` left table `label` and `caption` empty, so candidate locators lack `Table 7` and `Table 8` identifiers needed to align with store results.
   - `somatic-20261009-source-guille2025` (`dev`, `jats_xml`, `Supplementary Table S7` in `tables7_bbae697.xls`): `0/198` recalled because the benchmarked archive object is the article JATS XML (`Table 1` and `Table 2`, 30 candidates), while the 198 store results came from the supplementary Excel file.

## Where Non-Circular Gold Could Not Be Built

- **Stage 2 precision (unmatched pipeline cells):** Store records do not exhaustively label every non-result numeric cell or guarantee that every table in a source was curated, so precision cannot be computed automatically against the store. Instead, Stage 2 reports the unmatched cell count (`102618`) and writes a fixed-seed sample (`20` `dev`, `40` `test`) to `precision_cells.jsonl` for manual adjudication.
- **Stage 2 non-table store results:** Store records whose `source_locator` points to figures, prose, or supplementary files separate from the paper's benchmarked primary artifact remain in the gold recall denominator (`9101` results) even when table-grid ingestion cannot reach them; no synthetic locators or partial-denominator filtering was added.
- **Stage 3 attachment when cells are dropped:** Attachment field agreement is measurable only on matched cells that survive `kb/promote.py` (`132` of `1978` matched cells, all from 3 `dev` papers), and the store records split descriptions as free text on `evaluation.attributes.comparison.split` when structured `split` is absent. Disagreements are preserved verbatim and sampled (`60` items) in `attachment_disagreements.jsonl`.
- **Stage 4 grounding labels:** Current `main` already carries rule-assigned and reconciled parent links on configurations. Non-circular gold therefore comes from configurations at `e8832746^` (before parent-linking rules landed) plus `kb/curation/grounding.jsonl`, excluding `promoted_by` records and configs with no parent link (`2764`) or inactive roots (`1`), and masking all test configuration IDs and configuration parent links from `build_store_index` before scoring `decide_configuration`. For `verify_name_rule`, only root entity names and eligible `source_checked` `alias_of` entities (0 configurations carry `alias_of`) are exposed to `_collect_parent_aliases`.
- **Stage 5 known findings and clean negative controls:** The store has no exhaustive negative corpus declaring papers completely free of methodological flaws or unflagged errors. Known-finding recall (`68` non-MassSpecGym items, `12` excluded MassSpecGym items) therefore tests positive findings with `store_minus_paper` isolation, while negative controls and seeded faults are restricted to non-MassSpecGym `test` papers absent from all known-finding and concern sets. Because `kb/promote.py` keeps `0` cells across all 20 `test` papers (`use_label_stage=False`), seeded-fault injection on real `test` papers measures `0` papers in the live benchmark; the 8 fault injectors are also verified directly against synthetic fixtures in `kb/tests/test_benchmark.py`.

## Adjudication Samples

The four adjudication sample files from full CI run `47168498157` (`15759243072`) are uploaded with every workflow artifact and committed under `kb/benchmark/adjudication/` (`97.5 KB` total):

- `kb/benchmark/adjudication/precision_cells.jsonl` (`60` unmatched candidate cells: `20` `dev`, `40` `test`)
- `kb/benchmark/adjudication/attachment_disagreements.jsonl` (`60` sampled attachment field disagreements across `132` promoted matched cells)
- `kb/benchmark/adjudication/grounding_wrong_parents.jsonl` (`39` wrong-parent predictions from `decide_configuration` on `pre554_configurations`)
- `kb/benchmark/adjudication/qc_false_alarms.jsonl` (`0` rows; `0` clean `test` papers promoted any cells)
