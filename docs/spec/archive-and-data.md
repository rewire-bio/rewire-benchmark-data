# Archive and data specification

Version 3.16, 2026-12-31. Owner: Tim Richardson.

This is the contract for how a source is kept, indexed and turned into records: the primary sources, the
data indexes over them, and the structured data built from them. Where another document or a comment
disagrees with this one, this one wins and the other is corrected. The reasons behind the design are in
[paper-archive.md](../design/paper-archive.md), [ADR 0006](../adr/0006-paper-archive.html) and the
[addressing design](https://claude.ai/artifact/EDhA2VWfKkkNkYFgNN3A4b).

## 1. How to read it

MUST, MUST NOT, SHOULD and MAY have the meanings of RFC 2119 and RFC 8174, only in capitals.

Every rule has an id and names what enforces it, as `file::name` of a test or a check in this
repository. A rule that nothing enforces yet names its gap instead (G1, G2, ...), listed in
[section 11](#11-gaps). `kb/pipeline/tests/test_spec.py` fails when a rule names neither, names
something that does not exist, or when the gap list and the rules disagree. A gap is closed by the pull
request that adds the check, which replaces the gap id with the check's name.

A gap means today's code or data may break the rule. New work MUST NOT add to it.

## 2. The layers

| Layer | Holds | May decide | Where |
| --- | --- | --- | --- |
| 1. Primary sources | The original files, byte for byte, and what each one is | Nothing about content | `archive/` in the bucket |
| 2. Data indexes | What is in the archive (the bucket index), and what each source prints (the source store, which is the corpus, section 6.3) | Nothing about meaning | `index/` and `derived/structure/` in the bucket |
| 3. Structured data | Which system, benchmark, metric and value a printed cell stands for | Meaning, citing layer 2 addresses | `derived/<stage>/` in the bucket, then `data/entities/` and `data/evidence/` in git |

| Id | Rule | Enforced by |
| --- | --- | --- |
| L1 | A layer MUST be built only from the layers above it in this table. Layer 2 MUST be rebuildable from layer 1 alone. | `kb/pipeline/tests/test_structure.py::test_rule_the_store_depends_on_no_later_stage_and_calls_no_model` |
| L2 | A fact in layer 3 MUST cite the place in layer 1 it rests on, never a row or a file of layer 2. | Gap G2, G4 |
| L3 | Every archived file is private. Only metadata, addresses, short quotes and records MAY be published. | Gap G12. No new copies: `kb/tests/test_archive_rules.py::test_no_new_copy_of_an_archived_file_is_published`, `kb/tests/test_archive_rules.py::test_the_website_package_holds_no_archived_file` |

## 3. Identifiers

### 3.1 Work id

A work is one paper, repository or web page. Its id is `<scheme>:<rest>`, compared as a string.

| Scheme | Form | Kind | Example |
| --- | --- | --- | --- |
| `doi` | Lower case. A preprint's version suffix (`v2`) and an eLife version (`.2`) are dropped | `paper` | `doi:10.1038/s41467-025-64972-0` |
| `arxiv` | New-style id, no version. A DOI under `10.48550/arxiv.` is written this way | `paper` | `arxiv:2401.01234` |
| `pmc` | Upper-case `PMC`. Only when the paper has no DOI or arXiv id | `paper` | `pmc:PMC1234567` |
| `acl` | ACL Anthology id (new-style lower case, legacy upper case). Only when the paper has no DOI | `paper` | `acl:2020.emnlp-main.523` |
| `pmlr` | PMLR volume and slug, lower case. Only when the paper has no DOI | `paper` | `pmlr:v119/chen20j` |
| `github` | `owner/name`, lower case, no `.git` | `repository` | `github:owner/name` |
| `huggingface` | `owner/name`, lower case, with `datasets/` or `spaces/` where it applies | `repository` | `huggingface:datasets/a/b` |
| `url` | Lower case, no `http(s)://`, no trailing `/` | `other` | `url:example.org/board` |
| `sha256` | The hash of a file nobody has identified | `unidentified` | `sha256:<64 hex>` |

A preprint and its published article are two works, joined in layer 3 by `companion_of`.

A paper has one work. When it was filed under two ids, the two are merged (section 4.9): the work
under the `doi:` id stays, and the other id is kept on it as `also_known_as` and leads to it from
then on.

### 3.2 Other identifiers

| Identifier | Form |
| --- | --- |
| File | The sha256 of its original, uncompressed bytes, 64 lower-case hex digits |
| Archive folder | `<kind folder>/<scheme>/<slug>`; the slug rule is in 4.1 |
| Derived file name | The work id with each run of characters outside `A-Z a-z 0-9 . _ -` replaced by `_`; when that changed anything, `-` and the first 8 hex of the id's sha256 |
| Stage or parser version | 12 hex: a hash of the code files and settings that shape the output |
| Record | A lower-case slug, unique over all kinds, never reused or changed |

| Id | Rule | Enforced by |
| --- | --- | --- |
| N1 | A work MUST have exactly one id, in the form above. | `kb/pipeline/spec/formats.py::WORK_ID`, `kb/archive/tests/test_archive.py::test_a_work_id_has_one_spelling` |
| N2 | A program MUST take the id from metadata and MUST NOT parse it back out of a folder or file name. | `kb/tests/test_archive_rules.py::test_no_code_reads_an_id_back_out_of_a_path` |
| N3 | Two works MUST NOT share an archive folder or a derived file name. | `kb/archive/tests/test_archive.py::test_clashing_folders_are_refused`, `kb/pipeline/tests/test_runner.py::test_slugs_never_collide_and_safe_ids_keep_their_name` |
| N4 | A file MUST be named by the hash of its bytes, and a reader MUST check the hash after fetching. | `kb/archive/tests/test_archive.py::test_bytes_that_do_not_match_their_key_are_refused`, `kb/pipeline/works.py::object_reader` |

## 4. Layer 1: primary sources

### 4.1 Layout

`archive/` is an [OCFL 1.1](https://ocfl.io/1.1/spec/) storage root. Each work is one OCFL object.

```text
archive/
  0=ocfl_1.1
  README.md
  papers/<doi|arxiv|pmc>/<slug>/
  repositories/<github|huggingface>/<slug>/
  pages/url/<slug>/
  unidentified/sha256/<hex>/

<object>/
  0=ocfl_object_1.1
  inventory.json, inventory.json.sha256
  v1/
    inventory.json, inventory.json.sha256
    content/
      ro-crate-metadata.json
      article.pdf, article.xml, article.html, preprint.pdf, landing-page.html, abstract.xml
      supplements/<name>, metadata/<name>, other/<name>     papers
      files/<path>                                          repositories and pages
  v2/content/...                                            only what v2 added or changed
```

The slug is the id after its scheme, with each run of characters outside `A-Z a-z 0-9 . _ -` replaced by
`_`. A slug over 120 characters keeps its first 107, then `-` and the first 12 hex of the id's sha256.

| Id | Rule | Enforced by |
| --- | --- | --- |
| A1 | The storage root and every object MUST be valid OCFL 1.1 with sha256 digests. | `kb/archive/validate.py::validate`, `.github/workflows/archive-build.yml::validate every object` |
| A2 | Files MUST be stored exactly as fetched, uncompressed. | `kb/archive/tests/test_archive.py::test_migrate_builds_objects_index_and_versions` |
| A3 | A stored version MUST NOT be changed or deleted, except by a withdrawal (section 4.8) or when its work is merged into another (section 4.9). A correction, a new file or a metadata fix is a new version. | `kb/archive/tests/test_archive.py::test_versions_are_forward_deltas` |
| A4 | A later version MUST NOT drop or rename a file an earlier one held, except a file withdrawn under section 4.8, a work merged into another under section 4.9, whose files the other work then holds, and a file whose role is corrected under rule A33, which takes the name of its new role. | `kb/archive/tests/test_archive.py::test_a_build_never_drops_what_the_archive_holds`, `kb/archive/tests/test_archive.py::test_a_role_is_corrected_from_an_approved_list_and_keeps_what_it_was` |
| A5 | A build that changes nothing MUST write no version. | `kb/archive/tests/test_archive.py::test_code_repositories_ride_along_without_new_versions` |
| A6 | Only `archive-build.yml` MAY write or delete under `archive/`. It uploads content first, version inventories next and root inventories last, and deletes only what sections 4.8 and 4.9 allow. | `.github/workflows/archive-build.yml::Upload, contents first and inventories last` |
| A7 | The whole archive MUST be re-hashed at least once a month, whether or not anything was added. | `.github/workflows/archive-fixity.yml::schedule` |

A takedown and a withdrawal (section 4.8) are the exceptions to A3. A takedown is done by hand on Tim's word and recorded in the object's `logs/`.

### 4.2 File roles

Each file has one role, which fixes its name in the object.

| Role | Meaning | Name |
| --- | --- | --- |
| `article-pdf`, `article-xml`, `article-html` | The full text, having passed the byte check | `article.<ext>` |
| `preprint` | A full text of an earlier version, kept with the paper | `preprint.<ext>` |
| `supplement` | Supplementary file or data file of a paper | `supplements/<name>` |
| `landing-page`, `abstract` | A page or record about the paper, not its text | `landing-page.<ext>`, `abstract.<ext>` |
| `metadata` | A machine record about the work | `metadata/<name>` |
| `file` | A file of a repository or page | `files/<path>` |
| `other` | Anything else held for a paper | `other/<name>` |
| `unidentified` | A file whose work is unknown | `object.<ext>` |

A second file that would take a used name gets `-2`, `-3` before its extension.

| Id | Rule | Enforced by |
| --- | --- | --- |
| A8 | A file MUST have a role from this list, and no two files of a work the same name. | `kb/pipeline/spec/formats.py::Role`, `kb/archive/tests/test_archive.py::test_file_names_by_role_and_unique` |
| A9 | A file filed from the inbox as an article MUST pass the byte check: a PDF at least 3 pages and 300 words of text, XML or HTML at least 1,500 words. One that fails is filed as `landing-page` or `other`. | `kb/archive/tests/test_archive.py::test_ingest_files_uploads_and_unindexed_objects` |
| A10 | A reader MUST decide a file's type from its bytes, then its name. The recorded media type is what the host said and is often wrong. | `kb/pipeline/structure/read.py::kind_of`, `kb/pipeline/tests/test_structure.py::test_archive_members_are_read_and_addressed_through_the_archive` |
| A33 | A file held under the wrong role MUST be corrected, not replaced: a new version gives it the role it has, and its bytes, sha256 and stored path stay. A correction comes only from a list in this repository (`maintenance/roles-<date>/`: work id, sha256, new role, reason). The list is approved by the review of its pull request and does not need Tim, because no bytes change and the old role is kept. A file MAY gain an article role only when its bytes pass the byte check of A9 (reason `passes-the-byte-check`). A file MAY lose an article role only for one of: `not-the-papers-text`, `no-body`, `sign-in-or-consent-page`, `landing-page`, or as the paper's preprint (`preprint-of-the-paper`): a file whose text is the preprint, which has its own DOI, takes the role `preprint` and stays in the paper's work, since one paper is one work. That reason and that role go together, the file MUST record the preprint's DOI in `rw:doiSeen`, and the build MUST refuse the row when neither the metadata nor the file's own text gives a preprint's DOI other than the work's (a DOI of a preprint server, by the prefixes in `kb/works/article_scan.py::PREPRINT_PREFIXES`). No other change of role is a correction. A packed file and a member keep their role. | `kb/archive/tests/test_archive.py::test_a_correction_that_is_not_allowed_stops_the_list`, `kb/archive/tests/test_archive.py::test_a_preprint_held_as_the_article_takes_the_role_preprint_on_the_doi_it_prints`, `kb/archive/roles.py::refuse` |
| A34 | A corrected file MUST keep the first role it had in `rw:roleWas` and the reason in `rw:roleChangedBecause`, both or neither, and `role_was` in `files.jsonl`. A file corrected to an article role that was recorded as `text/plain` MUST take that format's media type (`application/xml`, `text/html`, `application/pdf`) in the same version, since its bytes passed that format's check; no other correction changes the recorded media type, and the bytes, sha256 and stored path stay as rule A33 says. A later build MUST keep the corrected role whatever a source record says, until a correction back to the first role undoes it. Every build MUST count what the byte check said of the files held as articles (`article_checks` in `index/report.json`), and a scan of their bytes MUST run every week. | `kb/archive/tests/test_archive.py::test_a_role_is_corrected_from_an_approved_list_and_keeps_what_it_was`, `kb/pipeline/spec/formats.py::a_correction_is_whole`, `kb/archive/tests/test_archive.py::test_a_file_corrected_to_an_article_role_takes_that_format_when_it_was_recorded_as_plain_text`, `.github/workflows/archive-article-scan.yml::schedule` |

### 4.3 Metadata

Each version holds `ro-crate-metadata.json`, an [RO-Crate 1.2](https://www.researchobject.org/ro-crate/specification/1.2/)
document: the descriptor, the root entity `./` for the work, and one `File` entity per file. Schemas:
[crate-work](schemas/crate-work.schema.json), [crate-file](schemas/crate-file.schema.json). `rw:` is
`https://rewire.it/ns/archive#`.

| Entity | Required | Written when known |
| --- | --- | --- |
| Work | `@id`, `@type`, `identifier`, `name`, `description`, `datePublished`, `rw:datePublishedFrom`, `license`, `hasPart`, `rw:kind`, `rw:flags`, `rw:sourceRecords` | `codeRepository`, `rw:codeRepositories`, `rw:describedFrom` (section 4.7), `rw:withdrawn` (section 4.8), `rw:mergedFrom` (section 4.9) |
| File | `@id`, `@type`, `name`, `sha256`, `encodingFormat`, `contentSize`, `rw:role`, `rw:copies`, `rw:sourceIds` | `contentUrl`, `sdDatePublished`, `license`, `rw:licenceStatement`, `rw:licenceEvidence`, `rw:identifiedBy`, `rw:doiSeen`, `rw:checkVerdict`, `rw:checkWords`, `rw:packedKind`, `rw:notUnpacked`, `rw:unpackedFrom`, `rw:member` (section 4.6), `rw:roleWas`, `rw:roleChangedBecause` (rule A34), `rw:secondCopy` (rule A37), `rw:defaultBecause` (rule A40) |
| Source record, code repository, licence | `@id`, `@type`, `name` | What the record or licence says about itself; `rw:relation` on a repository |
| Merged work (section 4.9) | `@id` (`#merged-<work id>`), `@type` `CreativeWork`, `name`, `identifier`, `rw:mergedBecause`, `rw:mergedAt`, `rw:versions`, `rw:files` | |
| Withdrawn file (section 4.8) | `@id` (`#withdrawn-<sha256>`), `@type` `CreativeWork`, `name`, `sha256`, `contentSize`, `rw:withdrawnBecause`, `rw:withdrawnAt` | `encodingFormat`, `contentUrl`, `sdDatePublished`, `rw:role`, `rw:sourceIds`, `rw:licenceStatement`, `rw:packedKind`, `rw:commit`, `rw:members` |

RO-Crate requires a `datePublished` and a `license` on the root, and we often know neither. The
document says so and does not guess:

- `rw:datePublishedFrom` is `work` when `datePublished` is the work's own year. It is `retrieval` when
  the year is not known and the date is the day the first file was fetched. A reader MUST NOT take a
  `retrieval` date as the date of the paper.
- `license` on the root is a link only when every file has the same licence. Otherwise it is a
  sentence saying that no licence is recorded, or that the files differ.

Versions written before 22 December 2026 nest source records, repositories and check results, and
carry `rw:tier` and `rw:visibility`. They are never changed. Only a work's current version follows this section.

| Flag | Meaning |
| --- | --- |
| `no-full-text` | A paper with no article file |
| `landing-page-stored` | A landing page is among its files |
| `licence-missing` | At least one file has no licence recorded |
| `single-copy` | At least one file has one recorded copy |
| `source-record-without-file` | A source record of the work has no stored file |
| `origin-unknown` | Nobody knows where the file came from |

| Id | Rule | Enforced by |
| --- | --- | --- |
| A11 | Every file MUST be described by one `File` entity, and `hasPart` MUST list exactly those. | `kb/pipeline/spec/formats.py::check_crate`, `.github/workflows/archive-build.yml::kb.pipeline.spec crates` |
| A12 | The licence MUST be kept word for word in `rw:licenceStatement`. `license` holds a URL only when the statement names one licence plainly. | `kb/archive/tests/test_archive.py::test_licence_url` |
| A13 | The document MUST meet every MUST of RO-Crate 1.2, among them a `description`, `datePublished` and `license` on the root, and no nested entities. | `kb/pipeline/spec/formats.py::check_crate` on every work, and the published validator: `kb/pipeline/tests/test_spec.py::test_the_metadata_conforms_to_ro_crate`, `.github/workflows/archive-build.yml::kb.pipeline.spec conform` |
| A14 | `rw:tier` and `rw:visibility` MUST NOT be written. They are left over from the public/private split dropped on 2026-12-17. | `kb/pipeline/spec/formats.py::DROPPED`, `kb/pipeline/tests/test_spec.py::test_metadata_that_is_not_flat_and_complete_is_named` |
| A18 | Metadata read back from the archive and written again MUST be the same document, so a build adds a version only when something changed. | `kb/archive/tests/test_archive.py::test_metadata_of_the_old_form_is_read_and_rewritten_once` |

### 4.4 Intake

Nothing reaches the archive except through `inbox/<yyyy-mm-dd>/<upload-id>/`: the files as downloaded,
then `upload.json` ([schema](schemas/upload.schema.json)), written last to mark the upload complete.

| Field | Required | Meaning |
| --- | --- | --- |
| `work_id` | When known | Section 3.1. Without it, the DOI in an article file is used |
| `title`, `requested_by`, `notify_url` | No | Who asked and where to answer |
| `files[]` | Yes, may be empty | `name`, and when known `url`, `retrieved_at`, `role_hint`, `licence`, `licence_evidence` |
| `code_repositories[]` | No | `url` and `relation` (`own` or `mentioned`), section 4.5 |

| Id | Rule | Enforced by |
| --- | --- | --- |
| A15 | An uploader MUST write `upload.json` last and to the schema. | `kb/pipeline/tests/test_spec.py::test_the_archival_agent_writes_uploads_to_the_schema`, `kb/archive_agent/agent.py::upload.json` |
| A16 | Ingest MUST answer every upload with an `ingest-report.json`, `filed` or `refused` with the reason. One bad upload MUST NOT stop the others. | `kb/archive/tests/test_archive.py::test_a_malformed_upload_is_refused_and_the_others_are_filed` |
| A17 | An upload MUST NOT be deleted, and one that has a report MUST NOT be read again. | `kb/archive/tests/test_archive.py::test_ingest_files_uploads_and_unindexed_objects` |

### 4.5 Code

A paper's results are often computed by code in a repository, and a reader of the paper needs to find
it. The archive records where that code is. It does not copy the code from the host, because the code is
better read there, at a commit (Tim, 23 December 2026).

Each repository found for a work is an entity in the work's metadata, linked from the root:

| Where | Holds |
| --- | --- |
| `rw:codeRepositories` on the work | Every repository found for it, each a link to its entity |
| `codeRepository` on the work | The URLs of the work's own repositories |
| Repository entity | `@id` and `url` (the repository's address), `@type` `CreativeWork`, `name`, and `rw:relation`: `own` when the work's authors wrote it for this work, `mentioned` when the work only points to it |
| `code_repositories[]` in `upload.json` and in `index/works.jsonl` | The same list as `url` and `relation` |

What is not copied is program source fetched from a code host: a file whose address is on GitHub, GitLab,
Bitbucket or Codeberg and whose name ends in one of the extensions in `kb/archive/program_source.py`
(`.py`, `.ipynb`, `.R`, `.sh` and the like). Code that came with the paper, in a supplement or a data
deposit, is archived like any other file. So is a README, a configuration file or a table of results from
a repository.

A stage that needs the code reads it at the link when it runs, and writes down what it read. The archive
copied code from GitHub before this rule (in `github:` works, which records cite as sources). Those
copies are withdrawn (section 4.8): each work keeps the file's sha256, its address and the commit it was
read at, and no more are added.

| Id | Rule | Enforced by |
| --- | --- | --- |
| A19 | Every code repository found for a work MUST be recorded in the work's metadata and in its line of `index/works.jsonl`, as a link with its relation. | `kb/archive/tests/test_archive.py::test_code_repositories_ride_along_without_new_versions`, `kb/archive/tests/test_archive.py::test_code_is_linked_and_not_copied_from_a_code_host`, `kb/pipeline/spec/formats.py::IndexWork` |
| A20 | The archive MUST NOT copy program source from a code host. Ingest refuses such a file in an upload and says why in its report; a build leaves out one that reaches it another way and lists it under `program_source_refused` in `index/report.json`. Code in a paper's supplement MAY be archived. | `kb/archive/tests/test_archive.py::test_code_is_linked_and_not_copied_from_a_code_host` |
| A21 | A stage that reads code at a link MUST record the repository and the commit it read in its output, and MUST NOT store the code in the bucket or in git. | `kb/extractor/tests/test_run.py::test_result_files_of_the_papers_own_repository_are_extracted_with_their_origin` |
| A22 | A reader MUST take a work's code links from the index or the metadata. It MUST NOT search the work's files for them. | Gap G13 |

### 4.6 Packed files

A supplement often arrives as a zip, a gzip or a tar. It is stored as fetched (A2), and what it holds
is then filed beside it, so that the index names every file a reader can open and no reader has to
unpack anything (Tim, 23 December 2026). `kb/archive/unpack.py` does this in every build.

A packed file is a zip, gzip, tar, bzip2, xz, 7z, rar or zstd file, told from its bytes. A spreadsheet,
a Word file or another document in a zip container is not packed. Each file inside a packed file, at
any depth, is a member. Its path is the path inside the packed file; a member of a packed member has
the path `<packed member>!/<path inside it>`; a compressed tar counts as one packed file.

| Where | Holds |
| --- | --- |
| `rw:packedKind` on a File, `packed_kind` in `files.jsonl` | The kind of packed file. The metadata also says `none` for a file that was looked at and is not packed, so it is fetched once |
| `rw:unpackedFrom` and `rw:member` on a File, `unpacked_from` (`sha256`, `member`) in `files.jsonl` | For a member: the packed file of the same work it came out of, and its path there |
| `rw:notUnpacked` on a File, `not_unpacked` in `files.jsonl` | For a packed file whose members are not filed: why |

A member is filed under its packed file's role (`other` when that role fixes a name), in a folder named
after the packed file: `supplements/supplementaryFiles.zip` gives `supplements/supplementaryFiles/<path>`.
It takes the packed file's licence, source ids and retrieval date, and has no `origin` of its own.
Empty members and operating system litter (`__MACOSX/`, `.DS_Store`, `Thumbs.db`) are not filed.

| Id | Rule | Enforced by |
| --- | --- | --- |
| A23 | Every member of a packed file MUST be filed as a file of the same work, with `unpacked_from` naming the packed file and the member's path. A member whose bytes the work already holds is not filed twice. | `kb/archive/tests/test_archive.py::test_packed_files_are_unpacked_into_their_work_and_kept`, `kb/archive/tests/test_archive.py::test_members_are_read_through_every_layer` |
| A24 | A packed file MUST be left packed, with the reason in `not_unpacked` and in `left_packed` of `index/report.json`, when it holds over 5,000 members, a member over 200 MiB, over 2 GiB in all, packed files nested deeper than 5, when it cannot be read, or when it is a code host's packed copy of a repository (A20). A file its authors attached to a release is unpacked like any download. | `kb/archive/tests/test_archive.py::test_the_limits_leave_a_file_packed`, `kb/archive/tests/test_archive.py::test_what_is_left_packed_says_why` |
| A25 | The packed file MUST stay in the work under its name (A3, A4) until it is withdrawn (section 4.8), and whether a file is packed MUST be decided from its bytes. | `kb/archive/tests/test_archive.py::test_packed_files_are_unpacked_into_their_work_and_kept`, `kb/archive/tests/test_archive.py::test_a_packed_file_is_told_from_its_bytes` |
| A26 | A place has one address. A member the source store reads inside its zip is cited as the zip's sha256 and the member path (section 7), and the store MUST NOT read its unpacked copy as well. A member the store cannot read in place (out of a gzip or a tar, inside a packed member, or over the store's member limit) is cited by its own sha256, and so is every member once its packed file is withdrawn (A31). | `kb/pipeline/tests/test_stage_structure.py::test_a_member_of_a_zip_has_one_address_the_zip_and_its_path` |

A reader that lists a work's files sees a packed file and its members. It reads the members, and cites
each as A26 says; it does not open the packed file as well.

### 4.7 Title, year and flags

A work's title and year first come from the source record that led to it. That record often describes
the stored file ("arXiv 2502.09571v2 full text, text layer") and often gives no year. A paper states
both itself, so `kb/archive/describe.py` reads them in every build for each paper it has not read yet:

| Read from | Title | Year |
| --- | --- | --- |
| JATS XML, before the body | `article-title` | The earliest `pub-date` |
| HTML, before the body | `citation_title`, `dc.title` | The earliest of `citation_publication_date`, `citation_online_date`, `citation_date`, `dc.date` |
| The work id | | An arXiv id from 2007 (`arxiv:2502.09571` is 2025) and a bioRxiv or medRxiv DOI that carries its date |

Markup is the paper's own unless it gives itself the id of another work of the same kind (a DOI for a
`doi:` work, and so on). Markup filed with role `other` must also name the work's id. Markup that is
another work's is not used, and the build's summary lists it.

`rw:describedFrom` on the work says where they were read: `article`, `identifier` (the year only), or
`none` when the paper was read and states neither. A work without it has the source record's title and year.

| Id | Rule | Enforced by |
| --- | --- | --- |
| A27 | A title or year a paper's own article states MUST replace the source record's, a year from the work id MUST fill a missing year only, and `rw:describedFrom` MUST say which was used. A later build MUST keep them. Markup that names another work MUST NOT be used. | `kb/archive/tests/test_archive.py::test_papers_are_described_once_from_what_they_state`, `kb/archive/tests/test_archive.py::test_a_title_and_year_are_read_from_the_article_and_the_identifier` |
| A28 | A paper has a full text when it holds a file of role `article-pdf`, `article-xml` or `article-html`; a `preprint` or `other` file does not count. The flags `no-full-text`, `landing-page-stored`, `licence-missing` and `single-copy` MUST be set from the work's files in every build, so that none outlives its cause. | `kb/archive/tests/test_archive.py::test_flags_that_follow_from_the_files_are_set_again` |

### 4.8 Withdrawal

The archive is not the place for two kinds of file, and removes them once nothing is lost by it (Tim,
23 December 2026):

| Reason | What goes | Only when |
| --- | --- | --- |
| `unpacked` | A packed file | Every member is a file of the same work. The packed file is opened again and each member's sha256 compared with a file the work holds |
| `code-host-source` | Program source copied from a code host (section 4.5) | The commit it was read at is in its address or in a source record of the work |
| `code-host-snapshot` | A code host's packed copy of a repository | The same |

A packed file that was left packed (A24) stays: nothing would replace it.

`kb/archive/withdraw.py` does it in two steps, inside a build. `plan` checks every candidate and prints
the list. It records as withdrawn only the files named in a list Tim approved, which is committed under
`maintenance/` and passed to the build as `withdraw`. The build then writes a version without those
files, and the index stops listing them. `purge` runs after that build has uploaded and the whole
archive has been downloaded and validated again. It checks each packed file once more against the
bucket's own bytes, rewrites every inventory of the object without the file, and only then are the
bytes deleted. This is the one time a stored version changes: the object would not be valid OCFL with
an inventory that lists a missing file. Each inventory as it was is kept under the object's
`logs/withdrawal-<date>/` (`root.inventory.json`, `v1.inventory.json`, and so on), beside
`withdrawn.json`, which lists what was removed.

The work keeps a record of each withdrawn file: an entity `#withdrawn-<sha256>` in its metadata, linked
from `rw:withdrawn`, and a line of `index/withdrawn.jsonl`. It holds the file's sha256, size, name,
type, role, address, source ids, licence and retrieval date, why and when it went, the commit for code,
and for a packed file `members`: the sha256 of each member by its path (in the metadata, `rw:members`,
each `<sha256> <path>`). A member keeps `unpacked_from`, which now names a withdrawn file.

An address written while a zip was held names the zip and a member path. It stays valid:
`kb.pipeline.structure.read.current` follows it through `members` to the member's own file, where the
same position prints the same text. An address written after the withdrawal names the member's file.

The legacy copy of a withdrawn file in the flat `<sha256>.gz` store is not touched by this, and is not
filed again. It is the way back until Tim agrees to delete the flat store.

| Id | Rule | Enforced by |
| --- | --- | --- |
| A29 | A file MUST NOT be withdrawn unless it is one of the three kinds above, its check passed in the same build, and a list Tim approved names it with its work. | `kb/archive/tests/test_archive.py::test_a_withdrawal_is_planned_from_the_bytes_and_only_for_approved_files` |
| A30 | A work MUST keep the record above of every file withdrawn from it, in its metadata and in `index/withdrawn.jsonl`. A later build MUST NOT file a withdrawn file in that work again, and MUST NOT give its name to another file. | `kb/archive/tests/test_archive.py::test_a_withdrawn_file_leaves_the_work_and_its_record_stays`, `kb/pipeline/spec/formats.py::IndexWithdrawn` |
| A31 | An address that names a withdrawn packed file and a member MUST still lead to the member's bytes, through `members`. A reader MUST follow it with `read.current` before it fetches the file. | `kb/pipeline/tests/test_stage_structure.py::test_an_address_into_a_withdrawn_zip_leads_to_the_member_file` |
| A32 | Bytes MUST be deleted only after the version without them is uploaded and validated, the check has passed again on the bucket's bytes, and the inventories are rewritten with the old ones kept in `logs/`. The archive MUST be valid OCFL before and after. | `kb/archive/tests/test_archive.py::test_the_bytes_of_a_withdrawn_file_go_and_the_inventories_say_what_was_there`, `.github/workflows/archive-build.yml::Remove the bytes of withdrawn files` |

### 4.9 Merged works

A paper filed under two ids, and an unidentified work whose file is a copy of a file a paper
already holds, are one work filed twice. The two are merged: one work stays and holds every file of
both, the other goes, and its id leads to the work that stays. `kb/archive/merge_works.py` does it.

| Reason | What is merged | Which stays |
| --- | --- | --- |
| `same-paper` | Two paper works for one paper | The `doi:` work, else the `arxiv:` work |
| `copy-of-a-file` | A work whose every file the other work already holds, byte for byte | The work that is identified |

The work that stays records each work merged into it: its id, the reason, the date, the versions it
had and the sha256 of every file it held (`rw:mergedFrom` in its metadata, a line in
`index/merged.jsonl`, the id in `also_known_as` on its line of `works.jsonl`). The going object's
inventories and the metadata of each of its versions are kept under the staying object's
`logs/merged-<date>/<folder>/`, with `merged.json` listing its content files.

The staying work keeps its title, its roles and its file names. A file both works held keeps one
entry, with the source records and copies of both. A file that arrives takes the next free name.

| Id | Rule | Enforced by |
| --- | --- | --- |
| A35 | A work MUST be merged only from a list in this repository that Tim approved (`maintenance/merges-<date>/`: the work that goes, the work that stays, the reason). A merge MUST be refused when the works are not both held, when the reason does not fit them, when it would take a file from the work that stays, or when the work that goes still holds a file the staying work withdrew (that file is withdrawn first, section 4.8). | `kb/archive/tests/test_archive.py::test_a_merge_that_would_lose_a_file_is_refused_and_nothing_is_deleted`, `kb/archive/merge_works.py::refuse` |
| A36 | The id of a merged work MUST lead to the work that stays in every later build: a list, a source record or an upload that names it is filed into the staying work, and the merged work MUST NOT be filed again. A reader MUST follow a work id through `index/merged.jsonl`. | `kb/archive/tests/test_archive.py::test_a_work_filed_twice_is_merged_and_its_id_leads_to_the_work_that_stays`, `kb/pipeline/spec/formats.py::IndexMerged` |
| A37 | In any work, merged or not, of several current files of one full-text role (`article-pdf`, `article-xml`, `article-html`) exactly one MUST be without `second_copy` (`rw:secondCopy`), and a single file of such a role MUST be without it. Unless rule A40 names it, the one is chosen in this order: when the addresses the files were fetched from (`contentUrl`) name versions of the paper (`v2` at the end of an arXiv id, or of a bioRxiv or medRxiv DOI), the file of the latest version. A file whose address names no version, fetched from a preprint server (`kb/archive/migrate.py::PREPRINT_HOSTS`), is the server's newest text on the day it was fetched, so it counts as just later than the versions fetched before it and older than those fetched after. One from any other host, such as a publisher's copy filed in a preprint's work, is no version of the preprint and counts as older than every version, whatever its date; then the file the work held first, by version; within one version, a file fetched from the publisher before a repository's copy such as PubMed Central's; then the file fetched first, by its recorded fetch date (`sdDatePublished`); then, for equal or missing dates, the smaller sha256. The mark is set again in every build, so withdrawing the unmarked file or correcting its role moves it in the same version. It means only "not the default": a marked file keeps its role, bytes and address. A paper's later version on a preprint server is a file of the same work (section 3.1 drops the version from the id), and the published article of a preprint is a role correction (rule A33) or another work; neither is a fault, and the build lists in `report.json` (`texts_apart`) each work where two counted texts of one role differ by more than a fifth in words, for a look. | `kb/archive/tests/test_archive.py::test_the_latest_version_an_address_names_is_the_default_ahead_of_the_file_held_first`, `kb/archive/tests/test_archive.py::test_a_work_with_several_files_of_one_full_text_role_has_exactly_one_default`, `kb/pipeline/tests/test_spec.py::test_a_work_with_two_default_files_of_one_full_text_role_or_none_is_named` |
| A39 | A reader that wants a work's article MUST skip a file marked `second_copy` when the work holds another file of that role. | `kb/pipeline/tests/test_works.py::test_a_second_copy_of_a_full_text_is_left_out` |
| A40 | The default file of a full-text role MUST be set by hand only from a list in this repository (`maintenance/defaults-<date>/`: work id, role, sha256, reason), approved by the review of its pull request; it does not need Tim, because nothing is deleted. The reason is one of `fuller-text`, `later-version`, `damaged-file`. A row MUST be refused when the file is not a current file of that role in that work. The file records the reason (`rw:defaultBecause`, `default_because` in `index/files.jsonl`), so a reader can tell a listed default from an ordered one, and it stays the default in later builds until another list names a different file of that role, or it is withdrawn or loses the role; the order of A37 then applies again. | `kb/archive/tests/test_archive.py::test_a_default_named_by_an_approved_list_outranks_the_order_until_the_file_goes`, `kb/archive/defaults.py::refuse` |
| A38 | A merged work's folder MUST be deleted only after the staying work's new version is uploaded and the whole archive validated, and after a check on the bucket's bytes that the staying object's head version holds every content file of the going object with the same sha256. The log MUST be uploaded before the first delete, every deleted key MUST be under the going object's folder, and the archive MUST be valid OCFL after. Run again, the same merge finishes what an earlier run left. | `kb/archive/tests/test_archive.py::test_a_merge_that_would_lose_a_file_is_refused_and_nothing_is_deleted`, `.github/workflows/archive-build.yml::Remove the folders of merged works` |

## 5. Layer 2: the bucket index

`index/` says what the archive holds. It is rebuilt in full by every build and never edited.

| File | One line per | Schema |
| --- | --- | --- |
| `works.jsonl` | Work: `work_id`, `kind`, `title`, `year`, `path`, `head`, `metadata`, `files`, `roles`, `licences`, `flags`, `code_repositories` (links only, as in the work metadata) when the work has any, and `also_known_as` (the ids of works merged into it, section 4.9) | [index-work](schemas/index-work.schema.json) |
| `files.jsonl` | File of a work: `sha256`, `work_id`, `name`, `path`, `role`, `media_type`, `bytes`, `origin`, `licence`, and for a packed file or a member `packed_kind`, `not_unpacked`, `unpacked_from` (section 4.6), and for a file whose role was corrected `role_was` (rule A34), and `second_copy` on a file that is not its work's default of a full-text role (rule A37), and `default_because` on a default named by an approved list (rule A40) | [index-file](schemas/index-file.schema.json) |
| `withdrawn.jsonl` | File a work held and no longer holds (section 4.8), with `members` for a packed file | [index-withdrawn](schemas/index-withdrawn.schema.json) |
| `merged.jsonl` | Work that was merged into another (section 4.9): `work_id`, `into`, `reason`, `merged_at`, `versions`, `files` | [index-merged](schemas/index-merged.schema.json) |
| `unindexed.jsonl` | Stored object that no work describes. It SHOULD be empty | |
| `report.json` | Counts and what the last build did | |

`path` is a bucket key. A file held by two works has a line for each.

| Id | Rule | Enforced by |
| --- | --- | --- |
| I1 | `works.jsonl`, `files.jsonl`, `withdrawn.jsonl` and `merged.jsonl` MUST follow their schemas, agree with each other, and list only paths that exist. | `kb/pipeline/spec/formats.py::check_index`, `.github/workflows/archive-build.yml::indexed files present in the bucket` |
| I2 | A reader MUST find files through `files.jsonl`. It MUST NOT list bucket folders. | Gap G10 |
| I4 | A reader MUST take what a file is from `role`. It MUST NOT take it from the file's name or path: a corrected file (rule A33) keeps its stored path, so a path can end in `article.html` under a file that is a landing page. | `kb/tests/test_archive_rules.py::test_no_reader_takes_a_role_from_a_file_name` |
| I3 | The flat `<sha256>.gz` store, `data/archive/objects/` and `works/` are legacy. New code MUST NOT read them. | `kb/tests/test_archive_rules.py::test_no_new_code_reads_the_legacy_stores` |

## 6. Layer 2: the source store

The source store holds what each source prints, in one format whatever the file type. There is one folder
per work and parser version:

```text
derived/structure/<parser version>/<derived file name>/
  document.json       the contract
  index.sqlite        the same content, for search
```

### 6.1 `document.json`

Schema: [document.schema.json](../../kb/pipeline/structure/document.schema.json), generated from
`kb/pipeline/structure/model.py`.

| Object | Fields |
| --- | --- |
| Document | `schema_version`, `work_id`, `parser` (`name`, `version`), `files`, `tables`, `passages`, `unread` |
| File | `sha256`, `role`, `name` |
| Table | `id`, `label`, `caption`, `footnotes`, `rows`, `cols`, `cells`, `address`, `read_by` |
| Cell | `row`, `col` (from 1), `row_span`, `col_span`, `header`, `text`, `address` |
| Passage | `id`, `section`, `text`, `address` |

- `text` is what the file prints, with runs of white space made one space. Numbers are not rounded,
  converted or given a sign or unit. For a spreadsheet it is the stored cell value, which can hold more
  digits than Excel displays.
- An empty cell is left out. A spanning cell is written once, at its top left.
- `read_by` is `markup` when the file itself marks the grid. For a PDF it names the reader that proposed it.
- `id` (`t3`, `p17`) is unique in one document only and changes with the parser. It is never cited.

| Id | Rule | Enforced by |
| --- | --- | --- |
| S1 | Every cell and passage MUST have an address that leads back to the same text in the archived file. A document with one that does not MUST NOT be stored. | `kb/pipeline/tests/test_structure.py::test_save_refuses_an_unfaithful_document_and_writes_a_searchable_one` |
| S2 | Every table MUST have an address that names a region of its file. Its `exact` is empty, because its content is checked cell by cell. | `kb/pipeline/tests/test_structure.py::test_check_follows_table_addresses_and_the_version_names_the_reader` |
| S3 | The store MUST NOT hold a system, metric, unit, direction or any other judgement, and MUST NOT have fields outside the schema. | `kb/pipeline/tests/test_structure.py::test_the_contract_has_no_room_for_judgements` |
| S4 | A file or archive member that was not read MUST be listed in `unread` with the reason. | `kb/pipeline/tests/test_structure.py::test_unreadable_file_is_reported_not_raised` |
| S5 | A model MAY propose a table's grid. Every stored character and its place MUST come from the file. A cell that cannot be found there is left out and counted in `unread`. | `kb/pipeline/tests/test_structure_pdf.py::test_cells_take_their_text_and_place_from_the_text_layer` |
| S6 | Two stores made by different code, or with a different table reader, MUST have different parser versions. The version is 12 hex digits of the sha256 of the package's code and the reader's name. | `kb/pipeline/structure/store.py::version`, `kb/pipeline/tests/test_structure.py::test_check_follows_table_addresses_and_the_version_names_the_reader` |
| S7 | A stage that writes the store from the archive MUST run before extraction, for every work with a full text or data files. | `kb/pipeline/tests/test_stages.py::test_stage_order_and_aliases`, `kb/pipeline/tests/test_stage_structure.py::test_markup_and_data_are_read_and_the_articles_pdf_is_left_to_its_markup` |
| S8 | The store MUST cover every way a source prints results: tables, prose, figures and scanned pages. | Gap G5 |

### 6.2 Reading a source

`kb.pipeline.structure.store.Index` is the only way a later step reads a source.

| Call | Gives |
| --- | --- |
| `find(query, k)` | Passages holding every word, best first |
| `tables(query)` | Tables whose label, caption or footnotes hold every word |
| `cells(table, text)` | A table's cells, or those printing `text` |
| `context(table, row, col)` | The caption, footnotes, headings above and row labels of one cell |

| Id | Rule | Enforced by |
| --- | --- | --- |
| S9 | Every hit from `find`, `cells` and `context` MUST carry the address to cite. | `kb/pipeline/tests/test_structure.py::test_context_gives_the_caption_headings_and_row_labels_of_a_cell` |
| S10 | Extraction, linking and metric steps, agents included, MUST read sources only through `Index` and MUST NOT open or parse a source file. | Gap G3 |

### 6.3 The corpus

The source store is the corpus: one document per work, each passage and cell with its address into the
archived file. There is no second copy of the text in another format. Everything computed over the text
(names, vectors, groups of names, relations, topics) is a pass over the corpus, and its output is stored.

A pass is one of two kinds. A per-work pass reads one work's document and writes one stage output
(section 8.1), so a new work costs one work of computing. A whole-corpus pass reads the stored per-work
outputs of every work and writes one output for the set:

```text
derived/corpus/<pass>/<version>/<input hash>/
  manifest.json       pass, version, each input (stage, version, work id, sha256), input hash, created_at
  ...                 the pass's files, each named in the manifest with its sha256 and bytes
derived/corpus/<pass>/current.json    the version and input hash to read
```

| Id | Rule | Enforced by |
| --- | --- | --- |
| C1 | The source store MUST be kept in the bucket for every work with a full text or data files, at the current parser version. Adding a work to the archive adds its document and changes no other work's. | Gap G17 |
| C2 | The corpus MUST be rebuildable whole from the archive by one command, and every per-work pass from the corpus by one command. | Gap G17. The store alone: `kb/pipeline/tests/test_structure.py::test_rule_the_store_depends_on_no_later_stage_and_calls_no_model` |
| C3 | When the archive gains a work, every per-work pass with no stored output for it at its current version MUST run, and then every whole-corpus pass. A pass MUST have a limit per work, and what the limit left out MUST be counted in its output. | Gap G17 |
| C4 | Every item a pass writes MUST name the passage, cell or table it rests on, by the id in the document named in the output's `inputs`, so that its address follows from the document. An item that reaches a record or the export MUST carry the address itself (L2). | Gap G18 |
| C5 | A whole-corpus output MUST be written whole under the hash of its inputs and MUST NOT be changed in place. Its manifest MUST list every input. The same inputs and code MUST give the same files; a judgement by a model or an agent is a stored input of its own, not part of the pass. | `kb/pipeline/tests/test_corpus_pass.py::test_rule_a_whole_corpus_output_is_written_under_its_inputs_and_never_changed`, `kb/pipeline/tests/test_corpus_pass.py::test_the_same_inputs_give_the_same_files`. No pass takes an agent's judgements yet (G18) |
| C6 | A file that holds the text of the corpus, a search database over all works included, is private (L3). Vectors of passages are private as well, because text can be recovered from them. | Gap G18 |

## 7. The address

An address names one place in one archived file. It points into the original, so it outlives any parser.

```text
address  = file [member] kind value exact
file     = 64 lower-case hex                      ; sha256 of the archived file
member   = path inside the file                   ; only when it is a zip archive
exact    = the text printed there                 ; white space collapsed
```

| `kind` | `value` | Standard | Use |
| --- | --- | --- | --- |
| `csv-cell` | `cell=<row>,<column>`: from 1, the header row counted | RFC 7111 | CSV, TSV |
| `csv-cell`, a table | `cell=<top>,<left>-<bottom>,<right>` | RFC 7111 | The region a CSV table covers |
| `sheet-cell` | `'<sheet name>'!<column letters><row>`: the name always in single quotes | A1 notation, ECMA-376 | xlsx |
| `xpath` | XPath 1.0 that selects exactly one element | W3C XPathSelector | JATS XML, HTML |
| `text-line` | `line=<from>,<to>`: positions between lines, from 0, so line 17 is `line=16,17` | RFC 5147 | Text, Markdown |
| `pdf-rect` | `page=<n>&viewrect=<left>,<top>,<width>,<height>`: page from 1, points from the top left | RFC 8118 | PDF |

An example, with a made-up file hash:

```json
{
  "file": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "member": "documentation/SCIENTIFIC_METHODS.md",
  "kind": "text-line",
  "value": "line=16,17",
  "exact": "Union required one caller, majority two callers"
}
```

The published form is a [W3C Web Annotation](https://www.w3.org/TR/annotation-model/) target: `source` is
`urn:sha256:<file>`, with `!/<member>` for a member; `selector` is the position above, refined by a
`TextQuoteSelector` holding `exact`.

| Id | Rule | Enforced by |
| --- | --- | --- |
| D1 | An address MUST carry both the position and the printed text. When they disagree the address is broken. | `kb/pipeline/tests/test_structure.py::test_check_names_every_address_that_does_not_lead_back` |
| D2 | A kind of address MUST NOT be added without a published standard and a resolver. | `kb/pipeline/tests/test_structure.py::test_rule_every_kind_of_address_has_a_resolver_and_a_standard` |
| D3 | A value MUST match the form above for its kind, and one that leads nowhere MUST be refused. | `kb/pipeline/tests/test_structure.py::test_resolve_refuses`, `kb/pipeline/tests/test_spec.py::test_the_address_examples_match_the_resolver` |
| D4 | A published address MUST be the Web Annotation form. | `kb/pipeline/tests/test_structure.py::test_address_as_a_web_annotation_target` |

## 8. Layer 3: from printed cells to records

### 8.1 Stage outputs

Each stage writes one envelope per work at `derived/<folder>/<version>/<derived file name>.json`, beside
`_version.json` (what made this version, written once) and `_index.jsonl` (one line per envelope,
appended). Schemas: [envelope](schemas/stage-envelope.schema.json) and one per payload.

| Envelope field | Meaning |
| --- | --- |
| `stage`, `version`, `contract` | Who wrote it, with which code, to which payload schema (12 hex each for the last two) |
| `work_id` | The work |
| `inputs[]`, `input_sha256` | Each output it read (stage, version, sha256) and one hash over them |
| `status`, `reason` | `ok`, `stub`, `skipped` or `error`, and why |
| `cost_usd`, `created_at` | What it cost and when |
| `payload`, `eval` | The output, and its score on this work |

| Id | Rule | Enforced by |
| --- | --- | --- |
| P1 | A stage MUST validate its payload when writing and its inputs when reading. | `kb/pipeline/tests/test_runner.py::test_a_changed_contract_reruns_the_stage` |
| P2 | Changed code, settings, contract or inputs MUST give a new output. A stored output of another version MUST NOT be overwritten. The record store counts as an input of a stage that reads it: the link and records stages key their output by a hash of the store's entity files (`data/entities/*.jsonl`), so a corrected record reruns both. The stored evaluations and results they also read are not in that hash (gap G15). | `kb/pipeline/tests/test_runner.py::test_a_new_version_writes_a_new_folder`, `kb/pipeline/tests/test_runner.py::test_a_changed_upstream_output_reruns_the_stages_after_it`, `kb/pipeline/tests/test_runner.py::test_a_changed_entity_record_reruns_link_and_records` |
| P3 | A stage MUST read only the outputs it declares, the store and the record store. | `kb/pipeline/runner.py::needs` |
| P4 | Every stage MUST have an eval. It SHOULD cost nothing to run. | `kb/pipeline/stage.py::evaluate` |
| P5 | An error MUST be reported and MUST NOT be stored as an output. | `kb/pipeline/tests/test_runner.py::test_an_error_is_reported_not_stored` |
| P9 | A stage that reads the record store MUST key its output by every part of the store it reads. | Gap G15 |
| P10 | A rerun MUST replace what was published for a paper whole. Nothing is merged into an earlier export. | `kb/pipeline/tests/test_export.py::test_rule_every_row_says_where_it_came_from_and_a_new_export_replaces_the_old` |
| P15 | An output that is not JSON (vectors, a database) MUST be a file beside its envelope, `<derived file name>.<name>.<ext>`, in a standard format (`.npy`, `.parquet`, `.sqlite`). The envelope's payload MUST name each such file with its `sha256`, `bytes`, format and, for vectors, the model with its revision, the dimension, the number type and what each row is, by passage or cell id in the order of the rows. A reader MUST check the hash, and MUST NOT read such a file without its envelope. | `kb/pipeline/tests/test_embeddings.py::test_rule_a_vector_file_is_named_in_the_payload_and_read_only_with_its_hash`, `kb/pipeline/tests/test_embeddings.py::test_rule_the_runner_writes_the_file_beside_its_envelope` |
| P19 | The archive's index, the corpus and the derived data MUST be read through one API (`kb/pipeline/api.py`): operations with typed parameters that return plain data. The MCP tools and the HTTP paths under `/api` MUST be those operations one for one, with the same names, parameters and descriptions, and MUST add none of their own. The operations over the archive read `index/` only, follow a merged work id to the work that stays (rule A36), and may be served to anyone; an operation that returns what archived files print is offered on this machine only (rules L3 and P13). | `kb/pipeline/tests/test_api.py::test_rule_the_api_is_the_one_way_in_and_mcp_and_http_add_nothing`, `kb/pipeline/tests/test_api.py::test_rule_a_work_id_is_followed_through_the_merged_list`, `kb/pipeline/tests/test_api.py::test_rule_what_archived_files_print_is_not_offered_to_other_machines` |

### 8.1.1 Reading stage outputs

`uv run pipeline serve --root <root>` serves every stored stage output and the source store over the
Model Context Protocol (`kb/pipeline/serve.py`), read-only. An agent or a program that wants derived
data asks this server; it does not open files under `derived/`. Extracted data may be served to
anyone (Tim, 24 December 2026). The text of archived files stays private (rule L3).

The rows a run given `--schema` wrote (stage `rows`) are served with the rest: the `rows` tool lists each
schema's tables and returns a table's rows across papers, and `pipeline export` writes them to its `row`
table, one stored output for each schema a paper was filled against.

The server is three layers (rule P19). The API (`kb/pipeline/api.py`) is a set of read operations over
the archive's index (`archive_overview`, `archive_works`, `archive_work`, `archive_files`; start the
server with `--index <folder>`), the corpus (the `source_` operations) and the derived data (the rest).
HTTP serves each at `GET /api/<operation>?<parameter>=<value>` and lists them at `GET /api`. MCP offers
each as a tool of the same name. An agent uses the tools; a program may use either.

Four of its tools read all papers at once, from the stored mentions (`kb/pipeline/corpus_db.py`):
`corpus_names` lists the names counted over every paper, with or without a record; `corpus_name` gives
one name's spellings, long forms, papers, records and the names and records spelled nearly the same;
`corpus_together` gives the names printed in the same place as a name; `same_as` gives the other
printed names that are the same thing as a name, each with a score and what says so (a record that
holds both, a short form papers define, a second spelling, the same name written with a noun after
it), and an empty list for a name no paper prints.

| Id | Rule | Enforced by |
| --- | --- | --- |
| P12 | Every stage's stored output MUST be readable through `pipeline serve` (the source store on its own machine only, rule P13). The server takes its stages from the pipeline's own list, so a new stage is served when it is added. A record is returned as it is stored, with its `status`. | `kb/pipeline/tests/test_serve.py::test_rule_every_stage_of_the_pipeline_is_served`, `kb/pipeline/tests/test_serve.py::test_a_record_is_served_as_it_is_stored` |
| P13 | `pipeline serve` MUST NOT change anything under the root, and MUST read only the folders of the pipeline's stages under `derived/`: run reports, traces and any answer key a root holds are not served. The one thing it reads outside the root is the names the repository's public records hold (`data/entities`, `data/vocab/metric.ttl`), to say which counted names a record holds. On a host other machines can reach it MUST NOT serve the source store, which holds the text of archived files (rule L3); the rest of the stage outputs MAY be served to anyone, without their evals, which are scored against answer keys. | `kb/pipeline/tests/test_serve.py::test_rule_the_text_of_archived_files_is_served_on_this_machine_only`, `kb/pipeline/tests/test_serve.py::test_rule_only_stage_folders_are_read`, `kb/pipeline/tests/test_serve.py::test_the_server_offers_each_tool_read_only_and_reports_a_callers_mistake` |
| P14 | The extracted data is published as one SQLite file written by `pipeline export` (`kb/pipeline/export.py`), an asset of its own: the pinned release's database, its release id and the provenance lock MUST NOT change with it, and boards, use-case pages, comparisons and discrepancy checks MUST read only the pinned release. The file MUST be built from the named fields of each stage's output (`export.TABLES`), never by copying an envelope. It MUST NOT hold the source store, any text longer than 300 characters, an eval, a run report, a trace, a model answer, an answer key, or a work the bucket index does not list (a withdrawn work, or the data of an outside benchmark). A paper the root stores under an id that was merged away MUST be exported under the id that stays (rule A36), with the stored id in `paper.stored_as`; where the root holds outputs under both ids, each stage is taken from the staying id when it has an output there and from the merged id otherwise. Every row of a paper's table MUST carry its work id, stage, stage version and code head; the names counted over the exported papers (`corpus_name`, `corpus_holds`, `corpus_short`, the tables of `kb/pipeline/corpus_db.py`) MUST be counted over the exported works only and carry the code head, and each `mention` row carries the `key` that joins it to them; the names `pipeline curate` said denote one thing (`same_name`, from `derived/same-names/` of the root) MUST be only those an exported row of their schema prints; the archive's index is exported as it stands for every work it lists, read by the pipeline or not (`archive_work`, `archive_file`: the named fields of `index/works.jsonl` and `index/files.jsonl`, never a file); the file MUST say for each stage version it holds which commit, settings and contract made it (`made_by`), and a new export MUST replace the old one whole. A record is exported as it is stored, with its `status`. | `kb/pipeline/tests/test_export.py::test_rule_the_export_is_its_own_file_and_changes_nothing_else`, `kb/pipeline/tests/test_export.py::test_rule_only_named_fields_are_written_and_none_holds_the_papers_text`, `kb/pipeline/tests/test_export.py::test_rule_nothing_but_extracted_data_is_written`, `kb/pipeline/tests/test_export.py::test_rule_every_row_says_where_it_came_from_and_a_new_export_replaces_the_old`, `kb/pipeline/tests/test_export.py::test_rule_a_record_is_exported_as_stored_with_its_status`, `kb/pipeline/tests/test_export.py::test_the_names_counted_over_the_exported_papers_are_in_the_file`, `kb/pipeline/tests/test_export.py::test_a_paper_stored_under_a_merged_id_is_exported_under_the_id_that_stays`, `kb/pipeline/tests/test_export.py::test_the_names_said_to_be_one_thing_are_exported_for_the_rows_that_print_them`, `kb/pipeline/tests/test_export.py::test_the_archives_index_is_exported_for_every_work_it_lists`, `kb/pipeline/tests/test_export.py::test_the_receipt_says_what_made_each_stage_version`. The site's side (its pages are the same with and without the file) is checked in rewire-database when its endpoint reads the file |

### 8.1.2 A paper's tables

Each stage output has small table files beside its envelope, so that a question over many papers is one
query over many files (DuckDB reads them in place; no database is loaded first).

```text
derived/<folder>/<version>/<derived file name>.json              the envelope
derived/<folder>/<version>/<derived file name>.<table>.parquet   its payload as a table
derived/<folder>/<version>/_tables.jsonl                         one line per table file: file, rows,
                                                                 sha256, row hash, sha256 of its envelope
derived/corpus/current/<version>/<input hash>/current.parquet   for each work and stage, the version to read
derived/corpus/tables/<version>/<input hash>/<table>.parquet    every paper's rows of a table as one file
```

- The envelope stays the stored output of a stage. A table file is a copy of its payload in another shape,
  written with it or built from it later, and a stage never reads one.
- The tables and their columns are the list in `kb/pipeline/export.py` (`TABLES`): `value`, `link`, `fate`,
  `record`, `mention`, `reading`, `member`, `data`, `comparison` and `row`, each written beside the
  envelope of the stage whose payload it copies. Files are Parquet with zstd compression.
- Every row carries `work_id`, `stage`, `version` and `head`, which name the envelope it came from.
  `pred_id` joins `value`, `link` and `fate`. A value's `address` is the address of section 7, so a row
  leads back to the place in the archived file.
- The source store's passages and cells, and the vectors of passages, are tables too, beside the
  outputs of the structure and embedding stages. Vectors stay in the `.npy` file of rule P15, with a
  table that says which passage each row is.
- `current` is a whole-corpus pass like any other (section 6.3): its inputs are every stage's
  `_index.jsonl`, its output is one table, `current.parquet`, with a row for each work and stage
  (`work_id`, `stage`, `version`, the envelope's file and sha256) naming the newest stored output, and
  `derived/corpus/current/current.json` points at the copy to read, as for every pass. The table builder
  writes it, after it has written the table files of a run. A query over papers reads the versions it
  names, never every version a folder holds.
- A paper's files are what is written; a question over all papers reads one file for each table. The
  whole-corpus pass `tables` (section 6.3) holds them: `<table>.parquet` with the rows of every paper's
  file that `current` names, sorted, under the input hash of that `current`, with a manifest that gives
  each file's sha256, bytes and rows. The table builder writes it after `current`. A reader uses it
  only while its input hash is the one `current` points at, and otherwise reads the papers' own
  files, so an answer is the same either way.
- Other tables over all works (counts of names, groups of names, topics) are whole-corpus outputs
  under `derived/corpus/` too, in the same format. The site's one published file (P14) is built from
  these tables.

| Id | Rule | Enforced by |
| --- | --- | --- |
| P16 | A table file MUST be built only from the envelope beside it, by one builder, and MUST be listed in `_tables.jsonl` with the sha256 of that envelope. A file that is not listed, or whose envelope has another hash, MUST NOT be read. Deleting every table file and building again MUST give the same rows. | `kb/pipeline/tests/test_tables.py::test_rule_a_table_is_built_from_the_envelope_beside_it_and_read_only_when_listed_with_its_hash` |
| P17 | A table of extracted data MUST meet rule P14's limits: named columns only, no text longer than a short quote, no `eval`. The text of the corpus and the vectors of passages MUST be written only beside the outputs of the structure and embedding stages, which are private (L3, C6); publishing takes the tables of the other stages by name and nothing from those two. | Gap G19 (the tables of the structure and embedding stages are not built). `kb/pipeline/tests/test_tables.py::test_rule_the_tables_hold_what_the_export_holds_and_nothing_of_the_text` |
| P18 | Building a table twice from the same envelope MUST give the same rows: rows are sorted, and `_tables.jsonl` records a hash of them. A check MUST rebuild a sample of works and compare those hashes, and MUST compare the answers of the API's queries over the files with the same queries over the envelopes. The one file of a table MUST hold the rows of the papers' files it was made from, no more and no fewer, and the check MUST compare them. | Gap G19 (the check does not compare the API's answers yet). `kb/pipeline/tests/test_tables.py::test_rule_a_check_makes_the_rows_again_and_compares` |

### 8.2 What each stage must do

| Stage | Reads | Writes | Must | Must not |
| --- | --- | --- | --- | --- |
| `archive` | Bucket index, article files | [Archived](schemas/stage-archived.schema.json) | Check that an article file is a full text | Change a file |
| `structure` | Archived files | [Structured](schemas/stage-structured.schema.json): the source store (section 6) | Address everything it stores | Interpret |
| `mentions` | Source store, record names | [Mentions](schemas/stage-mentions.schema.json) | Say where each record name, defined abbreviation and tagged name is printed, by the store's own passage or table id | Name a record for a value, or decide what the paper evaluated |
| `embed` (a pass, run with `--passes`) | Source store | [Embedded](schemas/stage-embedded.schema.json) and `<file>.passages.npy` beside it (P15) | One vector for each passage, by the store's passage id; private (C6) | Take part in making records |
| `extract` | Source store | [Extraction](schemas/stage-extraction.schema.json) | Give each value as printed, with its address | Convert, round or name entities |
| `read` | Source store, extraction | [Reading](schemas/stage-reading.schema.json) | Say of each table it reads what kind of number each block of cells holds and where its subject, quantity and conditions are named | Change a value or name a record |
| `cast` | Source store, extraction, readings | [Cast](schemas/stage-cast.schema.json) | List once for the paper the systems whose measured results it reports, each with the spellings the paper prints | Change a value or name a record |
| `link` | Extraction, `Index`, record store | [Links](schemas/stage-links.schema.json) | Choose a record or say new, from the value's context | Read the paper's own stored records |
| `records` | Extraction, links, `Index` | [RecordBatch](schemas/stage-recordbatch.schema.json) | Write `needs_review` records that keep each value's address | Write to the record store |
| `rows` (only with `--schema`) | Source store, a schema file; with `--figures` also the extraction | [Rows](schemas/stage-rows.schema.json) | Write each row of the schema's tables with the address of every cell it was read from | Transcribe a value, or take a text the paper does not print |
| `compare` | Record batch, record store | [Comparison](schemas/stage-comparison.schema.json) | Report what was reproduced, changed or lost | Change either side |

| Id | Rule | Enforced by |
| --- | --- | --- |
| P6 | Every extracted value MUST carry an `Address`, and its text MUST equal the address's `exact` or be printed within it. | Gap G2 |
| P7 | Every value MUST get exactly one link decision per slot. No match is written as null, never as a guess. | `kb/pipeline/tests/test_stages.py::test_link_decides_each_value_against_the_store` |
| P8 | The records stage MUST write only `needs_review`, with no dangling links. | `kb/pipeline/tests/test_stages.py::test_records_eval_fails_on_dangling_links_and_wrong_status` |
| P11 | A row value not read from a table cell MUST name its origin (`figure` or `text`) in one field and the extraction record it came from, and MUST carry that record's `Address` (the passage, or the figure) when the extraction has one. It MUST NOT fill or overwrite a field that an addressed cell gave. P6 is unchanged for cells. | Gap G16 for the address; `kb/pipeline/tests/test_rows.py::test_values_off_a_cell_name_their_extraction_record_and_stay_apart` |

### 8.3 The record store

The fields of each record kind, the link relations and the public set are fixed by the
[record contract](../record-contract.md), which is part of this specification.

- One JSON object per line, sorted by id: `data/entities/<kind>.jsonl`, and
  `data/evidence/<evaluations|results|claims>/<shard>.jsonl`, where the shard is the first hex digit of the
  sha256 of the id.
- `data/provenance/records/` holds each record's sha256, the batch that added it and every change since.
- A result keeps `printed_value` as the source prints it and `numeric_value` as a decimal string.
- Controlled fields hold concept keys from `data/vocab/`. The graph is the same records read through
  `data/ontology/context.jsonld`; it adds no facts of its own except inferred links.

| Id | Rule | Enforced by |
| --- | --- | --- |
| R1 | A record MUST be in the right file, in id order, with bytes that match its provenance hash. | `tests/canonical-store.test.ts::fails when a record changes without a recorded change`, `tests/canonical-store.test.ts::rejects an evidence record in another shard` |
| R2 | A field MUST be declared for its kind. An unknown value MUST be absent with a reason in `missing_metadata`, never null or invented. | `tests/attributes.test.ts::rejects undeclared keys, bare nulls and a value that also has a missing reason` |
| R3 | A controlled field MUST hold a concept key, not free text. | `tests/vocab.test.ts::rejects free text in a controlled field` |
| R4 | A link MUST resolve to a record of an allowed kind, and a result MUST link to exactly one evaluation. | `tests/omics-data.test.ts::requires references to resolve to the correct entity types`, `shared/omics/validation.ts::Result must link to exactly one evaluation` |
| R5 | An evaluation MUST have one system, one assessment, one data link and all nine comparison fields. | `kb/format/tests/test_format.py::test_check_record_rules` |
| R6 | A result added from now on MUST hold the `Address` of its value in `locator.address`. `source_locator` is the readable form of `locator`. The address is not part of the record's id. | Gap G4. Results the pipeline writes: `kb/pipeline/tests/test_stages.py::test_records_eval_fails_when_a_value_loses_its_address` |
| R7 | Results stored before R6 SHOULD be given addresses where their locator can be resolved. Their values and ids MUST NOT change. | Gap G11 |
| R8 | Only public records MAY enter a release, the graph, a board or a discrepancy check. The release's record file, the graph and the tools that serve extracted data hold every public record; the serving database the site's pages are built from, a board, a use-case claim, a reviewed judgement and a discrepancy check read the checked set (R15). | `tests/public-records.test.ts::matches kb/queries.py public_ids on the fixture store` |
| R9 | A named benchmark is a `benchmark` record, a named dataset a `dataset`, and a named part of one (a subset, split or sample set) a `dataset_subset` that is `part_of` the dataset or part it belongs to. `part_of` MUST link data to data or an assessment to an assessment, never across; a benchmark reaches its data through `uses_data`. | `tests/omics-relation-parity.test.ts::lets a part belong to a whole of its own group only` |
| R10 | A dataset or benchmark the pipeline writes MUST take its id from its kind, normalised name and version, and a named part from its parent's id and its own normalised name, never from where a paper prints it; the store MUST be matched first, for a new evaluation the paper's own list of its data MUST outrank a dataset the free matcher found, a stored evaluation MUST keep its data link and a pinned one its single target (results the list puts on other data are reported as `pinned_mixes_data`, not split), and a batch MUST bring every whole its evaluations rest on. | `kb/pipeline/tests/test_data_records.py::test_the_id_of_a_made_record_comes_from_what_it_is_not_from_how_a_paper_prints_it` |
| R11 | A `needs_review` dataset or benchmark the pipeline wrote (id `intake-...`) MUST be public only while a public evaluation links to it or a public record is `part_of` it or `used_in` it. | `tests/public-records.test.ts::keeps a dataset or benchmark the pipeline wrote only while a public evaluation or part rests on it`, `kb/tests/test_public_ids.py::test_a_dataset_the_pipeline_wrote_is_public_only_with_a_public_evaluation_or_part` |
| R12 | A name a stored dataset, part or benchmark record holds as printed (`printed_names`, `reported_name`, `source_dataset_label`) MUST match a name on a paper's list of its data only when the paper is a source of the record, or the list places the name under a benchmark or dataset the stored record belongs to: by its own `part_of` or `used_in`, or because its stored evaluations are assessed on that benchmark or a part of it. Otherwise the name MUST NOT match, and the whole dataset's record is used or made. A whole-name match that came through one of these attributes is held to the same scope. What a stored record belongs to is read one level up; a part of a part is out of scope until measured. The scope is for a paper's cut of the data. A benchmark, and a dataset marked `whole_resource: true`, is not a cut: its `printed_names` are reviewed spellings of the thing itself and match any paper's list as its name does, a benchmark's for an entry the list calls a benchmark and a whole resource's for an entry the list calls a dataset; `reported_name` and `source_dataset_label` stay under the scope. A whole-resource dataset MUST NOT be `part_of` anything or name a split, and no two benchmarks or whole-resource datasets share a normalised name or printed name. A part the list names under a whole resource is made as `part_of` it and the evaluation links the part; an evaluation on the whole keeps its comparison fields null unless printed, so it is not compared automatically (R5). A version of a benchmark that has its own record (BEND and BEND 2.0) never shares a printed name with another. | `kb/pipeline/tests/test_data_records.py::test_a_printed_name_on_a_stored_record_matches_only_within_what_the_record_belongs_to`, `kb/pipeline/tests/test_benchmark_names.py::test_no_two_benchmarks_share_a_name_or_a_printed_name`, `kb/pipeline/tests/test_benchmark_names.py::test_a_whole_resource_is_not_a_part_or_a_split`, `tests/lib-omics.test.ts::does not compare two results on one whole resource whose version and split nobody printed` |
| R13 | A `RecordBatch` MUST NOT write the record store by itself. A run's records are published in the export file (P14) with a receipt that names, for each stage version, the code head and the settings, which hold the model route. A checked sample MAY be added as a quality figure, never as a condition. | `kb/pipeline/tests/test_export.py::test_the_receipt_says_what_made_each_stage_version`, `kb/pipeline/tests/test_export.py::test_rule_the_export_is_its_own_file_and_changes_nothing_else` |
| R14 | Every record the pipeline writes MUST be public with the status it gets, `needs_review` (P8): a `needs_review` result, and the `needs_review` evaluation, configuration, protocol and data it rests on, are in the release's record file and the graph. A `disputed` or `excluded` record MUST NOT be. No second read is needed first. | `tests/public-records.test.ts::holds a result the pipeline wrote, and what it rests on, in the record file and the graph`, `kb/tests/test_public_ids.py::test_a_result_the_pipeline_wrote_is_public_with_what_it_rests_on` |
| R15 | The serving database the site's pages are built from, a board, a use-case claim, a reviewed judgement and a discrepancy check MUST read results by their `status` as before (`source_checked`, `reproduced`, and `superseded` where they did). Adding a batch of `needs_review` records MUST NOT change any of them. | `tests/public-records.test.ts::changes nothing a board, a use-case claim or a judgement reads when unchecked records are added`, `kb/tests/test_public_ids.py::test_a_batch_of_unchecked_records_changes_nothing_a_board_or_a_judgement_reads`, `kb/tests/test_serving_branches.py::test_the_database_the_site_is_built_from_holds_no_unchecked_result` |

## 9. Folders in the bucket

| Prefix | Layer | Written by | State |
| --- | --- | --- | --- |
| `archive/` | 1 | `archive-build.yml` | In force |
| `inbox/` | 1, waiting | Archival agent and people | In force |
| `index/` | 2 | `archive-build.yml` | In force |
| `derived/structure/` | 2 | The structure stage | Built by `kb/pipeline/stages/structure.py`. Extract takes each value's address from it (G2); link reads it behind a setting, the metric step and the agents not yet (G3) |
| `derived/archive-checks/`, `extract/`, `links/`, `records/`, `compare/`, `runs/` | 3 | `pipeline.yml` | In force |
| `derived/corpus/<pass>/` | 2 and 3 | The whole-corpus passes, and the table builder for `current/` and the one-file-per-table copies | Sections 6.3 and 8.1.2. `current/` and `tables/` are written by `pipeline tables`, `names/` by `pipeline corpus names`; the rest not yet (G18, G19) |
| `derived/extractions/` | 3 | `extract-bucket.yml` | Read by the extract stage until that workflow is retired |
| `backups/git/<owner>/<repository>/<run id>/` | None | `repo-backup.yml` | Every ref of a repository as one git bundle, never overwritten |
| `extractions/2f6ceabd7d7c/`, `works/`, `<sha256>.gz` | | | Legacy. Kept until Tim agrees to delete them |

A new prefix MUST be added to this table in the pull request that first writes to it.

## 10. Versions and change

| What | Version | Changes when |
| --- | --- | --- |
| This specification | `major.minor` at the top | Major: something valid before is now refused. Minor: anything added |
| A work in the archive | OCFL `v1`, `v2`, ... | A file or its metadata changes |
| `document.json` | `schema_version` | A stored document would no longer load |
| Stage payload | `contract`, a hash of its schema | Its fields change |
| Stage and parser code | `version`, a hash of the code | Any file that shapes the output changes |
| Release | `<date>-<hash>` | Any public record changes |

| Id | Rule | Enforced by |
| --- | --- | --- |
| V1 | A format MUST change on purpose: the code, its committed schema and this document in the same pull request. | `kb/pipeline/tests/test_spec.py::test_the_committed_schemas_are_the_code`, `kb/pipeline/tests/test_structure.py::test_rule_the_contract_changes_only_with_its_schema_and_version` |
| V2 | A new parser version MUST be compared with the last one: every address that records cite is followed again, and what moved is reported. | Gap G11 |
| V3 | Every rule here MUST name its check or its gap. | `kb/pipeline/tests/test_spec.py::test_every_rule_names_a_check_that_exists_or_a_gap` |

After a contract change, run `uv run python -m kb.pipeline.spec schemas`.

## 11. Gaps

What the specification requires and nothing enforces yet, measured on 2026-12-22.

| Gap | Today | Closed by |
| --- | --- | --- |
| G2 | Extract puts an address (`printed_at`) on each value the store prints at the place the extractor names: table and sheet cells, and prose by its sentence (`kb/pipeline/tests/test_structure_locate.py`). Values from PDF tables are addressed only when the run names a PDF table reader, and values from figures and code repositories never. The extractor still parses the files itself (G3). | Extract taking PDF tables from the store, and a reader for figures (G5) |
| G3 | Extract, the metric step and the agents parse source files themselves. The link stage reads a value's surroundings through `Index` from its address (`kb/pipeline/tests/test_stages.py::test_link_adds_the_labels_and_caption_the_store_prints_around_a_value`), behind a setting that is off until a logged round shows it links more. | Moving them onto `Index`, with an import test like the store's own |
| G4 | The pipeline writes the address of every value that has one, and its records stage fails if one is lost. A value with no address (G2) is still written without one, and the record check accepts a result added any other way with a free-text locator. | `locator.address` typed in the attribute registry and required on new results, once G2 is closed |
| G5 | The store does not read scanned PDFs, figures, `.xls`, Word or JSON. PDF prose is read (`kb/pipeline/tests/test_structure_pdf.py::test_a_pdfs_paragraphs_are_passages_with_the_rectangle_that_holds_them`). PDF tables are read, and the reader is still being chosen. | A reader for each, scored on the gold set. JSON needs a new address kind (RFC 6901) |
| G10 | 13 programs and workflows still read the flat store or the git index. The archive build is one of them, but it now reads only objects not filed yet; everything else it takes from the archive (`kb/archive/needed.py`). They are listed in [legacy-readers.txt](ratchet/legacy-readers.txt), which can only get shorter. | Filing fetched sources through the inbox instead of the flat store, then moving each reader to `files.jsonl` |
| G11 | 17,732 of 53,318 stored results (33%, 18 December) have a locator that leads a program to the exact place. | The report of `kb/pipeline/old_locators.py` (run by `old-locators.yml`), which proposes an address only where the old locator's own words confirm it, then a reviewed change |
| G13 | The archival agent records repositories for the works it files, and the older works list has none on its 1,543 works. The pipeline's agents find repositories by searching the paper's text (`kb/pipeline/agent/workspace.py`), and `document.json` in the source store does not carry the links. | The agents and the metric step taking the links from the work's line of the index and a `code_repositories` field on `document.json` with the next parser version. `index/report.json` counts the works with links (`works_with_code_repositories`) |
| G12 | This repository is public and held 1,300 byte-for-byte copies of archived files. 1,285 were taken out on 22 December and are listed with their hashes in `data/omics/archived-copies.jsonl`, and the history was [rewritten without them](../../maintenance/history-2026-12-22/README.md). GitHub still keeps the old commits behind its pull request refs. 15 stay: the licence text, four readmes and 10 files that tests read. They are listed in [published-copies.txt](ratchet/published-copies.txt), which can only get shorter. | Tests that use small files written for them, and GitHub Support removing the old pull request refs |
| G15 | The link and records stages read stored evaluations and results that are not in their input hash (rule P2 covers the entity files only); a change to those does not rerun them. | The stages keying their output by the stored evaluations and results they read for the paper, or by a hash of those files where rerunning every paper on each merged batch is acceptable |
| G16 | A value read from a figure image has no address finer than the figure, and some extraction records from text or figures carry none at all; these are named by extraction record only. The `rows` stage counts them (`uncelled_without_an_address`). | Every extraction record carrying an `Address` |
| G17 | The source store is kept in the bucket for 48 of 719 papers (25 December); the rest were built and thrown away, so stored mentions point into documents that are stored nowhere. No workflow runs the passes when a work is added. | The structure stage's output kept for every work, and one workflow after the archive build that runs each per-work pass with no stored output and then the whole-corpus passes |
| G18 | Two whole-corpus passes are written in the layout of section 6.3 (`kb/pipeline/corpus_pass.py`): `names` (`pipeline corpus names`) and `groups` (`pipeline corpus groups`: which counted names are one thing and which record each is, by the noun a name is written with, `kb/pipeline/name_groups.py`). The server still builds its own tables and no workflow runs the passes. Not built: groups from names spelled nearly alike or close in meaning (with an agent's judgements as a stored input), relations and topics. The corpus workflow runs the embed stage. | The first whole-corpus pass and the embeddings stage, each with tests for C4 to C6 and P15 |
| G19 | `pipeline tables` (`kb/pipeline/tables.py`) writes the table files of the extracted data beside the envelopes and the pass `current`, and the API asks DuckDB over them. Not built: the tables of passages, cells and vector rows beside the structure and embedding stages; a check that compares the API's answers over the files with the same over the envelopes. The extracted data is still published as the one SQLite file of rule P14, written from the envelopes. | Those tables, that check, and the published file built from the tables |

## 12. Standards

[OCFL 1.1](https://ocfl.io/1.1/spec/),
[RO-Crate 1.2](https://www.researchobject.org/ro-crate/specification/1.2/),
[W3C Web Annotation](https://www.w3.org/TR/annotation-model/),
[RFC 7111](https://www.rfc-editor.org/rfc/rfc7111) (CSV fragments),
[RFC 5147](https://www.rfc-editor.org/rfc/rfc5147) (text fragments),
[RFC 8118](https://www.rfc-editor.org/rfc/rfc8118) (PDF fragments),
[JSON Schema 2020-12](https://json-schema.org/draft/2020-12),
[JSON-LD 1.1](https://www.w3.org/TR/json-ld11/),
[SKOS](https://www.w3.org/TR/skos-reference/).
