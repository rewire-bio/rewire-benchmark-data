# Paper Intake Benchmark

This document describes the reproducible benchmark harness for the paper intake pipeline (`kb/ingest.py`, `kb/promote.py`, `kb/paper_pipeline.py`, `kb/verify.py`, `kb/discrepancies.py`, and the TypeScript store validators `C14` to `C16`).

## Goal

Prior automated tests verified only synthetic fixtures and seven structured-text parity sources. This benchmark measures extraction, attachment, entity grounding, automated quality checks, repeatability, and cost across 40 held-out and stratified papers already checked into the store, plus store-wide grounding and known-finding gold sets.

All runs are deterministic and offline once archived source bytes are present in `data/archive/cache/`. No language model calls are made (`use_label_stage=False`).

## Command Line Interface

```bash
# List archive source IDs required for the full benchmark
python3 kb/benchmark/run.py --set all --list-sources /tmp/bench-sources.txt

# Run the benchmark over dev, test, or all (stages 1 to 7)
python3 kb/benchmark/run.py --set all --out /tmp/intake-benchmark-out

# Check a scorecard against the committed baseline
python3 kb/benchmark/check.py --scorecard /tmp/intake-benchmark-out/scorecard.json --baseline kb/benchmark/baseline.json
```

Run `python3 kb/benchmark/select_papers.py` to regenerate `kb/benchmark/papers.jsonl` deterministically from store metadata.

## Paper Set (`kb/benchmark/papers.jsonl`)

Each selected source has at least 10 results with status `source_checked` or `reproduced`, zero results written by `kb/promote.py`, a non-empty DOI, and at least one archived object. Duplicate DOIs and previously used reader-parity, fixture, or MassSpecGym design papers are excluded from sampling, except the two reader-development JATS XML papers (`2ome-lm-2025` and `clape-smb-2024`), which are pinned to `dev` and excluded from `test`.

All remaining eligible candidates are assigned to `dev` or `test` by a fixed parity check on the SHA-256 hash of their lowercase DOI (`int(sha256(doi)[:8], 16) % 2`), then ordered deterministically by `sha256("bench-v1:" + stratum + ":" + source_id)` within fixed stratum and subtype quotas totaling 40 unique DOIs (20 `dev`, 20 `test`):

- `jats_xml` (12 papers: 7 `dev` including the 2 pinned papers, 5 `test`): mixes articles with `jats-table-grid@1` tables (8) and full-text XML articles without table grids (4).
- `html` (6 papers: 2 `dev`, 4 `test`): mixes HTML pages carrying `html-table-grid@1` tables (4) and full-text HTML without HTML tables (2). Repository landing pages such as Zenodo file listings are excluded so the stratum measures article HTML.
- `html_403` (3 papers: 1 `dev`, 2 `test`): all three interstitial or challenge HTML captures among eligible DOI-bearing sources (`21 KB` PubMed Central browser-verification pages).
- `spreadsheet_or_csv` (11 papers: 6 `dev`, 5 `test`): mixes `.xlsx` workbooks (`ooxml-sheet-tsv@1`, 8), plain delimited `.csv` supplements (`text-utf8@1`, 1), and `.zip` supplementary containers (2).
- `pdf_only` (8 papers: 4 `dev`, 4 `test`): papers where every archived object across all sources sharing the DOI is a PDF (`pdf-text-layer@1`).

## Stages and Gold Rules

