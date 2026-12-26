# The rewire-bio paper archive

This folder is an [OCFL 1.1](https://ocfl.io/1.1/spec/) storage root. Every paper, repository
and web page the database cites is one OCFL object here, with its files and a metadata file that
says what each one is. Everything is plain files in folders: no software from rewire-bio is
needed to read it.

Rules: `docs/spec/archive-and-data.md`. Design: `docs/design/paper-archive.md` and ADR 0006 in rewire-bio/rewire-benchmark-data. Code: `kb/archive/` in
rewire-bio/rewire-benchmark-data.

## Where a work is

The folder comes from the work id (`kb/works/build.py`, `work_key`):

| Work id | Folder |
| --- | --- |
| `doi:10.1038/s41467-025-64972-0` | `papers/doi/10.1038_s41467-025-64972-0/` |
| `arxiv:2401.01234` | `papers/arxiv/2401.01234/` |
| `pmc:PMC1234567` | `papers/pmc/PMC1234567/` |
| `github:owner/name` | `repositories/github/owner_name/` |
| `huggingface:datasets/a/b` | `repositories/huggingface/datasets_a_b/` |
| `url:example.org/board` | `pages/url/example.org_board/` |
| `sha256:<hex>` (a stored object nobody has identified yet) | `unidentified/sha256/<hex>/` |

The kind is the first folder, the scheme the second, and the rest of the id is one folder name:
characters other than letters, digits, `.`, `_` and `-` become `_`, and a name over 120
characters keeps its first 107 and a `-` and the first 12 hex digits of the sha256 of the id.
The real id is in each object's `inventory.json` (`id`), so the folder name never needs parsing.
No two works share a folder: the build refuses if they would.

## Inside a work

```
papers/doi/10.1038_s41467-025-64972-0/
  0=ocfl_object_1.1
  inventory.json, inventory.json.sha256   every version and every file, by sha256
  v1/
    inventory.json, inventory.json.sha256
    content/
      ro-crate-metadata.json              what the work and each file is
      article.pdf, article.xml, article.html, landing-page.html, abstract.xml
      supplements/<name from its URL>
      metadata/<name>, other/<name>       (papers)
      files/<path from its URL>           (repositories and pages)
  v2/content/...                          only files that changed or were added
```

A version folder holds only the files that version added. The state of any version (which file
is at which name) is in `inventory.json` under `versions`. Nothing in a version folder is ever
rewritten: a correction, a new file or a licence fix is a new version. A second file that would
take a name already used gets `-2`, `-3` before its extension, oldest first.

Files are stored exactly as fetched, uncompressed: the sha256 in the inventory is the sha256 of
the file in the bucket and of the original download.

A zip, gzip or tar is kept as fetched too, and every file inside it is also filed beside it, in a
folder named after the packed file (`supplements/data.zip` gives `supplements/data/...`). Each of
those files says which packed file it came out of (`rw:unpackedFrom`) and its path there (`rw:member`).

## The metadata file

`ro-crate-metadata.json` is an [RO-Crate 1.2](https://www.researchobject.org/ro-crate/) metadata
document: JSON-LD with schema.org terms. The root entity `./` is the work; there is one `File`
entity per file.

| Term | On | Meaning |
| --- | --- | --- |
| `identifier` | work | The work id |
| `name`, `description` | work | Title from the source records, and one sentence on what is held |
| `datePublished`, `rw:datePublishedFrom` | work | The work's year (`work`) or, when that is not known, the day its first file was fetched (`retrieval`) |
| `license` | work, file | A link to the licence, when the statement names one licence plainly; the work has one only when every file agrees, else a sentence saying so |
| `hasPart` | work | Every file |
| `encodingFormat`, `contentSize`, `sha256` | file | Media type, bytes, checksum |
| `contentUrl`, `sdDatePublished` | file | Where the file was fetched from and when it was first stored |
| `rw:kind` | work | `paper`, `repository`, `other` or `unidentified` |
| `rw:flags` | work | `no-full-text`, `landing-page-stored`, `licence-missing`, `single-copy`, `source-record-without-file`, `origin-unknown` |
| `rw:sourceRecords` | work | Links to the source records (`data/entities/sources.jsonl`) the work was built from |
| `rw:role` | file | `article-pdf`, `article-xml`, `article-html`, `supplement`, `landing-page`, `abstract`, `metadata`, `preprint`, `other`, `file`, `unidentified` |
| `rw:licenceStatement` | file | The licence as it was recorded, word for word |
| `rw:licenceEvidence` | file | How the licence was found, when the uploader said |
| `rw:identifiedBy`, `rw:doiSeen` | file | How the file was tied to its work (`inbox:<upload>`, `doi-in-first-4kb`, `none`); the first DOI seen in its bytes |
| `rw:checkVerdict`, `rw:checkWords` | file | The byte check of a file offered as the article: verdict and words |
| `rw:copies` | file | Where else a copy is kept (`r2`, `github-release`) |
| `rw:sourceIds` | file | The source records this file was stored for |
| `rw:withdrawn` | work | Links to the files the work held and no longer holds: a packed file once its members were filed, code copied from a code host. Each `#withdrawn-<sha256>` entity says what the file was (`sha256`, `contentSize`, `contentUrl`), why and when it went (`rw:withdrawnBecause`, `rw:withdrawnAt`), the commit for code (`rw:commit`) and, for a packed file, the sha256 of each member (`rw:members`, each `<sha256> <path>`) |

`rw:` is `https://rewire.it/ns/archive#`.

## Next to this folder

The bucket also holds `index/` (rebuilt after every change, never edited: `works.jsonl`,
`files.jsonl`, `withdrawn.jsonl`, `report.json`), `inbox/` (uploads waiting to be filed), `derived/` (extractions
and other outputs, by tool version), and, until it is retired, the old flat store of
`<sha256>.gz` objects at the bucket root.

## Merged works

A paper filed under two ids, or an unidentified copy of a file a paper already holds, is merged
into one work (`kb/archive/merge_works.py`; section 4.9 of the specification). The work that stays
holds every file of both and records the other in `rw:mergedFrom`; the other's folder is removed,
and its inventories and metadata are kept under the staying object's `logs/merged-<date>/`. The
id that went is listed in `index/merged.jsonl` and in `also_known_as` on the staying work's line
of `index/works.jsonl`, and every later build reads it as the staying work. 

When a work holds several files of one full-text role, merged or not, every build leaves exactly
one without `rw:secondCopy` (`second_copy` in `index/files.jsonl`): the latest version of the paper
where the addresses the files came from name versions (v2 at the end of an arXiv id, or of a bioRxiv
or medRxiv DOI), then the one the work held first,
then the publisher's before a repository's copy, then the one fetched first, then the smaller
sha256. The mark means only
"not the default"; the file keeps its role and can still be read. Where the files are not the same
text and the order picks the poorer one, an approved list (`maintenance/defaults-<date>/`,
`kb/archive/defaults.py`, rule A40) names the default; the file records why in `rw:defaultBecause`.

## Corrected roles

A file held under the wrong role (a sign-in page filed as the article, the article's PDF filed as
`other`) is corrected, not replaced (`kb/archive/roles.py`; rules A33 and A34 of the specification).
A list under `maintenance/roles-<date>/` names each file (work id, sha256, new role, reason), and
`archive-build.yml` applies it when its `roles` input names the list. The new version gives the file
the name of its new role. Its bytes stay at the path the earlier version stored them under, so that
path can end in `article.html` under a file that is now a landing page: take what a file is from
`rw:role` (or `role` in `index/files.jsonl`), never from its name. `rw:roleWas` and
`rw:roleChangedBecause` on the file say what it was and why it changed. A paper's preprint held
as its article (reason `preprint-of-the-paper`) takes the role `preprint` and stays in the work; the
preprint's own DOI, which the file prints, is recorded in `rw:doiSeen`.

## Withdrawn files

A packed file whose members are all filed, and code copied from a code host, are withdrawn
(`kb/archive/withdraw.py`; section 4.8 of the specification). The object's inventories are then
rewritten without the file, which is the only time a stored version changes. Every inventory as it
was is in the object's `logs/withdrawal-<date>/`, with `withdrawn.json` listing what was removed.
