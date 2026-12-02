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

Not yet automatic in this stage:

- **Promoting candidates into store records.** Turning `candidates.jsonl` into `model`, `method`, `configuration`, `protocol`, `evaluation`, `result`, and `claim` records, and matching checkpoints, datasets, and splits against existing entities.
- **Use-case linking and pages.** Creating `assessed_by` relevance judgements on `use_case` records, repinning evaluations, and building updated entity or use-case pages.
- **Automated review and release cutting.** Running the verification pass against extracted records and cutting a catalogue release.

These downstream stages continue to follow [collection.md](collection.md) and [release.md](release.md).