1. **Coverage (Stage 1).** Share of papers yielding at least one table and at least one numeric candidate per stratum and overall. Zero-yield runs are classified into `no_machine_readable_layer`, `layer_present_but_no_grid`, `fetch_refused`, or `cache_missing`.
2. **Cells (Stage 2).** Recall against non-promoted `source_checked` and `reproduced` store results for that source using 1-to-1 table-and-value alignment, reported both for exact printed strings and numeric equivalents. Unmatched pipeline cells are counted and sampled with a fixed seed (`20` `dev`, `40` `test`) to `samples/precision_cells.jsonl` alongside table context for independent adjudication.
3. **Attachment (Stage 3).** Field-level agreement across `reported_name`, `metric`, `direction`, `unit`, `split`, and `dataset_or_subset` on Stage 2 matched cells that survive promotion (`kept_cells`). Both values are kept on every disagreement and sampled (`60` items) to `samples/attachment_disagreements.jsonl`.
4. **Grounding (Stage 4).** Non-circular gold comes from two sources: configurations carrying `configuration_of` or `variant_of` at commit `e8832746^` (the last commit before parent-linking rules landed), traced to active canonical roots (`model`, `method`, `pipeline`, `service`) on `main`, and the manually curated rows in `kb/curation/grounding.jsonl`. All parent links and test configuration IDs are hidden from `KnowledgeBaseIndex` before running `ground_promoted_batch` (`kb/paper_pipeline.py`) and the verifier rule `_reported_name_matches_parent` (`kb/verify.py`). `kb/ground.py` does not exist on `main`. Every wrong-parent prediction is written to `samples/grounding_wrong_parents.jsonl`.
5. **Quality checks (Stage 5).** Evaluates all 10 checks in `run_paper_qc`, `kb/discrepancies.py`, and TypeScript validators `C14` to `C16` (when `node_modules/.bin/tsx` is present) on:
   - Known findings (`discrepancy_review` claims grouped by outcome, the AlphaGenome off-by-one paper and supplement, the Bergquist 2025 copy of Pejaver 2022, and sources with `evidence_concerns`), each run against an isolated `store_minus_paper` workspace. MassSpecGym design papers are reported on their own row and excluded from recall denominators.
   - Seeded single faults injected with fixed seed into clean `test` papers' unmodified promoted batches: point estimate outside CI, value outside metric bounds, inverted top-k curve, GRIM granularity impossibility, copied table from another store paper, copied row with disputed origin, system pair reordered against two other studies, and 30 percent value drift. Flags on unmodified `test` papers are sampled (up to `40`) to `samples/qc_false_alarms.jsonl`.
6. **Repeatability (Stage 6).** Runs every selected paper twice in isolated directories and verifies identical `ingest.json`, `candidates.jsonl`, `batch.jsonl`, `promote.json`, `grounding_changes.jsonl`, `linked_batch.jsonl`, and `pipeline.json` hashes, plus tool-agnostic content hashes across machines.
7. **Cost (Stage 7).** Measures per-paper and total wall-clock seconds, traced Python allocation peak MiB, and process RSS peak MiB outside the hashed scorecard payload.

## Regression Gate and Tolerances

`kb/benchmark/check.py` compares a run's `scorecard.json` against `kb/benchmark/baseline.json` and exits `1` if any tracked metric regresses beyond its stated tolerance:

- Stage 1 coverage rates, Stage 2 cell recall, Stage 3 agreement rates, Stage 4 accuracy and inverse abstention rate, and Stage 5 known-finding recall and seeded detection rates: `0.01` (1 percentage point).
- Stage 4 wrong-parent count: `+1`.
- Stage 5 unmodified clean-test flag count: `+2`.
- Stage 6 repeatability (`hashes_equal_rate`): `0.0` (must remain `1.0`).

## CI Workflow

The `.github/workflows/intake-benchmark.yml` workflow triggers `intake-benchmark` on pull requests and `main` pushes touching `kb/**`, `inbox/**`, `docs/intake-benchmark.md`, or `.github/workflows/intake-benchmark.yml`, as well as on a nightly schedule. It pulls public objects via GitHub Releases, pulls private objects from Cloudflare R2 when credentials are configured, runs unit tests and `kb/benchmark/run.py --set all`, uploads the scorecard and adjudication samples, and checks the run against `kb/benchmark/baseline.json`.

## Scorecard Results

Pending initial CI measurement against full release and R2 archive cache.

## Five Worst Numbers

Pending initial CI measurement.
