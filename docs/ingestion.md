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
- **Automated record promotion out of `needs_review` and release filtering.** Running automated source verification (`needs_review` to `source_checked` or `reproduced`) and excluding unreviewed promoted entities before cutting a release. Currently no automated tool clears `needs_review` on promoted records.

> [!IMPORTANT]
> Precondition enforced before adding promoted batches to the main store: `publicRecords` in `scripts/omics/schema.ts` and `public_ids` in `kb/queries.py` now gate promoted `needs_review` records across releases, the knowledge graph, the serving database, boards, and discrepancy checks. A `needs_review` `evaluation` is public only if at least one of its results is public, and a `needs_review` `configuration`, `protocol`, or `dataset_subset` is public only if at least one public evaluation links to it.
>
> Every record `kb/promote.py` writes carries `promoted_by`. `kb/tools/check_pr_public_records.py` fails a pull request in which such a record becomes public without a valid cleared verdict, loses `promoted_by`, is edited after its verdict, or in which a result with the promotion step's fields arrives without `promoted_by`.

## Verifying promoted tables

`kb/verify.py` verifies each table in an ingestion directory (`ingest.json` and `candidates.jsonl`) and promoted batch (`batch.jsonl` and optional `promote.json`), writing one per-table verdict (`cleared`, `rejected` or `unsure`, with a reason per rejected or unsure cell).

```sh
python3 kb/verify.py kb/build/ingest/paper kb/build/promote/paper --apply --json
```

How verification and clearing work:

- **Two independent readers**: `kb/verify.py` does not import `kb/extract.py` or `kb/promote.py`. Its deterministic reader parses the raw archived XML, HTML, OOXML or delimited source independently and checks spans against the source text, verifying row labels, column header paths, reported systems, metrics, directions, units and splits for every promoted result. Its model reader sends the parsed table text and claimed attachments (using `prompts/verify/table.v1.md`) via the Anthropic API or `--replies` and asks only to confirm or contradict each claim. A table is `cleared` only when both readers agree on every promoted cell.
- **Grounding gate**: Because `kb/board.py` includes unparented configurations when building boards (`kb/migrate.py` falls back to `root = system_id`), `kb/verify.py` refuses to clear any result whose configuration has no parent model link (`configuration_of`, `variant_of`, `family` or `alias_of`) and marks it `unsure` with reason `"configuration is not grounded"`.
- **Verdict storage and cache**: Verdicts live under `data/omics/reviews/table-verdicts/v1/<table_content_hash>.json`, matching how structured reviews are stored under `data/omics/reviews/`. Each verdict records `verifier_version`, both readers' identities (`deterministic` digest and `model` ID or recorded fixture mode), `table_content_hash`, date and per-cell outcomes. Running `kb/verify.py` again on the same input reuses the stored verdict for `(table_content_hash, verifier_version)` and makes no model call.
- **Applying verdicts**: Passing `--apply` updates cleared `result` records to status `source_checked` only through `npm run records -- change` with the verdict file as the review. Cleared promoted results keep `attributes.promoted_by` and carry `two-reader-table-verification` in `attributes.review.method`, `rewire-table-verifier` in `attributes.review.reviewer`, and the verdict file path in `attributes.review.receipt`, keeping them distinguishable from hand-written `source_checked` results.
- **Pull-request check and trust boundary**: `kb/tools/check_pr_public_records.py` reads `data/omics/reviews/table-verdicts/` via `cleared_by_verdict`, recomputes `table_content_hash` from the PR records (so post-verdict edits to values, rows, columns, metrics, units or grounding links fail), and recomputes the deterministic reader's check and digest from the archived source bytes when the object is cached locally. When running without live model calls in CI, the recorded `model` outcome in the stored verdict rests on trust; `kb/tools/measure_verify_catch_rate.py` measures live model catch rate across the six seeded error classes when `ANTHROPIC_API_KEY` is provided.

These downstream stages continue to follow [collection.md](collection.md) and [release.md](release.md).

## Promoting candidates into records

After `kb/ingest.py` writes `ingest.json` and `candidates.jsonl`, `kb/promote.py` turns structured table cells into `needs_review` store records (`batch.jsonl`) and a deterministic receipt (`promote.json`) while reading the catalogue read-only through `kb/build/kb.sqlite`:

