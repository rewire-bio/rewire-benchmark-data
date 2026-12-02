# Paper ingestion

This document explains how a paper moves from a link, DOI, or local file into archived bytes, text layers, and candidate table rows, and which parts of the collection path are not automated yet.

## How a paper is ingested

One command runs the deterministic ingestion path for a single paper:

```sh
python3 kb/ingest.py <address-or-DOI-or-file> [--out <dir>]
```

The command runs with no language model and carries out five steps:

1. **Resolve the study key.** Using [kb/identity.py](../kb/identity.py), it computes the `study_key` for the DOI, PMCID, preprint URL, repository commit, or local file.
2. **Look for the best structured copy in fixed order.** It tries structured formats before unstructured ones:
   1. Europe PMC full-text JATS XML for the DOI or PMCID.
   2. The publisher or preprint server HTML page.
   3. Linked supplementary spreadsheets (`.xlsx`, `.xlsm`) and delimited files (`.csv`, `.tsv`).
   4. The PDF last.
   All network requests go through the archive CLI ([scripts/archive/fetch.ts](../scripts/archive/fetch.ts) via [scripts/archive/cli.ts](../scripts/archive/cli.ts)), using its user agent, per-host politeness, backoff, and licence classifier. It never spoofs a user agent and never bypasses a paywall, cookie wall, or robot check. When a host blocks programmatic access or serves an interstitial page, it stops for that copy and records `"not retrievable by program"` with the archive reason.
3. **Archive bytes and deduplicate source records.** Each retrieved file is stored in the content-addressed archive cache and recorded in `data/archive/objects/<0-f>.jsonl`. Source records are matched by `source_key` in `data/entities/sources.jsonl`:
   - If a source with the same `source_key` already exists, it is reused rather than duplicated.
   - If no source exists yet, a new `source` record is created with a content-derived ID from `kb/identity.py` (`source-<20 hex chars>`) and added through `scripts/omics/records.ts`.
   - If a re-downloaded file (such as a bioRxiv PDF whose embedded timestamp changes on each download) produces different bytes for an existing `source_key`, the first archived copy is kept and the second SHA-256 is recorded in `ingest.json`.
4. **Build text layers and extract candidate table cells.** It updates the layer registry ([scripts/omics/layers/cli.ts](../scripts/omics/layers/cli.ts)) and runs the deterministic table reader ([scripts/omics/extract/cli.ts](../scripts/omics/extract/cli.ts)), writing `candidates.jsonl`. JATS XML, HTML, and OOXML spreadsheets produce candidate numeric cells with spans and locators. A PDF yields zero candidates because `pdftotext -layout` has no column geometry, and `ingest.json` records `no_grid_for_normaliser`.
5. **Write the receipt.** `ingest.json` records the input, `study_key`, which copy kinds were tried, found, and used for tables, each source's `source_key`, SHA-256, origin, table and cell counts, every refusal and its reason, tool versions, `candidates_sha256`, and `output_sha256` over the whole output. No timestamps are included inside the hashed content, so running the command twice on the same input produces byte-identical `candidates.jsonl` and `output_sha256`, adds no second source record, and leaves `git status` unchanged on the second run.

## How to submit a paper

There are two ways to submit a paper to the automated inbox:

1. **Open an issue with the `paper` label.** Put a DOI, a PMCID, a URL, or an attached file (dragged into the issue body) in the issue description and apply the `paper` label. The [Paper ingestion workflow](../.github/workflows/ingest.yml) runs `kb/ingest.py`, comments on the issue with a plain-word summary of the receipt (copy used, tables and cells read, refusals and reasons), and commits any new source records and archive manifest rows on a branch. Running it again on the same issue changes nothing and comments to say so.
2. **Commit a file under `inbox/`.** Add a primary paper file (XML, HTML, spreadsheet, CSV, or PDF) under `inbox/` and push or open a pull request. The workflow ingests the file without opening a pull request or writing result records.

You can also run the workflow manually via `workflow_dispatch` on any branch by supplying an `input` (DOI, PMCID, URL, or file path) or an `issue` number. In `report-only` mode it runs the full fetch, layer build, and extraction and uploads `ingest.json` and `candidates.jsonl` as workflow artifacts without pushing store commits.

## What is automatic today and what is not yet

Automatic today:

