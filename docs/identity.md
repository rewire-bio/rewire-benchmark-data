# Record identity

New records get their IDs from what they are, not from an issue number, a date, a batch name or a display title a model picked. If the same source enters the pipeline twice, it produces the same keys, the same record IDs and, when added to the store, no duplicate records and no git changes.

The rules below live in [kb/identity.py](../kb/identity.py), are tested in [kb/tests/test_identity.py](../kb/tests/test_identity.py), and are checked on a fixture by [kb/tools/ingest_twice.py](../kb/tools/ingest_twice.py).

## Study identity and source identity

A study and a file are two different things. A paper's PDF, its Europe PMC XML, its HTML landing page and its supplementary workbooks belong to one work, yet each is its own source artifact and can carry its own tables and locators. Identity is split into two keys:

- **`study_key(source)`** identifies the work. All files of one paper or preprint version share it. The leaderboard ([kb/board.py](../kb/board.py)), the disagreement finder ([kb/discrepancies.py](../kb/discrepancies.py)) and the "one paper counted as two studies" audit should count studies by this key.
- **`source_key(source)`** identifies one file or page of that work. All per-artifact record IDs (`source`, `configuration`, `protocol`, `result` and, through `protocol_id` and `configuration_id`, `evaluation`) derive from `source_key` rather than `study_key`, so a paper and its supplementary tables get distinct source and result records while two downloads of the same file still get the same ID.

### Study key rules

A source record gets its `study_key` from its persistent identifier or work address, checked in this order:

1. **DOI with version where the source has one.** Take `attributes.doi` (or a `doi.org` link in `url`, `artifact_url` or `original_url`), convert it to lower case, strip any resolver prefix (`https://doi.org/`, `http://dx.doi.org/`, `doi:`) and trailing slash or dot. For bioRxiv, medRxiv and arXiv DOIs, keep the preprint version (`v1`, `v2`, and so on) from the DOI suffix, the URL or `attributes.version` as `@v<N>`. Two downloads of the same bioRxiv PDF give the same `study_key` even when their PDF bytes and retrieval dates differ.
2. **arXiv or bioRxiv identifier with version.** When there is no DOI, look for an arXiv URL (`arxiv.org/abs/...`, `pdf/...`, `html/...`, or `export.arxiv.org/api/query?id_list=...`) or a bioRxiv or medRxiv content URL, and keep the version suffix (`v<N>`).
3. **Repository address with commit.** When there is neither a DOI nor a preprint identifier, check for a repository host (GitHub, Hugging Face, GitLab, Bitbucket or Codeberg) pinned to a 40-character commit hash, including the repository path or file path within the commit. Repository pages without a commit (and issue or pull request pages) do not qualify here.
4. **Normalised address with content hash.** Fall back to `artifact_url` (or `url`, then `original_url`) normalised by removing the scheme (`http://` or `https://`), lowercasing the host, stripping default ports and trailing slashes, removing tracking parameters (`utm_*`, `fbclid`, `gclid`, `trk`, `usp` and similar parameters), sorting the remaining query parameters and removing the `#fragment`, paired with `artifact_sha256`.

### Source key rules

`source_key(source)` starts from `study_key(source)` and adds what distinguishes this file or page within the study, checked in this order:

1. **Archive member path.** When the record states `artifact_member` or `archive_member` (for example one workbook inside a supplementary zip archive), append `|member:<path>` (with any leading `./` or `/` removed). This comes first so files extracted from one archive URL still differ even across mirror URLs.
2. **Artifact address normalised.** Otherwise, if the `study_key` is not already in the `address_hash` tier, take the first non-empty URL from `artifact_url`, `retrieval_url`, `original_artifact_url`, `url` and `original_url` that is not a bare `doi.org` resolver link, normalise it with the same URL normalisation rule, and append `|addr:<normalised_address>`. A paper's HTML page, its PDF and each supplementary file get distinct source keys, while two downloads of the same PDF URL get the same source key despite differing bytes.
3. **Stated role.** When neither an archive member nor a distinguishing artifact address is present (for example a record carrying only a bare `doi.org` URL), check `source_type` or `role` (`main text`, `supplement 1`, and so on, lowercased with separators collapsed to spaces) and append `|role:<role>`.
4. **Content hash fallback.** Only when nothing above distinguishes the artifact within the study (and `study_key` does not already include the content hash) append `|sha256:<artifact_sha256>`.

