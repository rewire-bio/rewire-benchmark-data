# kb/format: the shape of the record store

Checks, one-off normalisation and a Parquet export for the canonical store (`data/entities/`,
`data/evidence/`). The TypeScript tools (`npm run records -- check`) remain the authority on the
schema, attribute registry, vocabularies, layout and provenance; this package covers the field
shapes that comparisons rely on, in Python, so the pipeline can run it on its record batches.
The review behind it: docs/reviews/2026-12-18-comparison-shape.md.

| Command | What it does |
| --- | --- |
| `python -m kb.format check` | Counts findings over the whole store and fails if any count rose above `kb/format/baseline.json` (a ratchet). `--write-baseline` records lower counts after a fix |
| `python -m kb.format batch <file>...` | Checks new records strictly: any finding fails. Takes JSONL or a pipeline envelope (`derived/records/<version>/<paper>.json`, `payload.records`) |
| `python -m kb.format normalise --out <changes.jsonl>` | Writes a changes file giving every evaluation `comparison` the contract's nine fields; apply with `npm run records -- change <review> <inputs> --changes <file>`. Pinned evaluations only with `--include-pinned`, then repin |
| `python -m kb.format evict plan\|stage\|apply\|restore` | Moves copies of source files (PDFs, gzip, spreadsheets) out of the `data/omics` batch folders into the R2 archive, recording each in `data/omics/archived-copies.jsonl` with its archive key and the digest its review receipt recorded; `restore` puts them back. The workflow `omics-evict.yml` uploads what the bucket lacks. Files a test reads or a source record names in `review_artifact` stay |
| `python -m kb.format parquet --out <dir>` | Writes `records`, `evaluations` and `results` Parquet tables (zstd). The release workflow publishes them as release assets |

## Rules

| Rule | Finding |
| --- | --- |
| `comparison.missing` | an evaluation's `comparison` lacks one of `protocol_id`, `dataset_version`, `split`, `population`, `inputs`, `adaptation`, `metric_implementation`, `aggregation`, `budget` (null when unknown) |
| `comparison.unknown` | `comparison` holds a key other than those nine and `subset` |
| `comparison.protocol` | `comparison.protocol_id` names no protocol, task or benchmark record |
| `evaluation.links` | not exactly one `system`, `assessment` and `data` link |
| `result.links` | not exactly one `evaluation` link |
| `result.core` | a result lacks `printed_value`, `numeric_value`, `metric`, `metric_direction`, `unit` or `source_locator` |
| `result.numeric` | `numeric_value` is neither a decimal string nor null |
| `missing.both` | a field has a value and a reason in `missing_metadata` |
| `metric.source_defined` | a result with metric `source-defined-measure` whose `metric_qualifier` does not start `metric as printed:` |
| `description.boilerplate` | new records only: a result description that is one of the stock sentences |

## Byte-exact digests

`store.serialise` writes a record as `JSON.stringify` does, including JavaScript's number format
(`0.00002`, not Python's `2e-05`), so `store.record_sha256` equals the provenance digest of every
record. A changes file built here is therefore accepted by `records -- change`, which refuses any
line whose digest differs from what it would write.

## Why Parquet is an export

The release id and the provenance lock hash the raw JSONL lines (ADR 0004), so the store stays JSONL
in git. Each Parquet row keeps its raw line in `line`; `numeric_value` stays the exact decimal string,
with `numeric_float` beside it for sorting and plotting.

Tests: `pip install -r kb/format/requirements-dev.txt && python -m pytest kb/format/tests --cov=kb/format --cov-branch`.
