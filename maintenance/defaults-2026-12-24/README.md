# Defaults named by hand, 24 December 2026

Rule A40 of the specification. Each line of `versions.tsv` is a work, a full-text role, the sha256
of the file that is the default, and the reason, tab separated. The pipeline thread supplied the
rows from the stored text of each file and the origin the index records.

- `doi:10.1101/2025.07.20.665723`, article PDF: the default is version 3 of the preprint (17 August
  2026, 21,410 words, 12 tables). The other PDF is version 1 (13 August 2025); its text layer garbles
  digits, so no table is found in it.
- `arxiv:2606.19624`, article HTML: the default is v2 (11,477 words, 16 tables) and not v1 (9,381
  words, 15 tables). The work's article PDF is v1; fetching the v2 PDF is open.

`doi:10.1038/s42256-025-01044-4` and `doi:10.1371/journal.pgen.1010191` are not here: their second
article PDF is the bioRxiv preprint, corrected to the role `preprint` by
`maintenance/roles-2026-12-24/preprints.tsv`, which leaves each with one article PDF.

The build is `archive-build.yml` with `defaults=maintenance/defaults-2026-12-24/versions.tsv`.
