# Content audits over the knowledge base

Structural checks validate JSON schema, link targets and required fields on individual records. Content audits in `kb/audits/` run over the assembled SQLite knowledge base (`kb/build/kb.sqlite`), comparison artifacts (`kb/build/boards.json` and `kb/build/discrepancies.json`) and local archived layers to catch content defects that cut across records.

## Running audits

Run the full pack from the repository root after building and curating the SQLite database:

```sh
python3 kb/migrate.py --check
python3 kb/curate.py
python3 kb/board.py
python3 kb/discrepancies.py --release unreleased --out kb/build/discrepancies.json
python3 kb/audit.py
```

Common flags on `kb/audit.py`:

- `--db <path>`: path to the SQLite database (defaults to `kb/build/kb.sqlite`).
- `--only <audit-id>`: run only one named audit (repeatable).
- `--json <file>`: write a structured JSON report including summary metrics, all findings and baseline diffs.
- `--baseline <path>`: path to the accepted baseline file (defaults to `kb/audits/baseline.json`).
- `--write-baseline`: regenerate `kb/audits/baseline.json` from the current findings.
- `--archive-cache <dir>`: directory containing locally cached archive objects (`<2hex>/<sha256>.gz`, defaults to `ARCHIVE_CACHE` or `data/archive/cache`).

## How the baseline and finding IDs work

Each finding gets a deterministic `finding_id`: `<audit-id>-<sha256[:16]>` computed over `[audit_id, sorted(record_ids)]`. Adding unrelated records or reordering inputs never shifts existing finding IDs.

`kb/audits/baseline.json` stores the finding IDs known on the current store for each audit:

1. If an audit runs (`status: "checked"`) and surfaces any finding ID not present in `baseline.json`, `kb/audit.py` exits with status `1` (unless the audit is marked `advisory=True`, in which case new findings are reported without failing CI).
2. Existing findings present in `baseline.json` do not fail the run.
3. Findings in `baseline.json` that no longer appear in the current store are reported as `fixed` so maintainers can shrink the baseline cleanly with `--write-baseline`.
4. Every audit declares the tables and external files it needs. When a required table, table view, manifest or archived file set is absent, the audit returns `status: "not checked"` with an explicit reason instead of a silent pass.

## Store audits

### `split-studies`

Statement: Two sources from the same work lack a companion link or shared DOI, splitting one study into two.

Needs: `record`, `record_source`, `source`, `source_study`, `link`, `observation`, and optional `boards.json` and `discrepancies.json`.

Rules:
- `preprint-version`: active result or evaluation sources whose URLs, DOIs or metadata share an arXiv or bioRxiv/medRxiv base identifier, or where one record names a DOI matching another active source, while belonging to different `source_study` groups without `companion_of`.
- `same-title`: active result or evaluation sources whose normalised titles match without `companion_of` or a shared DOI (excluding distinct paths inside the Rewire benchmark repository).
- `co-cited-paper`: a no-DOI source and a DOI source co-cited by the same active result or its linked evaluation without `companion_of` (excluding multi-paper repository/leaderboard aggregators).

When `boards.json` and `discrepancies.json` are present, the summary counts how many unresolved discrepancies and board rows place both sources of any flagged pair on one side as separate studies. When either file is absent, those fields explicitly report `not checked`.

### `unparented-configurations`

Statement: A configuration with results has no `configuration_of`, `variant_of`, or `family` link, leaving its results unranked.

Needs: `record`, `link`, `evaluation`, `observation`.

Lists active `configuration` records with at least one non-disputed active result and no `configuration_of`, `variant_of` or `family` link (excluding multi-model combinations that carry `combination_rule`), sorted largest first by stranded result count.

### `mislabeled-model-kind`

Statement: A model record has results from only one benchmark and signals a benchmark baseline, table row, or challenge team.

Needs: `record`, `link`, `system`, `assessment`, `evaluation`, `observation`.

Lists active `model` records whose non-disputed results come from strictly one benchmark and whose name, description, missing profile or table/baseline source locator indicate an in-benchmark baseline, generic architecture baseline, challenge team or unprofiled table row. Candidate records are reported for human review and never automatically retyped.

### `non-parameter-size`

Statement: A model or configuration size parsed from text comes from a context length, cell count, or species count rather than parameters.

Needs: `record`, `system`.

Replays the field order and token matcher of `Index.size` in `kb/discrepancies.py` (`name`, `model_version`, `checkpoint`, `reported_name`) on active `model` and `configuration` records, and flags any accepted `K` or `M` token whose surrounding text indicates a sequence/context length, cell/transcriptome/donor count, or species/mammal count. Expects zero violations after the parser fix.

### `version-cell-drift`

Statement: Two results on the same system, test, and metric from versions of one paper report different values.

Needs: `record`, `record_source`, `source`, `link`, `system`, `assessment`, `evaluation`, `observation`.

Uses the paper-version pairing rules (`preprint-version` and `same-title`, including pairs already linked with `companion_of`) to compare non-disputed numeric results on the same normalised system, test/dataset signature, metric, qualifier and aggregation that differ between paper versions.

### `placeholder-or-contradictory-value`

Statement: A result has a placeholder printed value with a numeric value, a printed/numeric mismatch, or a percent stored under unit fraction.

Needs: `record`, `observation`.