- Resolving inputs to `study_key` and `source_key`, finding the highest-priority structured copy, and respecting paywalls and robot checks.
- Archiving exact bytes into the object cache and manifest, and creating or reusing deduplicated `source` records.
- Deriving text layers and table grids and extracting deterministic numeric cell candidates into `candidates.jsonl` with an `ingest.json` receipt.
- Promoting table candidates into `needs_review` `configuration`, `protocol`, `dataset_subset`, `evaluation`, and `result` records via `kb/promote.py` with resolved spans, vocabulary normalization, and audit receipts.

Not yet automatic in this stage:

- **Parent linking, shared-task merging, and checkpoint/split resolution.** Assigning `configuration_of` parents to `needs_parent` configurations, merging single-table protocols onto shared catalogue tasks, and resolving dataset splits or checkpoints beyond table headers.
- **Use-case linking and pages.** Creating `assessed_by` relevance judgements on `use_case` records, repinning evaluations, and building updated entity or use-case pages.
- **Automated review and release cutting.** Running the human review pass (`needs_review` to `reviewed`) against extracted records and cutting a catalogue release.

These downstream stages continue to follow [collection.md](collection.md) and [release.md](release.md).

## Promoting candidates into records

After `kb/ingest.py` writes `ingest.json` and `candidates.jsonl`, `kb/promote.py` turns structured table cells into review-pending store records (`batch.jsonl`) and a deterministic receipt (`promote.json`) while reading the catalogue through `kb/build/kb.sqlite`:

```bash
python3 kb/promote.py <ingest-dir> [--out <dir>]
```

For each table in `candidates.jsonl`, the promoter carries out five deterministic steps:

1. **Classify table shape and filter non-result cells.** Using the reader's `model` and `metric` lookups alongside metric vocabulary synonyms, it classifies each table as `systems_in_rows`, `systems_in_columns` (transposed), or `refused` with an explicit reason (for example, dataset composition summaries, hyperparameter tables, or metric cross-tabulations). Non-result columns and rows (`Params`, `Change`, split sizes, missing values, unresolved metrics, or cells without a resolved text span) are excluded with reasons recorded per table in `promote.json`.
2. **Resolve systems strictly without loose links.** Using [kb/duplicates.py](../kb/duplicates.py) and [kb/search.py](../kb/search.py), each system label is matched by exact or normalised name against systems already emitted in the same batch or recorded for the same paper/study first, then against canonical store `model` records. Ambiguous or unrecognised labels become new unparented `configuration` records carrying `reported_name` and listed under `needs_parent` so the `unparented-configurations` audit tracks them until reviewed.
3. **Reuse or create per-table protocols.** One `protocol` (plus a `dataset_subset` when creating a new protocol) is used per `(table, condition)`. High-confidence reader `assessment` lookups or an optional cached label stage (which sees only table captions, conditions, headers, and a shortlist frozen to `store_commit`, never numeric cell values, and is keyed independently of later records added for the paper) can reuse an existing store `protocol`. When no `ANTHROPIC_API_KEY` is present or no high-confidence match is found, the stage creates a single-table `protocol` tagged with `task_link_exemption` and `pipeline_table` (`created_from: "single_table"`, `matched_to_shared_task: false`).
4. **Emit bound `needs_review` records.** Each kept cell becomes an `evaluation` (`origin: "unreported"`, `comparison.protocol_id`) and a `result` (`status: "needs_review"`, `metric`, `printed_value`, `numeric_value`, `unit` and `metric_direction` from the vocabulary, `candidate_id`, and resolved `span`). No `result` is emitted without a resolved `span`. All IDs come from [kb/identity.py](../kb/identity.py).
5. **Validate, audit, and write the receipt.** The batch is checked in Python against the schema and controlled vocabularies, audited via [kb/audit.py](../kb/audit.py) on a temporary copy of `kb/build/kb.sqlite` (requiring zero new `placeholder-or-contradictory-value` or `setting-class-mismatch` findings), accepted by [scripts/agents/intake-check.ts](../scripts/agents/intake-check.ts), and written with a timestamp-free `promote.json` receipt containing `batch_sha256` and `output_sha256`. Promoting the same ingest directory twice yields byte-identical `batch.jsonl` and `promote.json`, and adding the batch twice is idempotent (verified offline by `kb/tools/ingest_twice.py`).