## Content-derived IDs for new records

Each ID has the form `<kind>-<hash>`, where `<hash>` is the first 20 hex characters of the SHA-256 of compact JSON for the identity fields listed below. Dates, issue numbers, batch names, free-text descriptions, review objects and transcribed numbers are left out so re-extracting or re-downloading the same file does not mint new IDs.

Every ID function that takes a source uses `source_key`, not `study_key`:

| Kind | Key used | Fields included | Fields left out | Why |
| --- | --- | --- | --- | --- |
| `source` | `source_key` | `source_key` | `name`, `description`, `status`, `facets`, `retrieved_at`, `licence`, `publication_status`, `media_type`, `artifact_sha256` (when member, address or role distinguishes it) | A source record is one file or page of a study, not the retrieval timestamp, display title or fluctuating PDF bytes |
| `configuration` | `source_key` | `source_key`, `configuration_of`, `system_name` (as named), `checkpoint`, `checkpoint_revision`, `version`, `configuration_type`, `training_setting`, `representation`, `head`, `reported_configuration`, `parameters` | Display `name`, `description`, `status`, `facets`, `source_locator`, `provenance_note`, `review`, `missing_metadata`, `retrieved_at` | Scopes a source-reported configuration to the specific file it was read from until grounding, without colliding across papers or supplements |
| `protocol` | `source_key` | `source_key`, `benchmark_id`, `task_id`, `dataset`, `procedure`, `metric`, `metric_qualifier`, `unit`, `split`, `stratum` | Display `name`, `description`, `status`, `facets`, `source_locator`, `comparison_panels`, `scope_limitations`, `review`, `missing_metadata`, `retrieved_at` | Identifies one source file's exact test procedure, data, split and metric across re-runs without depending on prose descriptions |
| `evaluation` | `source_key` (via `protocol_id` and `configuration_id`) | `protocol_id`, `configuration_id` | Display `name`, `description`, `status`, `facets`, `origin`, `comparison`, `source_locator`, `review`, `missing_metadata`, `retrieved_at` | The store defines one evaluation per configuration and protocol; inheriting `source_key` from both keeps files separate |
| `result` | `source_key` | `source_key`, `candidate_id` (if present) or `locator`, `metric`, `system_name` (as named) | `printed_value`, `numeric_value`, `uncertainty`, `review`, `status`, `name`, `description`, `facets`, `missing_metadata`, `retrieved_at` | Fixes the slot in one specific source file (such as main text Table 1 versus supplementary Table S1) so re-extraction hits the same ID and a changed number is caught as a conflict |

## Worked examples

These examples come from [kb/tests/fixtures/ingest_twice.json](../kb/tests/fixtures/ingest_twice.json).

### Source (paper PDF and supplement with one DOI)

Paper input attributes: `doi = "10.64898/2026.04.21.719816"`, `artifact_url = "https://www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf"`, `version = "bioRxiv v1"`, `artifact_sha256 = "aaaa..."`.

- `study_key`: `"doi:10.64898/2026.04.21.719816@v1"`
- `source_key`: `"doi:10.64898/2026.04.21.719816@v1|addr:www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf"`
- Payload: `["source", "doi:10.64898/2026.04.21.719816@v1|addr:www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf"]`
- ID: `source-35feb5d58995ff6292d5`

A second download of that PDF with `artifact_sha256 = "bbbb..."` gives the exact same `study_key`, `source_key` and `source-35feb5d58995ff6292d5`.