Rules:
- `placeholder-with-numeric`: `numeric_value` is populated while `printed_value` is empty, a dash, `N/A`, `NaN`, `OOM` or similar placeholder.
- `printed-numeric-mismatch`: `printed_value` parses to a plain number, percentage or spread that disagrees with `numeric_value` beyond rounding tolerance (skipping rows that explicitly declare `printed_value_basis`, `numeric_representation`, scientific notation or a `scope_note` explaining a bracketed subset value).
- `percent-as-fraction`: `numeric_value > 1.0` when `unit` is `fraction` on a metric bounded by `1`.

### `setting-class-mismatch`

Statement: A result sits under a curation setting whose variant or data class contradicts the result record.

Needs: `setting`, `protocol_setting`, `setting_observation_v`, `observation`, `record` (and optional `grounding`).

Checks settings whose names or definitions restrict the variant/data class (`missense`, `indel`, `coding`, `noncoding`) against the assigned observations' `name`, `metric_qualifier`, `scoring_conditions` and `grounding.subset`. Returns `not checked` when the curation tables from `kb/curate.py` have not been built.

### `forbidden-use-case-tie`

Statement: Reviewed use-case relevance ties both a test and its parent or parts to one use case, or ties an excluded test.

Needs: `record`, `link`, `claim`, `use_case`.

Inspects active reviewed (`source_checked` or `reproduced`) `direct` and `proxy` claims under `links:assessed_by:<test>` targeting a use case:
- `parent-and-part`: enforces mapping rule 3 by flagging a test and its explicit `part_of` / `evaluates_task` parent, or an aggregate (`-all`, `-overall`, `-mean`) and its per-partition siblings on the same benchmark, tied to the same use case.
- `listed-exclusion`: enforces mapping rule 4 by flagging tests whose names or identifiers match concrete exclusions listed on the use case (such as `tumour-only`, `duplications`, or synthetic/simulated reads).

### `duplicate-evaluation-metric`

Statement: An evaluation never holds two active results for the same metric and condition.

Needs: `record`, `evaluation`, `observation`.

Groups active results (`status` not in `excluded`, `superseded`, on non-excluded/non-superseded evaluations) by `(evaluation_id, metric, metric_qualifier, aggregation, scoring_conditions, conditioning, condition, split, seed, label_scope, criterion, metric_implementation)` and reports any group with two or more results.

## Archived benchmark-file audits

Audits that read raw benchmark artifacts declare `needs_archived_files` and resolve files through `kb/audits/archive.py`, which joins `data/archive/objects/*.jsonl` and `data/omics/layers/registry.jsonl` to benchmark records without making any network calls. When cached archive objects (`ARCHIVE_CACHE` or `data/archive/cache/<2hex>/<sha256>.gz`) are unavailable, as in CI where private archive credentials are absent, file-based audits report `not checked` with the missing-archive reason and list the affected benchmarks instead of silently passing.

### Implemented: `folds-share-identifiers`

Statement: Training, validation, and test split files of a benchmark share row identifiers across folds.

Needs: `record`, `record_source`, `link`, `data/archive/objects/*.jsonl`, `data/omics/layers/registry.jsonl`, `archived:split_files`.

Inspects archived CSV/TSV split tables (standalone or inside ZIP containers listed in the layer registry) containing a recognised identifier column (`id`, `identifier`, `molecule_id`, `compound_id`, `sample_id`, `spectrum_id`, `variant_id`, `protein_id`, `gene_id`, `inchikey`, `smiles`, etc.) and either multiple split files or a fold/split column. Reports any identifier present in more than one fold, together with `benchmarks_run`, `benchmarks_skipped_unfetched` and `benchmarks_without_usable_id_folds`.

### Specified benchmark-file audits not yet implemented

- `answer-at-position-zero`: Checks whether the ground-truth answer appears inside the candidate pool and systematically sits at index `0` across evaluation queries (making index-ordered retrieval trivially perfect). Needs: `archived:candidate_files` and `archived:split_files` containing per-query candidate lists with candidate order preserved and ground-truth identifiers.
- `duplicate-candidates`: Checks for duplicate molecules, spectra or identifiers within a single query's candidate pool or duplicated across train/validation/test pools after canonicalisation. Needs: `archived:candidate_files` and `archived:split_files` with candidate identifier columns (`inchikey`, `smiles`, `id`) and split membership.
- `answer-candidate-format-mismatch`: Checks whether ground-truth target answers use a different string formatting, canonicalisation, salt/charge state or identifier namespace than the candidate column. Needs: `archived:candidate_files` and `archived:split_files` containing both the answer column and the candidate identifier column.
- `paper-vs-released-file-counts`: Compares dataset, split and query counts stated in the paper or knowledge-base `dataset` / `dataset_subset` / `assessment` records against actual row and split counts in the archived tables. Needs: `record`, `assessment`, `dataset`, `dataset_subset`, `archived:benchmark_tables` and `archived:split_files`.

## Adding a new audit

1. Add a module under `kb/audits/` exporting `AUDIT = Audit(id=..., statement=..., needs=[...], run=run, advisory=..., needs_archived_files=...)`.
2. Verify all required tables and artifacts inside `run(ctx)` and return `AuditResult(..., status="not checked", reason=...)` whenever an input is absent.
3. Register `AUDIT` in `ALL_AUDITS` in `kb/audit.py`.
4. Add fixture unit tests in `kb/tests/test_audits.py` covering a positive case, a near miss and the missing-input `not checked` path.
5. Run the audit against the local store, read at least five findings to confirm precision (marking `advisory=True` if borderline), and refresh `kb/audits/baseline.json` with `python3 kb/audit.py --write-baseline`.
