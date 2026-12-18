# Source copies in data/omics moved to the R2 archive

18 December 2026. Third stage of the storage format review, approved by Tim the same day
("Both, staged").

## What changed

243 copies of source files (papers, supplements, spreadsheets, Word files, notebooks, gzip archives)
under `artifacts/`, `sources/` and `reviewed/` in the batch folders, 148.2 MB, are removed from the
working tree. Each is listed in `data/omics/archived-copies.jsonl` with its archive key (the SHA-256
of the original bytes), the SHA-256 of the bytes as committed (what the batch's `review.json`
recorded), its size, and whether the committed file was a gzip of the original.

Left in place: the 13 files tests read by path, and the 45 files source records name in
`attributes.review_artifact` (`kb/audits/archive.py` reads them). Text files stay: they cost little
in git.

## How the bytes were kept

`.github/workflows/omics-evict.yml` staged each planned file as the flat store keeps objects
(`<sha256>.gz`, gzip of the original bytes). Run 50369590135 (dry run) found 160 of the 241 distinct
keys already in the bucket; run 50375024073 uploaded the other 81, checked each with a head request,
and listed all 241 as present. `python -m kb.format evict apply` removed only files whose key was
listed and whose bytes still matched the plan. The archive build files the new flat objects into
works on its next run.

## What did not change

No record, id or value. Git history keeps every removed file. `npm run records -- check` passes.