```bash
python3 kb/promote.py <ingest-dir> [--out <dir>]
```

For each table in `candidates.jsonl`, the promoter carries out five deterministic steps:

1. **Classify table shape and filter non-result cells.** Using metric lookups alongside full table headers read from the archived grid, a table's system axis is accepted only when its stub or column-group header contains a word from the declared system-axis list (`model`, `method`, `tool`, `approach`, `predictor`, `algorithm`, `classifier`, `system`, and their plurals), or in a second pass when the caption names exactly one system from another system table of the same paper (turning the rows or columns into conditions of that system). That second pass is refused when any of those rows or columns is itself a system of the paper: such a table compares systems, and reading it as conditions would put each one's numbers on the system in the caption. Secondary stub columns (for example `Feature extractor` alongside `Dataset`) become part of the condition tuple so each distinct condition gets its own protocol and no evaluation receives two active results for the same metric and condition. Tables that fail axis identification (such as unmarked loss-function comparisons or runtime/dataset summaries) are refused with explicit reasons (`row_axis_not_identified`, `column_axis_not_identified`, `no_metric_axis`) and record `caption` and `stub_header` in `promote.json`. A later optional table-classifier stage may classify refused tables when enabled. Non-result rows (`Mean`, `Average`, `Test`, `Validation`, `Change`), parameter columns, missing spans, and unclassified intervals (such as bare `[a, b]` bounds without a stated interval type) are explicitly excluded in `promote.json` rather than truncated.
2. **Create study-scoped configurations and record unapplied suggestions.** Every system label becomes a study-scoped `configuration` (`kb/identity.py`) carrying `reported_name` and `links: []`, reused only within the same study when the printed label is identical. Cross-paper model linking by name is never applied automatically; exact or normalised matches via [kb/duplicates.py](../kb/duplicates.py) and [kb/search.py](../kb/search.py) are listed in `promote.json` under `system_suggestions` with `applied: false`, and every unlinked configuration is tracked in `needs_parent` and flagged by `unparented-configurations`.
3. **Reuse or create per-table protocols.** One `protocol` (plus a `dataset_subset` when creating a new protocol) is created per `(table, condition)`. High-confidence reader `assessment` lookups or an optional cached label stage (which sees only table captions, conditions, headers, and a shortlist frozen to `store_commit`, never numeric cell values, and whose cache key depends only on the frozen shortlist content rather than `store_commit`) can reuse an existing store `protocol`. When no `ANTHROPIC_API_KEY` is present or no high-confidence match is found, the stage creates a single-table `protocol` tagged with `task_link_exemption` and `pipeline_table` (`created_from: "single_table"`, `matched_to_shared_task: false`).
4. **Recognise existing store results and emit bound `needs_review` records.** Before emitting a new result (excluding exact re-promotion of an existing promoted result ID), the promoter checks whether the same study already holds a result with the same metric, numeric value, and label and skips emitting a duplicate, recording its `existing_id` under `already_in_store` in `promote.json`. Each kept cell emits an `evaluation` (`origin: "unreported"`, `comparison.protocol_id`) and a `result` (`status: "needs_review"`, `metric`, `printed_value`, `numeric_value`, `unit` and `metric_direction` from the vocabulary, `candidate_id`, and resolved `span`). No `result` is emitted without a resolved `span`. All IDs come from [kb/identity.py](../kb/identity.py).
5. **Validate, audit, and write receipts.** The batch is validated in Python against the schema, controlled vocabularies, and unique active `(evaluation, metric, condition)` constraint, and audited via [kb/audit.py](../kb/audit.py) on a temporary copy of `kb/build/kb.sqlite` (requiring zero new findings for `placeholder-or-contradictory-value`, `setting-class-mismatch`, and `duplicate-evaluation-metric`). Before adding via `npm run records -- add`, batches must pass `npx tsx scripts/agents/intake-check.ts --promoted --root <dir>`, which rejects promoted kinds in default mode and cryptographically verifies every result span against `data/omics/layers/registry.jsonl` and cached object bytes under `--promoted`. `promote.json` places `store_commit` and `python` version under an unhashed `environment` block outside `output_sha256`. Promoting the same ingest directory twice yields byte-identical `batch.jsonl` and `promote.json`, and re-promoting after adding the batch via `npm run records -- add` yields byte-identical `batch.jsonl` and adds zero records on a second add.