Supplement input attributes: `doi = "10.64898/2026.04.21.719816"`, `artifact_url = "https://www.biorxiv.org/content/biorxiv/early/2026/04/23/2026.04.21.719816/DC1/embed/media-1.xlsx"`, `version = "bioRxiv v1, Table S1"`, `artifact_sha256 = "cccc..."`.

- `study_key`: `"doi:10.64898/2026.04.21.719816@v1"` (same study)
- `source_key`: `"doi:10.64898/2026.04.21.719816@v1|addr:www.biorxiv.org/content/biorxiv/early/2026/04/23/2026.04.21.719816/DC1/embed/media-1.xlsx"`
- ID: `source-08e861e81c283fc8851b` (different source record)

### Configuration

Input: `source_key = "doi:10.64898/2026.04.21.719816@v1|addr:www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf"`, `system_name = "Evo 2 7B"`, `checkpoint = "evo2_7b_base"`, `training_setting = "zero_shot"` (all other optional configuration fields empty).

- Payload: `["configuration", "doi:10.64898/2026.04.21.719816@v1|addr:www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf", "", "Evo 2 7B", "evo2_7b_base", "", "", "", "zero_shot", "", "", "", ""]`
- ID: `configuration-bdd5b06f0fbf1eb2a972`

### Protocol

Input: `source_key = "doi:10.64898/2026.04.21.719816@v1|addr:www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf"`, `dataset = "ClinVar missense SNVs"`, `procedure = "Zero-shot variant effect scoring on ClinVar missense SNVs"`, `metric = "auroc"`, `unit = "unitless"`, `split = "heldout"` (other optional protocol fields empty).

- Payload: `["protocol", "doi:10.64898/2026.04.21.719816@v1|addr:www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf", "", "", "ClinVar missense SNVs", "Zero-shot variant effect scoring on ClinVar missense SNVs", "auroc", "", "unitless", "heldout", ""]`
- ID: `protocol-5e24382ec237860e1c5b`

### Evaluation

Input: `protocol_id = "protocol-5e24382ec237860e1c5b"`, `configuration_id = "configuration-bdd5b06f0fbf1eb2a972"`.

- Payload: `["evaluation", "protocol-5e24382ec237860e1c5b", "configuration-bdd5b06f0fbf1eb2a972"]`
- ID: `evaluation-73b4326c317c3d1dbefd`

### Result

Input: `source_key = "doi:10.64898/2026.04.21.719816@v1|addr:www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf"`, `candidate_id = "1111222233334444"`, `metric = "auroc"`, `system_name = "Evo 2 7B"`.

- Payload: `["result", "doi:10.64898/2026.04.21.719816@v1|addr:www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf", "candidate", "1111222233334444", "auroc", "Evo 2 7B"]`
- ID: `result-c18bf0fc1eeae56e65a6`

## Idempotent `records -- add`

`npm run records -- add <batch.jsonl> <batch-dir>` checks every incoming record against the store by ID:

- **Same ID, identical content:** skipped. Existing records and provenance rows stay untouched, the command reports how many records were skipped, and it exits 0. Adding the same batch twice leaves the store, the provenance log and `git status` unchanged.
- **Same ID, different content:** refused with an error listing the differing fields, leaving the store and provenance unchanged.

## What is not covered yet

- **Existing records keep their IDs.** None of the existing records in `data/entities/` or `data/evidence/` are renamed by this layer; public IDs and page addresses do not move.
- **Board and discrepancy study grouping.** `kb/board.py` (via `kb/migrate.py`) and `kb/discrepancies.py` still group studies from `attributes.doi` and `companion_of` links rather than `study_key` until they are updated to use `study_key`.
- **The intake agent still names things its own way.** `scripts/agents/intake.mjs` still generates `${batch}-${kind}-${slug(name)}` IDs until it is moved onto this identity layer.
- **Canonical entity grounding.** Resolving source-reported configurations and protocols across papers to canonical models, checkpoints and settings is handled by later grounding stages, not by these extraction-time IDs.
