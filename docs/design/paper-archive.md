# The paper archive: bucket layout, metadata and intake

Decision: [ADR 0006](../adr/0006-paper-archive.html). Accepted by Tim on 2026-12-17 ("Looks great,
do it, please migrate everything to the new format and index"). This page is the design in force.
Change it in the same pull request as any code that departs from it, so the code and the record do
not drift.

The rules every program must follow are in the [archive and data specification](../spec/archive-and-data.md); this
page gives the reasons and the history.

Every paper, repository and web page the database cites is one folder in the R2 bucket. The folder
is an [OCFL 1.1](https://ocfl.io/1.1/spec/) object, and beside the files is one
[RO-Crate](https://www.researchobject.org/ro-crate/) metadata file. Both are open standards with
validators, and both are plain files in folders, so the bucket can be read with no software from
this repository.

## Goals

- **One place.** The bucket holds every original file and what is needed to understand it.
- **Readable folders.** `papers/doi/10.1038_s41467-025-64972-0/` holds `article.pdf`,
  `article.xml`, the supplements and one metadata file.
- **Never overwrite.** A corrected file or a metadata fix is a new version of the folder. The old
  bytes stay and are listed.
- **Checkable.** Every file is listed with its sha256, so any copy of the bucket can be verified.
- **One source for the database.** Extraction reads from the archive and writes beside it, keyed by
  extractor version.

Out of scope here: the extraction pipeline, entity matching, the public website mirror.

## Standards

| Standard | Used for | Why |
| --- | --- | --- |
| OCFL 1.1 | How files sit in folders | Versions that never overwrite, an inventory of every file by digest, dedup within an object, validators (ocfl-py) |
| RO-Crate 1.2 | What the files are | One JSON-LD file in schema.org terms, readable as plain JSON |
| BagIt (RFC 8493) | Not used for storage | No versions. Use it only to hand a subset to someone else |
| JATS XML | Not our metadata | It is the content of `article.xml`, kept as found |
| DataCite, Dublin Core | Not used | We mint no identifiers; RO-Crate maps to them if needed |

Digests are sha256, not the sha512 OCFL prefers (validator warning W004): sha256 is the key the
archive has always used. Files are stored uncompressed, because OCFL digests the bytes as stored.

## Bucket layout

```text
r2://<bucket>/
├── archive/                         OCFL storage root: the record, never overwritten
│   ├── 0=ocfl_1.1                   conformance declaration
│   ├── README.md                    this layout and the rw: vocabulary (kb/archive/README.md)
│   ├── papers/<scheme>/<slug>/      one paper = one OCFL object (doi, arxiv, pmc)
│   ├── repositories/<host>/<slug>/  github, huggingface
│   └── pages/url/<slug>/            anything else: docs pages, leaderboards
├── index/                           rebuilt after every change, never edited by hand
│   ├── works.jsonl                  one line per work: id, kind, title, year, path, head, roles, licences, flags
│   ├── files.jsonl                  one line per file: sha256, work, name, bucket key, role, media type, size, origin, licence
│   ├── unindexed.jsonl              bucket objects no work describes yet
│   └── report.json                  counts, flags, what the last build did
├── inbox/<yyyy-mm-dd>/<upload-id>/  uploads waiting to be filed (see Intake)
├── derived/extractions/<extractor-version>/<work-slug>.json
└── <sha256>.gz                      the old flat store, read only until retired
```

There is no `ocfl_layout.json`: OCFL requires its `extension` to be a registered extension name, and
this layout is local. It is documented in the storage root's `README.md` instead (OCFL 4.1 allows
other files in the root).

### Folder names

The folder comes from the work id (`work_key` in `kb/works/build.py`): kind folder, then the scheme,
then the rest of the id as one folder name. Characters other than letters, digits, `.`, `_` and `-`
become `_`. A name over 120 characters keeps its first 107, then `-` and the first 12 hex digits of
the sha256 of the id. The real id is in the object's `inventory.json` (`id`), so a folder name is
never parsed. The build refuses two works that would share a folder.

| Work id | Folder |
| --- | --- |
| `doi:10.1038/s41467-025-64972-0` | `papers/doi/10.1038_s41467-025-64972-0` |
| `arxiv:2401.01234` | `papers/arxiv/2401.01234` |
| `github:owner/name` | `repositories/github/owner_name` |
| `huggingface:datasets/a/b` | `repositories/huggingface/datasets_a_b` |
| `url:example.org/board` | `pages/url/example.org_board` |

### Inside an object

```text
papers/doi/10.1038_s41467-025-64972-0/
├── 0=ocfl_object_1.1
├── inventory.json, inventory.json.sha256    every version, every file, by sha256
├── v1/
│   ├── inventory.json, inventory.json.sha256
│   └── content/
│       ├── ro-crate-metadata.json
│       ├── article.pdf, article.xml, article.html, landing-page.html, abstract.xml
│       ├── supplements/<name from its URL>
│       ├── metadata/<name>, other/<name>     (papers)
│       └── files/<path from its URL>         (repositories and pages)
└── v2/content/...                            only what v2 added or changed
```

Files are named by role. A second file that would take a used name gets `-2`, `-3` before its
extension, oldest first. A version folder holds only the files that version added; the state of each
version is in `inventory.json` under `versions`.

## Metadata

`ro-crate-metadata.json` has the root entity `./` (the work) and one `File` entity per file.

| Term | On | Meaning |
| --- | --- | --- |
| `identifier` | work | The work id |
| `name`, `description` | work | Title from the source records, and one sentence on what is held |
| `datePublished`, `rw:datePublishedFrom` | work | The work's year (`work`) or, when that is not known, the day its first file was fetched (`retrieval`) |
| `license` | work, file | A link to the licence, when the statement names one licence plainly; the work has one only when every file agrees, else a sentence saying so |
| `hasPart` | work | Every file |
| `encodingFormat`, `contentSize`, `sha256` | file | Media type, bytes, checksum |
| `contentUrl`, `sdDatePublished` | file | Where the file was fetched and when it was first stored |
| `rw:kind` | work | `paper`, `repository`, `other`, `unidentified` |
| `rw:flags` | work | `no-full-text`, `landing-page-stored`, `licence-missing`, `single-copy`, `source-record-without-file`, `origin-unknown` |
| `rw:sourceRecords` | work | Links to the source records (`data/entities/sources.jsonl`) the work was built from |
| `rw:role` | file | `article-pdf`, `article-xml`, `article-html`, `supplement`, `landing-page`, `abstract`, `metadata`, `preprint`, `other`, `file`, `unidentified` |
| `rw:licenceStatement` | file | The licence as recorded, word for word |
| `rw:licenceEvidence` | file | How the licence was found, when the uploader said |
| `rw:identifiedBy`, `rw:doiSeen` | file | How the file was tied to its work (`inbox:<upload>`, `doi-in-first-4kb`, `none`); the first DOI seen in its bytes |
| `rw:checkVerdict`, `rw:checkWords` | file | The byte check of a file offered as the article: verdict and words |
| `rw:copies`, `rw:sourceIds` | file | Where else a copy is kept; which source records the file was stored for |

`rw:` is `https://rewire.it/ns/archive#`. The OCFL inventory records who made each version, when,
and why (`user`, `created`, `message`).

## Reading the archive

A reader never lists folders. It reads `index/files.jsonl`, takes the rows for a `work_id` and a
`role`, and fetches each row's `path`, which is the bucket key of the file in the head version. For
the full history of one work, read its `inventory.json`.

## Intake

Nothing is written into `archive/` by hand. Uploads go to `inbox/`; one ingest job checks them and
files them.

1. **Upload.** `inbox/<yyyy-mm-dd>/<upload-id>/` with the files exactly as downloaded, then
   `upload.json` written last, which marks the upload complete:
   `{"work_id", "title", "requested_by", "notify_url", "files": [{"name", "url", "retrieved_at", "role_hint", "licence", "licence_evidence"}], "code_repositories": [{"url", "relation"}]}`.
   `code_repositories` is optional; an upload with it and no files adds repositories to a work the
   archive holds.
   `role_hint` is `article-pdf`, `article-xml`, `article-html`, `preprint`, `supplement` or
   `other`. `work_id` follows `work_key`.
2. **Trigger.** The archival agent sends `repository_dispatch` type `archive-inbox` with
   `client_payload.uploads`, which starts `archive-build.yml`. An hourly run of the same workflow
   picks up anything missed and stops at once when no upload is waiting. An R2 event notification on
   `inbox/` can send the same dispatch once Tim sets the Cloudflare rule.
3. **Identify.** The work id from `upload.json`, else a DOI or arXiv id in the file, checked against
   Crossref or Europe PMC.
4. **Check.** `kb/works/check_bytes.py`: a PDF needs 3 pages and 300 words of text layer, an XML or
   HTML 1,500 words. A file that fails is filed as `landing-page` or `other`, never as an article.
5. **File.** A new work becomes a new object; a known work gets a new version. Unchanged files are
   not copied again.
6. **Refuse.** What cannot be identified stays in `inbox/` with an `ingest-report.json` saying why.
   A filed upload gets one too; an upload with a report is never read again. Uploads are not deleted.
7. **After.** Rebuild `index/`. Extraction of new or changed works at the pinned extractor version is
   started separately while extraction is paused.

The same job files any flat-store object that no work lists. One whose first 4 KB name the DOI of a
known work is added to that work as an `other` file (`rw:identifiedBy` `doi-in-first-4kb`). The rest
become `unidentified` works at `unidentified/sha256/<hex>`, flagged `origin-unknown`, with any DOI seen
recorded as `rw:doiSeen`, so no stored byte is outside the archive. Filing one properly later is a new
version of the right work.

**Add-only.** A build starts from what the archive already holds (each object's head
`ro-crate-metadata.json`) and adds the index's works and what is waiting. A file once archived keeps
its name and is never dropped from a later version, even when the git index no longer lists it.

The archival agent that finds and downloads papers into the inbox is designed in
[its own doc](https://claude.ai/artifact/CgBy74QCS4iTr4rip8KGAx) and lives in `kb/archive_agent/`:
resolve the paper with open APIs (Crossref, OpenAlex, Europe PMC, arXiv), fetch from known open
sources with code, and only then let a DeepSeek-driven headless browser look for what is still
missing, under a per-paper spend cap. It writes only to `inbox/`.

## Integrity

- **Never overwrite, never delete.** Uploads are contents first, then version inventories, then root
  inventories, so an interrupted upload never leaves an inventory that names a missing file. No step
  uses `--delete`. Removing a work (a takedown) is the one manual step and is recorded in the object's
  `logs/`.
- **Validated after every build.** `archive-build.yml` downloads the whole of `archive/` and validates
  every object and digest with ocfl-py.
- **Fixity.** A monthly re-validation of the whole archive (`archive-fixity.yml`). A mismatch is reported, not repaired.
- **Everything private.** Every archived file stays in the private bucket, whatever its licence. What is
  published is the metadata only: `index/` and each work's `ro-crate-metadata.json`, whose
  `contentUrl` links every file to the place it was fetched from. The licence is recorded as
  metadata and no longer decides whether bytes are published (decision of 2026-12-17, below).

## Code

| Path | What it does |
| --- | --- |
| `kb/archive/ocfl_store.py` | Plans and writes OCFL versions (forward deltas), checks an object |
| `kb/archive/crate.py` | Folder from work id, file names by role, licence URLs, the RO-Crate document |
| `kb/archive/migrate.py` | Builds every work against the flat store, adds versions where a work changed, writes `index/` |
| `kb/archive/ingest.py` | Files inbox uploads (byte check, role, work id) and unlisted flat-store objects as works for the build |
| `kb/archive/validate.py` | Validates a storage root with ocfl-py |
| `.github/workflows/archive-build.yml` | Runs the build in Actions (dry run by default), uploads, re-validates from the bucket |

## Decisions

| Date | Decision |
| --- | --- |
| 2026-12-17 | OCFL objects with RO-Crate metadata, as above (Tim accepted the design) |
| 2026-12-17 | Files keep OCFL's `v1/content/` nesting, for standard versioning |
| 2026-12-17 | Papers, repositories and web pages all go in the archive |
| 2026-12-17 | The old flat store and the git index (`data/archive/objects`, `sources.jsonl`) stay until Tim agrees to retire them; nothing is deleted |
| 2026-12-17 | No second copy with another provider yet: it needs an account and a key from Tim |
| 2026-12-17 | No public/private split: all files stay private and only the metadata is published, linking to the originals (Tim, 19:22 UTC). Licences are recorded, not used to gate publication. No new objects go to the GitHub release mirror; the 1,822 objects already there stay until a private second copy exists, and removing them is Tim's call |
| 2026-12-17 | A second copy with another provider is deferred: Tim does not need a backup now (19:25 UTC). The GitHub release mirror stays as it is meanwhile |
| 2026-12-17 | Extraction results go to `derived/extractions/`; the 25 trial results at `extractions/2f6ceabd7d7c/` stay where they are |
| 2026-12-17 | The GitHub release mirror is retired (Tim, 19:24 UTC, with no second copy for now). Workflow `archive-mirror-retire.yml` (since removed, its one job done; run 50154300012, 21:03 UTC) found all 871 mirrored files in R2 with the same name and size, then deleted the 16 releases and tags `archive/objects-0` to `archive/objects-f`. The manifest rows have `mirrors: []` (PR 672) and `npm run archive -- publish` refuses to run except as a dry run. R2 is now the only copy, and only workflows with the R2 secrets can read archived bytes |

## Open

- A second copy of `archive/` with another provider (deferred by Tim, 2026-12-17). Since the release mirror was retired,
  R2 is the only copy of every file.
- How the metadata is published (for example a public read-only copy of `index/` and the RO-Crate files,
  or a release of them).
- When the flat store and the git index may be retired.
- The 99 papers whose files sat unlisted in the flat store are being fetched whole by the archival
  agent; until then those files are `unidentified` works or `other` files on known works.
