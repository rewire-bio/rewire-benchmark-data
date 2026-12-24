# Works: one manifest per paper, repository or page

The archive stores exact bytes by sha256 (`data/archive/objects/`), each linked to source records
(`data/entities/sources.jsonl`). Nothing groups those by work. `build.py` does: it puts every source
record in a work, and writes one manifest per work to `data/archive/works.jsonl` (rebuilt on demand,
not committed) and the counts to `data/archive/works-report.json` (committed).

It changes nothing in the bucket, the index or the source records.

## The manifest

| Field | What it holds |
|---|---|
| `work_id`, `kind` | `doi:`, `arxiv:` or `pmc:` for a paper (preprint version suffix dropped, so v1 and v2 are one work); `github:` or `huggingface:` for a repository; `url:` for anything else. |
| `title`, `year` | From the source records. |
| `versions` | Every source record of the work: id, status, version text, publication status, URL, DOI, retrieval date, licence, and whether a file is stored for it. |
| `files` | Every stored object of the work: sha256, role, media type, size, origin URL, first-seen date, licence, tier, visibility, and where its copies are (`r2`, `github-release`). |
| `flags` | What is wrong with the work as an archive entry. |

Roles of a paper's files: `article-xml`, `article-pdf`, `article-html`, `supplement`,
`landing-page`, `abstract`, `metadata`, `other`. They are read from the media type and the origin
URL, not from the bytes, so a file that claims to be an article and is not (one dev gold paper's
"article" is a bioRxiv landing page) is not caught here yet.

## Counts on 16 December 2026

1,541 works from 3,493 source records and 3,061 objects: 719 papers, 645 repositories, 177 other.

| Papers | |
|---|---:|
| With a full text | 585 |
| XML only | 363 |
| PDF only | 150 |
| HTML only | 36 |
| HTML + PDF | 16 |
| PDF + XML | 15 |
| HTML + XML | 5 |
| No full text stored | 134 |
| A landing page stored | 59 |
| A supplement stored | 69 |
| More than one source record | 292 |
| A file with no licence recorded | 209 |
| A file with one copy only | 379 |
| A source record with no file | 23 |

## Are the stored articles articles

`check_bytes.py` reads the files: a PDF needs 3 pages and 300 words of text layer on its first
three, an XML 1,500 words in its body, an HTML page 1,500 words outside scripts. On 16 December,
of the 362 article files on the public mirror, 357 pass. The 5 that do not: one Europe PMC XML with
a 182-word body (`doi:10.1038/s41467-024-48018-5`), and four PLOS PDFs whose first pages give about
20 words of text layer, so the PDF readers here cannot use them as they are. The other 338 article
files are only in the private archive and were not checked; the check runs on them from a machine
with the object cache.

## What is still missing

- Which version is which. `versions` lists the source records of a work; it does not yet say which
  is the preprint and which the journal article, or which file belongs to which version.
- Supplements by rule. A supplement is recognised when its URL looks like one. Whether a paper has
  supplements that were never fetched is unknown.
- The manifest is derived. Once agreed, new intake should write to it, and the source records
  should point at a work.

## Article scan

`article_scan.py` (workflow `archive-article-scan.yml`, by hand, reads only) reads the archive's index and
bytes and lists three faults: an `article-html` that is a publisher's consent page, an article in markup
too thin to be the article, and the article's own PDF filed under the role `other`. A paper whose every
markup file fails and that holds an article PDF is listed as `read-the-pdf`.
