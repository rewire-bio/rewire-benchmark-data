# Paper ingestion

This document explains what happens to a paper after the archival agent has put it in the bucket, how the older per-paper path turns a link, DOI, or local file into archived bytes, text layers, and candidate table rows, and which parts are not automated yet.

## The ingestion pipeline

Ingestion is a pipeline, not an agent. It starts after the [archival agent](agents.md#archival-agent) has put a paper's files in the bucket's `inbox/`, and it makes no choices a model would make: the only model calls are inside the pinned extractor, whose version is fixed by its fingerprint. It never fetches a paper; a paper that is not in the bucket is a request to the archival agent.

```
archival agent  ->  inbox/<date>/<upload>/upload.json
                    repository_dispatch archive-inbox
ingestion       ->  1. file: the upload becomes a new version of its work in archive/ (OCFL + RO-Crate), index/ rebuilt
                    2. extract: kb/extractor/run.py at the pinned version, results under derived/
                    3. records: extractions become needs_review records in the store
```

1. **File.** Each upload whose `upload.json` is complete is checked again with `kb/works/check_bytes.py` and added to its work's OCFL object in `archive/` (a new version; nothing earlier is rewritten), with the RO-Crate metadata of each file. `index/` is rebuilt. The upload is then removed from `inbox/`. An upload that fails the check stays in `inbox/` with a reason. The archive layout is in [kb/archive/README.md](../kb/archive/README.md).
2. **Extract.** `extract-bucket.yml` reads each work that has no extraction at the current extractor version, with a spend cap. A changed extractor version redoes every work, so all results come from one version.
3. **Records.** `kb/intake/run.py` takes each paper's extraction and writes a batch folder: `batch.jsonl` (`needs_review` configurations, protocols, evaluations and results, with systems linked by the `kb/linking` matcher), `entity-requests.json` (systems the matcher could not place, for the [intake agent](agents.md)) and `receipt.json` (counts, cost, extractor version). A value becomes a result only when it parses as one number and its labels or its table caption name exactly one metric in `data/vocab/metric.ttl`; printed metric names outside the vocabulary are counted in the receipt's requests, not written. The batch is added with `npm run records -- add` like any other.

A run is the same whether it starts from the archival agent, from a manual dispatch or on a schedule: it takes what is in `inbox/` and what lacks an extraction, so a missed event is picked up by the next run.

### What is built and what is not

| Step | Status (17 December 2026) |
| --- | --- |
| Archival agent writes `inbox/` and sends `archive-inbox` | Built (`archive-agent.yml`) |
| A workflow that listens for `archive-inbox` | Not built. Nothing starts on the event yet |
| File an inbox upload into `archive/` | Not built. `archive-build.yml` builds `archive/` from the old flat store and the repository index, not from `inbox/` |
| Extract with the pinned version | Built (`extract-bucket.yml`), started by hand or by `paper-added`. Paused: no extraction spend until Tim restarts it. Until then the pipeline must stop after filing, or run extraction with `cap_usd` 0 |
| Extractions to store records | Built as a command (`kb/intake/run.py`), not yet run by a workflow. On the dev papers (18 December) it writes 7,605 of 17,308 extracted values as results and links 84% of them to a system in the store (link accuracy not yet measured); those results cover half of the gold result cells, and most of the rest use metrics the vocabulary lacks. No benchmark links and almost no dataset links yet. Origin is written as `unreported` and the comparison fields (split, adaptation, aggregation) are not filled |

The per-paper path below (`kb/ingest.py`, `ingest.yml`) is the older one. It fetches a paper itself from a `paper` issue or a file committed under the repository's `inbox/`. Its fetching is the archival agent's job now, and its table reading is the extractor's; its record promotion and grounding are what step 3 will reuse.

## How a paper is ingested

One command runs the deterministic ingestion path for a single paper:

```sh
python3 kb/ingest.py <address-or-DOI-or-file> [--out <dir>]
```

To run ingestion, table promotion (`kb/promote.py`), non-overfitted store grounding (`grounding_changes.jsonl`, `linked_batch.jsonl`), and the 10-check automated literature QC report (`pipeline.json`, `qc_report.md`) together:

```sh
python3 kb/paper_pipeline.py <address-or-DOI-or-file> [--out <dir>]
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

1. **Open an issue; a maintainer applies the `paper` label.** The form does not apply the label itself: a labelled issue starts a live run that fetches what the issue names and holds the archive's write keys, so only someone with triage rights may start one. Use the [Submit a benchmark paper](../.github/ISSUE_TEMPLATE/submit-paper.yml) issue form (or put a DOI, PMCID, URL, or attached file in the issue description with the `paper` label). The [Paper ingestion workflow](../.github/workflows/ingest.yml) runs `kb/ingest.py` followed by `kb/paper_pipeline.py`, comments on the issue with a plain-word summary of the receipt (copy used, tables and cells read, auto-linked store entities, copied baseline detection, and automated literature QC flags), attaches the full receipts and draft `linked_batch.jsonl` / `grounding_changes.jsonl` as workflow artifacts, and commits any new source records and archive manifest rows on a branch. Running it again on the same issue changes nothing and comments to say so.
2. **Commit a file under `inbox/`.** Add a primary paper file (XML, HTML, spreadsheet, CSV, or PDF) under `inbox/` and push or open a pull request. The workflow ingests the file without opening a pull request or writing result records.

You can also run the workflow manually via `workflow_dispatch` on any branch by supplying an `input` (DOI, PMCID, URL, or file path) or an `issue` number. In `report-only` mode it runs the full fetch, layer build, and extraction and uploads `ingest.json` and `candidates.jsonl` as workflow artifacts without pushing store commits.

## What is automatic today and what is not yet

Automatic today:

- Resolving inputs to `study_key` and `source_key`, finding the highest-priority structured copy, and respecting paywalls and robot checks.
- Archiving exact bytes into the object cache and manifest, and creating or reusing deduplicated `source` records.
- Deriving text layers and table grids and extracting deterministic numeric cell candidates into `candidates.jsonl` with an `ingest.json` receipt.
- Promoting table candidates into `needs_review` `configuration`, `protocol`, `dataset_subset`, `evaluation`, and `result` records via `kb/promote.py` with resolved spans, vocabulary normalization, and audit receipts.
- Rule-decided configuration grounding via `kb/ground.py` (called directly and from `kb/paper_pipeline.py`), writing content-keyed decisions beside table verdicts under `data/omics/reviews/grounding-decisions/` and applying verified `configuration_of` links through `npm run records -- change`.
- Proposing unambiguous `same_data_as`, `evaluates_task`, `method_role`, and `paper_compilation` links plus running 10 automated mathematical, provenance, and cross-study QC checks via `kb/paper_pipeline.py` (surfaced on paper submission issues without bypassing `needs_review` gating).

Not yet automatic in this stage:

- **Shared-task merging, ambiguous linking, and new-model page creation.** Merging single-table protocols onto shared catalogue tasks, resolving composite or ambiguous configurations, separating distinct model checkpoints and typed metric parameters in `kb/discrepancies.py`, applying `assessed_by` judgements onto `use_case` pages, and turning `new_model` proposals from `kb/ground.py` into reviewed `model` records.
- **Live clearing in pull requests.** `kb/verify.py` verifies and clears promoted tables when a run supplies verified source bytes and `ANTHROPIC_API_KEY`; ungrounded, ambiguous, or unreviewed promoted entities remain excluded from releases and public exports.

> [!IMPORTANT]
> Precondition enforced before adding promoted batches to the main store: `publicRecords` in `scripts/omics/schema.ts` and `public_ids` in `kb/queries.py` now gate promoted `needs_review` records across releases, the knowledge graph, the serving database, boards, and discrepancy checks. A `needs_review` `evaluation` is public only if at least one of its results is public, and a `needs_review` `configuration`, `protocol`, or `dataset_subset` is public only if at least one public evaluation links to it.
>
> Every record `kb/promote.py` writes carries `promoted_by`. `kb/tools/check_pr_public_records.py` fails a pull request in which such a record becomes public without a valid cleared verdict, loses `promoted_by`, is edited after its verdict, or in which a result with the promotion step's fields arrives without `promoted_by`.

## Grounding promoted configurations

`kb/promote.py` creates every new configuration with no parent link (`links: []`). `kb/ground.py` takes an ingestion directory (`ingest.json` and `candidates.jsonl`) and its promoted batch (`batch.jsonl`), and records one content-keyed decision for each promoted configuration.

**Grounding is rule-decided.** Decisions are made strictly by deterministic rules in fixed order rather than guessed by an unconstrained model pass:

1. **Exact name or alias match.** The reported name equals the normalised name or recorded eligible alias of exactly one canonical public `model`, `method`, or `service` record (`status` in `discovered`, `source_checked`, or `reproduced`, never `needs_review`), using [kb/grounding_rules.py](../kb/grounding_rules.py) so `kb/ground.py`, `kb/paper_pipeline.py`, and `kb/verify.py` share one normalisation, alias collection, and version/variant token rule. Study-local `reported_name` values on `method`, `pipeline`, and `service` records apply only within the same study; public `pipeline` records and generic architecture names in [generic_architecture_names.txt](../kb/curation/generic_architecture_names.txt) (such as `LSTM`, `ResNet`, `CNN`, `GCN`, `GAT`, `MPNN`, `Graphormer`, `Transformer`, `MLP`, `UNet`) never ground across studies by name alone and require a parent from the same study or source evidence (Rule 3). Fused numerals (such as `AlphaFold3` for `AlphaFold 3`) match only when unique and collision-free (`GENIE3` against `Genie 3` stays separate), and a trailing `*` or footnote marker described in the configuration description or table footnote as re-implemented, reproduced, or retrained by other authors stays `undecided` rather than stripping the marker.
2. **Name plus recorded checkpoint or size match.** When no system matches Rule 1, the reported name extends a unique canonical public system's name or alias with size or checkpoint tokens matching an entry in `attributes.checkpoints` on that parent. If more than one canonical public system shares that base name, or if the reported name carries an unrecorded modifier tail (`+`, `fine-tuned`/`finetuned`, `probe`, `ensemble`, `with`, or underscore-joined checkpoints), Rule 2 refuses to guess.
3. **Source-layer citation or identifier match.** When Rules 1 and 2 leave zero matches or multiple candidates, `kb/ground.py` reads the archived source XML, HTML, or text layer for `<xref>` citations, table footnotes, DOIs, GitHub repositories, and Hugging Face model IDs tied directly to that row (never using the promoted configuration's own free-text fields as evidence). If an identifier matches a single canonical public system whose aliases pass the shared verifier name rule, that system is chosen; otherwise the decision stays `undecided`.
4. **Ambiguity or version/variant conflict (`undecided`).** Multiple matching candidate systems, generic architecture names without same-study or source evidence, re-implementation markers, or a name differing from a canonical public system by a version or variant tail token resolves to `undecided`, listing every candidate and reason. An optional candidate-only tiebreak pass (`--allow-model-tiebreak`) may consult a model reader only when Rules 1 to 3 leave two or more candidates; its answer records a `recommendation` while keeping the decision `undecided`.

Configurations that do not ground to a canonical public parent classify as:

- `baseline_or_method`: an ablation label (such as `-exclude-...`, `w/o`, or `Random-Init`), a classical baseline composition, or a reference/control line. Carries `method_role` (`null_control`, `oracle_control`, or `None`); tightened null rules exclude composites such as `SimCLR + random forest`, `Random-Init`, and `Random Forest` from `null_control`. Stays ungrounded.
- `new_model`: source text explicitly introduces a system (`we propose ...`, title, or availability statement) that has no public system record in the store. No `model` record is created; `kb/ground.py` writes a `proposal` (`name`, source `description`, `citation`, `identifiers`) into the decision file for model-page authoring, and the configuration remains ungrounded.
- `undecided`: the default for everything else (including generic architectures, re-implementation markers, external comparators with no store record, cross-study probe pipelines, and challenge submission labels).

Decisions are content-keyed by canonical JSON hash and stored beside table verdicts under `data/omics/reviews/grounding-decisions/v1/<decision_id>.json` (with a batch summary in `ground.json`). Running `kb/ground.py` again on the same inputs produces identical decision IDs and leaves existing files unchanged.

```sh
python3 kb/ground.py kb/build/ingest/paper kb/build/promote/paper --apply --json
```

Passing `--apply` updates each `grounded` configuration in the store strictly through `npm run records -- change` using the decision file path as the review (`attributes.parent_identity_review`, `attributes.review`, `configuration_of` link, and explicit `checkpoint` or `version`), and refreshes `batch.jsonl` in place so downstream `kb/verify.py` sees the grounded parent. Every grounded configuration satisfies both `kb/verify.py`'s grounding check and `kb/tools/check_pr_public_records.py` (provided the parent model was already public at the base commit). Running `--store-unparented` evaluates decisions read-only across the store's active unparented configurations (`docs/reviews/2026-12-03-grounding-measurement-and-sample-check.md`).

## Verifying promoted tables

`kb/verify.py` verifies each table in an ingestion directory (`ingest.json` and `candidates.jsonl`) and promoted batch (`batch.jsonl` and optional `promote.json`), writing one per-table verdict (`cleared`, `rejected` or `unsure`, with a reason per rejected or unsure cell).

```sh
python3 kb/verify.py kb/build/ingest/paper kb/build/promote/paper --apply --json
```

How verification and clearing work:

- **Trusted archive source bytes and two-step ingest-then-promotion order**: Ingest and archiving come first, and promotion and clearing come in a later pull request. Archived bytes are what the source URL served when the source was archived. A `source` record with status `source_checked` and its `exact-bytes` row in `data/archive/objects/<0-f>.jsonl` (with an `origin` host on the allowlist in `kb/curation/trusted_source_hosts.txt`, and the object bytes uploaded to Cloudflare R2 or published to `archive/objects-<0-f>` GitHub release assets) must land on `main` through the ingest workflow or an earlier pull request before any pull request promotes or clears results citing that source. Outside an explicit test-only parameter (`allow_local_url_for_test=True`) that no workflow or CLI flag can set, `kb/verify.py` never falls back to `https://inbox.rewire.it/local/` paths; it reads only SHA-256-verified object bytes from the archive cache, and git must never track any file under `data/archive/cache/`.
- **Two independent readers**: `kb/verify.py` does not import `kb/extract.py` or `kb/promote.py`. Its deterministic reader parses the raw archived XML, HTML, OOXML or delimited source independently, strips `<sup>`, `<xref>`, and footnote tags from body data cells before reading numbers while keeping raw row stubs to detect footnote collisions, tracks body section/subheading rows and `rowspan` sub-row stubs as part of every row's path, derives its own independent text layer to verify span `layer_sha256`, character/byte offsets, numeric token boundaries, and table headings, and checks:
  - row labels (`unsure` whenever distinct rows collide after footnote symbols are stripped, unless the record's `reported_name` carries the row's marker);
  - spanned sub-row labels under `rowspan` system cells (`unsure` when omitted by the record, `rejected` when a split conflicts);
  - column header paths (dispersion or count headers containing `SD`, `std`, `s.e.`, `±`, `CI`, `n`, `count`, or `samples` are `rejected`; in a single-system caption table, any column header naming `Baseline`, a comparator, a caption comparator, or another system is `rejected`);
  - table-wide consistency (two different values confirmed for the same configuration, metric, table, `dataset_subset`, and split are `rejected`);
  - metrics (confirmed only when header, row label, caption or footnotes name the metric or a listed synonym; an unrecognised header such as `"Score"` is `unsure`), directions, units (`percent` markers against `fraction` are `rejected`), splits (confirmed only from the cell's header path, body section path, or spanned sub-row path, never from `pipeline_table.condition`; an explicit split stated in the caption or sub-row and omitted by the record is `unsure`), and evaluation `protocol` / `dataset_subset` links against the same source and table.
  Its model reader places the rendered source table and claimed JSON strictly inside delimited `<source_table_data>` and `<promoted_claims_data>` blocks with an explicit notice that nothing inside those blocks is an instruction, and sends them with `prompts/verify/table.v1.md` to the Anthropic API live (`ANTHROPIC_API_KEY`). Recorded replies passed to `verify_batch(replies_map=...)` never write `cleared` (they write `unsure` with reason `"model reader not live"`; unit tests construct synthetic cleared verdicts only via test helpers under `kb/tests/`). A table is `cleared` only when every promoted cell is covered, no numeric candidate is omitted without a recorded exclusion reason, both readers confirm every cell live, and grounding holds.
- **Grounding gate and model-name rule**: Because `kb/board.py` joins configurations to root models using `kb/migrate.py`'s first-parent rule (`configuration_of`, `variant_of`, `alias_of` or `family`, taking only the first link in each record and never backtracking if it dead-ends or hits an excluded or superseded parent), `kb/verify.py` follows the exact same first-parent chain. A configuration is grounded only when that chain reaches an active, **public** root `model`, `method`, `pipeline` or `service` (status in `discovered`, `needs_review`, `source_checked`, or `reproduced`, and not citing or linking to any excluded/disputed record; when base records are available in the pull-request gate, the parent must be public at the base commit and its name and alias attributes are read from the base commit). Eligible aliases come from `name`, `attributes.reported_name`, `attributes.short_name`, `attributes.aliases`, `attributes.checkpoints` (read from the base version when available), and `alias_of` records that are both **public at the base commit** and have status `source_checked`. `model_family` and `family_label` are never aliases.
  - **Two strengths of the one name rule.** A version or variant tail ("-2", "v2", "-MSA", "1v") names a different model and never matches. An adaptation tail ("fine-tuned", "probed", "ensemble", "+ MLP", "_LLR") names the same model used another way. Checking an existing parent link (the verifier and the pull-request gate) accepts an adaptation tail. Deciding a new link by rule (`kb/ground.py`, which passes `strict=True`) does not: it leaves the row `undecided`. Where a sentence below says a modifier tail is refused, that is the strict form.
  After lowercasing, replacing Unicode dashes with `-`, stripping role modifiers (`(ours)`, `(our model)`, `(proposed)`, `(baseline)`, `(reference)`), and stripping trailing footnote symbols (`*`, `†`, `‡`, `§`, `¶`, `‖`, `#`, superscript characters), splitting on non-alphanumeric punctuation (preserving dots only inside decimals/versions), the reported name matches an eligible parent name or alias only when:
  1. Their normalised token sequences (or case-consistent punctuation-collapsed alphanumeric strings, refusing all-caps acronyms such as `GENIE3` against spaced names such as `Genie 3`) are equal, or
  2. For aliases of at least three alphanumeric characters, the reported name extends the alias token sequence (or collapsed multi-token alias such as `ESM-2` written as `ESM2`) strictly with tokens that are **not** version, variant, or modifier identifiers and contain no `+` composition separator or underscore-joined checkpoint tail unless that checkpoint string is itself recorded on the parent. Trailing tokens rejected when absent from the parent alias are: bare numbers/decimals (`1`, `2`, `3`, `4.1`, `2.0`), version-prefixed tokens (`v1`, `v2`, `v3`, `v2.1`, `ver2`, `rev2`), numbers with non-parameter variant suffixes (`1b`, `1v`, `1a`, `1e`, `2a`; parameter sizes such as `650M`, `100K`, `500bp`, `1kb`, `3B`, `1.2B` are allowed), modifier tokens (`fine`, `tuned`, `finetuned`, `finetune`, `probe`, `probed`, `probing`, `ensemble`, `ensembles`, `with`, `without`, `forest`, `init`), and lineage/architecture variant tokens (`msa`, `st`, `rnn`, `cnn`, `gpt`, `bert`, `promoter`, `star`, `spatial`, `evotuned`, `turbo`, `mini`, `nano`, `preview`, `pro`, `ultra`, `plus`, `max`, `lite`, `flash`, `instruct`, `chat`, `s`, `x`, `c`, `r`).

  | Reported name | Parent name | Match | Reason |
  | --- | --- | --- | --- |
  | `DNABERT-2` | `DNABERT` | No | Trailing version token `2` absent on parent |
  | `Evo 2` | `Evo` | No | Trailing version token `2` absent on parent |
  | `GPN-MSA` | `GPN` | No | Trailing variant token `MSA` absent on parent |
  | `ESM-2 650M` | `ESM-2` | Yes | Trailing token `650M` is a parameter count, not a version or variant |
  | `ESM-1v` | `ESM-1b` | No | Variant token `1v` disagrees with `1b` |

  Unparented or non-public-parent configurations stay `unsure` (`"configuration is not grounded"`); configurations linked to a mismatched parent model are `rejected`.
- **Verdict storage, live provenance and cache key**: Verdicts live under `data/omics/reviews/table-verdicts/v1/<table_content_hash>.json` as caches, never as unverified authority. Each verdict records `verifier_version`, the deterministic digest, the model reader's `mode`, `id`, `prompt_path`, `prompt_sha256`, `cache_key`, `request_id` and `raw_response`, plus `result_ids` covering the whole table and `unpromoted_candidates` listing excluded cells with reasons. Only live model calls are cached, keyed on `(table_content_hash, verifier_version, model_id, prompt_sha256)`; deterministic checks and grounding always re-run from the source even on a model cache hit, and a recorded or older model answer never shadows a live run.
- **Applying verdicts**: Production CLI runs have no `--replies` flag, `verify_batch(replies_map=...)` writes `unsure` (`"model reader not live"`), and `--apply` refuses any verdict whose overall `verdict` is not `"cleared"` or whose model reader `mode` is not `"live"` with a matching `prompt_sha256`, `request_id` and `raw_response`. Applying cleared verdicts updates `result` records to `source_checked` only through `npm run records -- change` with `reviewed_at`, keeping `attributes.promoted_by` and setting `two-reader-table-verification` in `attributes.review.method`, `rewire-table-verifier` in `attributes.review.reviewer`, and the verdict path in `attributes.review.receipt`.
- **Pull-request gate and trust boundary**: `kb/tools/check_pr_public_records.py` treats verdict files as caches only and fails closed. Both `checks (store)` and `verify-promoted` reject any file tracked under `data/archive/cache/`. For every promoted record that enters the public set or is modified (or whose evaluation, configuration, parent chain, protocol, subset or source changes), CI runs `detect-promoted` and `verify-promoted`, wipes any pre-existing local cache, pulls the archived source bytes strictly from release assets or R2 (`scripts/archive/cli.ts pull`), fails if bytes or `ANTHROPIC_API_KEY` are missing, verifies that every cited `source` record has status `source_checked` at the base commit and its archive object key already existed in the base commit (`data/archive/objects/<0-f>.jsonl`, not `t5-no-store`) with an `origin` host on the allowlist in `kb/curation/trusted_source_hosts.txt`, fails if the pull request modifies `kb/curation/trusted_source_hosts.txt` while publishing promoted records or modifies any cited source's `url`, `artifact_url`, `artifact_sha256`, or archive key, re-runs the deterministic reader from the verified bytes, and re-runs the live model reader. The required `checks (store)` job fails unless `verify-promoted` completed green on the exact pull-request commit SHA when promoted records changed, while pull requests that publish or change no promoted record skip `verify-promoted` and make zero network or model calls. For untouched already-public promoted records (or promoted results still marked `source_checked` or `reproduced`), the gate checks that the verdict exists, its `table_content_hash` and whole-table `result_ids` match head, live model metadata holds, grounding holds against base-public parents (reading parent names and aliases at the base commit) and base-public `source_checked` `alias_of` records, source and manifest provenance holds at base, and deterministic recomputation holds whenever archive bytes are cached locally.
- **What a `cleared` verdict proves.**
  - The archived bytes hash to the registered key, for a source that was `source_checked` before the pull request and whose origin is on the allowlist in `kb/curation/trusted_source_hosts.txt`. That list holds only hosts where the publisher or the archive decides what a URL serves; it has no host where anyone can upload a file (Zenodo, Figshare, OpenReview, submitter files at NCBI or EBI, code hosting). A result whose only source is on such a host needs a person.
  - Every promoted cell in the table matches the number those bytes print at the claimed row and column. Footnote and role collisions, dispersion and count columns, comparator columns, ambiguous labels and conflicting values are refused.
  - The metric, unit and split agree with explicit markers in the table; a missing marker gives `unsure`.
  - The protocol and subset cite the same table, and every numeric cell in the table was either promoted or excluded with a reason.
  - The configuration's first parent, public at the base commit, matches the reported name without a version or variant suffix.
  - A live model call confirmed every cell.
- **What it does not prove.** That the archived file is the authentic published paper: the verdict is only as good as the review of the source URL and of the allowlist. That the paper's numbers are true. That prose claims or cells the promotion step left out are right. How often the model reader catches an error, which has not been measured live.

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
