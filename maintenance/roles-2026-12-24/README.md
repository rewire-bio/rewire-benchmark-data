# Role corrections, 24 December 2026

`articles.tsv` lists 20 files in 16 papers that the archive holds under the wrong role (work id,
sha256, new role, reason; specification rules A33 and A34). They were found by the article scan
(`archive-article-scan.yml`, run 51540758240). No bytes change.

| Files | Held as | Becomes | Reason |
| --- | --- | --- | --- |
| 7 | `article-html`: a PubMed Central page of 23 words that asks the browser to prove it is not a robot | `other` | `not-the-papers-text` |
| 5 | `article-html`: one Nature sign-in redirect page, the same bytes in five papers | `other` | `sign-in-or-consent-page` |
| 1 | `article-html`: a cookie consent page (doi:10.1038/s41467-024-48018-5) | `other` | `sign-in-or-consent-page` |
| 1 | `article-html`: a Zenodo record page | `landing-page` | `landing-page` |
| 4 | `article-xml`: markup with no body (0 to 182 words) | `other` | `no-body` |
| 2 | `other`: the article's own PDF | `article-pdf` | `passes-the-byte-check` |

Left as they are, for a person to decide:

- doi:10.1088/2632-2153/ac3ffb holds a second PDF of the same size under another sha256
  (`f3d89238a928...`). It stays `other`; it looks like a second download of the same article.
- The same paper's `article.html` (12,311 words) has many consent words. It is long enough to be
  the article, so it keeps its role.

Run it with `archive-build.yml`, input `roles` set to `maintenance/roles-2026-12-24/articles.tsv`.
