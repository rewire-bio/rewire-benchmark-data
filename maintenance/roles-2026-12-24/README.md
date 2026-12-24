# Role corrections, 24 December 2026

`articles.tsv` lists 19 files in 16 papers that the archive holds under the wrong role (work id,
sha256, new role, reason; specification rules A33 and A34). They were found by the article scan
(`archive-article-scan.yml`, run 51540758240). No bytes change.

| Files | Held as | Becomes | Reason |
| --- | --- | --- | --- |
| 7 | `article-html`: a PubMed Central page of 23 words that asks the browser to prove it is not a robot | `other` | `not-the-papers-text` |
| 5 | `article-html`: one Nature sign-in redirect page, the same bytes in five papers | `other` | `sign-in-or-consent-page` |
| 1 | `article-html`: a cookie consent page (doi:10.1038/s41467-024-48018-5) | `other` | `sign-in-or-consent-page` |
| 1 | `article-html`: a Zenodo record page | `landing-page` | `landing-page` |
| 4 | `article-xml`: markup with no body (0 to 182 words) | `other` | `no-body` |
| 1 | `other`: the article's own PDF (doi:10.1038/s42256-025-01044-4) | `article-pdf` | `passes-the-byte-check` |

Left as they are, for a person to decide:

- doi:10.1088/2632-2153/ac3ffb holds two PDFs of the same size under `other` (`efd7a6cbe87b...`,
  `f3d89238a928...`). The scan's first two pages name the paper, but the byte check finds only
  180 words of text in the first (dry run 51544084036), so it is not given the article role. They
  look like page images of the article, downloaded twice.
- The same paper's `article.html` (12,311 words) has many consent words. It is long enough to be
  the article, so it keeps its role.

Run it with `archive-build.yml`, input `roles` set to `maintenance/roles-2026-12-24/articles.tsv`.

## Preprints held as the article

`preprints.tsv`: an article PDF that is the paper's bioRxiv preprint, which has its own DOI, takes
the role `preprint` (rule A33, reason `preprint-of-the-paper`). The build reads the file and
refuses the row unless its first pages print a preprint's DOI other than the work's.

- `doi:10.1038/s42256-025-01044-4`: `article.pdf` is the preprint of 14 May 2024
  (`10.1101/2024.05.10.592927`, by its origin); the journal article is the other PDF.
- `doi:10.1371/journal.pgen.1010191`: `article-2.pdf` is the bioRxiv preprint of 3 May 2021
  (`10.1101/2021.05.03.442347`, by its origin); `article.pdf` is the published article.
