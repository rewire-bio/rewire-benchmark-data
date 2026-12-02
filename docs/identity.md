# Record identity

New records get their IDs from what they are, not from an issue number, a date, a batch name or a display title a model picked. If the same source enters the pipeline twice, it produces the same keys, the same record IDs and, when added to the store, no duplicate records and no git changes.

The rules below live in [kb/identity.py](../kb/identity.py), are tested in [kb/tests/test_identity.py](../kb/tests/test_identity.py), and are checked on a fixture by [kb/tools/ingest_twice.py](../kb/tools/ingest_twice.py).

## Source identity

A source record gets a stable key from its content and persistent identifier, checked in this order:

1. **DOI with version where the source has one.** Take `attributes.doi` (or a `doi.org` link in `url`, `artifact_url` or `original_url`), convert it to lower case, strip any resolver prefix (`https://doi.org/`, `http://dx.doi.org/`, `doi:`) and trailing slash or dot. For bioRxiv, medRxiv and arXiv DOIs, keep the preprint version (`v1`, `v2`, and so on) from the DOI suffix, the URL or `attributes.version` as `@v<N>`. Two downloads of the same bioRxiv PDF give the same key even when their PDF bytes and retrieval dates differ.
2. **arXiv or bioRxiv identifier with version.** When there is no DOI, look for an arXiv URL (`arxiv.org/abs/...`, `pdf/...`, `html/...`, or `export.arxiv.org/api/query?id_list=...`) or a bioRxiv or medRxiv content URL, and keep the version suffix (`v<N>`).
3. **Repository address with commit.** When there is neither a DOI nor a preprint identifier, check for a repository host (GitHub, Hugging Face, GitLab, Bitbucket or Codeberg) pinned to a 40-character commit hash, including the repository path or file path within the commit. Repository pages without a commit (and issue or pull request pages) do not qualify here.
4. **Normalised address with content hash.** Fall back to `artifact_url` (or `url`, then `original_url`) normalised by removing the scheme (`http://` or `https://`), lowercasing the host, stripping default ports and trailing slashes, removing tracking parameters (`utm_*`, `fbclid`, `gclid`, `trk`, `usp` and similar parameters), sorting the remaining query parameters and removing the `#fragment`, paired with `artifact_sha256`.

## Content-derived IDs for new records

Each ID has the form `<kind>-<hash>`, where `<hash>` is the first 20 hex characters of the SHA-256 of compact JSON for the identity fields listed below. Dates, issue numbers, batch names, free-text descriptions, review objects and transcribed numbers are left out so re-extracting or re-downloading the same paper does not mint new IDs.

| Kind | Fields included | Fields left out | Why |
| --- | --- | --- | --- |
| `source` | `source_key` | `name`, `description`, `status`, `facets`, `retrieved_at`, `licence`, `publication_status`, `media_type`, `artifact_sha256` (when tier 1, 2 or 3 applies) | A source is the work or pinned file it points to, not the date it was downloaded or the wording of its title |
| `configuration` | `source_key`, `configuration_of`, `system_name` (as named), `checkpoint`, `checkpoint_revision`, `version`, `configuration_type`, `training_setting`, `representation`, `head`, `reported_configuration`, `parameters` | Display `name`, `description`, `status`, `facets`, `source_locator`, `provenance_note`, `review`, `missing_metadata`, `retrieved_at` | Scopes a paper's reported configuration to what was run and how, without collapsing distinct papers that share an ambiguous label before grounding |
| `protocol` | `source_key`, `benchmark_id`, `task_id`, `dataset`, `procedure`, `metric`, `metric_qualifier`, `unit`, `split`, `stratum` | Display `name`, `description`, `status`, `facets`, `source_locator`, `comparison_panels`, `scope_limitations`, `review`, `missing_metadata`, `retrieved_at` | Identifies one paper's exact test procedure, data, split and metric across re-runs without depending on prose descriptions |
| `evaluation` | `protocol_id`, `configuration_id` | Display `name`, `description`, `status`, `facets`, `origin`, `comparison`, `source_locator`, `review`, `missing_metadata`, `retrieved_at` | The store defines one evaluation per configuration and protocol |
| `result` | `source_key`, `candidate_id` (if present) or `locator`, `metric`, `system_name` (as named) | `printed_value`, `numeric_value`, `uncertainty`, `review`, `status`, `name`, `description`, `facets`, `missing_metadata`, `retrieved_at` | Fixes the slot in the source table so re-extraction hits the same ID and a changed number is caught as a conflict instead of creating a duplicate |

## Worked examples

These examples come from [kb/tests/fixtures/ingest_twice.json](../kb/tests/fixtures/ingest_twice.json).

### Source

Input attributes: `doi = "10.64898/2026.04.21.719816"`, `artifact_url = "https://www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf"`, `version = "bioRxiv v1"`, `artifact_sha256 = "aaaa..."`.

- `source_key`: `"doi:10.64898/2026.04.21.719816@v1"`
- Payload: `["source", "doi:10.64898/2026.04.21.719816@v1"]`
- ID: `source-5777f7ed0e6b4fadba1f`

### Configuration

Input: `source_key = "doi:10.64898/2026.04.21.719816@v1"`, `system_name = "Evo 2 7B"`, `checkpoint = "evo2_7b_base"`, `training_setting = "zero_shot"` (all other optional configuration fields empty).

- Payload: `["configuration", "doi:10.64898/2026.04.21.719816@v1", "", "Evo 2 7B", "evo2_7b_base", "", "", "", "zero_shot", "", "", "", ""]`
- ID: `configuration-6e701cbfef4851168fdd`

### Protocol

Input: `source_key = "doi:10.64898/2026.04.21.719816@v1"`, `dataset = "ClinVar missense SNVs"`, `procedure = "Zero-shot variant effect scoring on ClinVar missense SNVs"`, `metric = "auroc"`, `unit = "unitless"`, `split = "heldout"` (other optional protocol fields empty).

- Payload: `["protocol", "doi:10.64898/2026.04.21.719816@v1", "", "", "ClinVar missense SNVs", "Zero-shot variant effect scoring on ClinVar missense SNVs", "auroc", "", "unitless", "heldout", ""]`
- ID: `protocol-f8734f36a12b45627ff9`

### Evaluation

Input: `protocol_id = "protocol-f8734f36a12b45627ff9"`, `configuration_id = "configuration-6e701cbfef4851168fdd"`.

- Payload: `["evaluation", "protocol-f8734f36a12b45627ff9", "configuration-6e701cbfef4851168fdd"]`
- ID: `evaluation-487101334653ca57f442`

### Result

Input: `source_key = "doi:10.64898/2026.04.21.719816@v1"`, `candidate_id = "1111222233334444"`, `metric = "auroc"`, `system_name = "Evo 2 7B"`.

- Payload: `["result", "doi:10.64898/2026.04.21.719816@v1", "candidate", "1111222233334444", "auroc", "Evo 2 7B"]`
- ID: `result-eee244f0a0e37b84d277`

## Idempotent `records -- add`

`npm run records -- add <batch.jsonl> <batch-dir>` checks every incoming record against the store by ID:

- **Same ID, identical content:** skipped. Existing records and provenance rows stay untouched, the command reports how many records were skipped, and it exits 0. Adding the same batch twice leaves the store, the provenance log and `git status` unchanged.
- **Same ID, different content:** refused with an error listing the differing fields, leaving the store and provenance unchanged.

## What is not covered yet

- **Existing records keep their IDs.** None of the existing records in `data/entities/` or `data/evidence/` are renamed by this layer; public IDs and page addresses do not move.
- **The intake agent still names things its own way.** `scripts/agents/intake.mjs` still generates `${batch}-${kind}-${slug(name)}` IDs until it is moved onto this identity layer.
- **Canonical entity grounding.** Resolving source-reported configurations and protocols across papers to canonical models, checkpoints and settings is handled by later grounding stages, not by these extraction-time IDs.
