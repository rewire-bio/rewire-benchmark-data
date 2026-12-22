# History rewrite of 22 December 2026

Tim asked for this repository's history to be cleaned. Every commit id, tag and branch changed on that day.
Contents of the files that stayed did not.

| Removed from every commit | Where it is now |
| --- | --- |
| `data/omics/releases/<id>/` and `website/files/` (4.2 GB of build output) | Assets of the `serving/<id>` GitHub releases, as `release-files-<id>.tar` up to 2026-10-14 |
| 1,475 copies of archived files (0.19 GB) | The private archive. `data/omics/archived-copies.jsonl` lists paths and hashes |

One other thing changed: the last two release commits name the new id of the commit they were built on
(`source_revision` in `data/omics/release-config.json`), because release checks compare the two.

- `commit-map.tsv` gives the new id of each old commit. Reviews, notes and run logs written before the
  rewrite name old ids; look them up there.
- A clone made before 22 December 2026, 15:05 UTC must not be merged or pushed: that brings the removed
  history back. Clone again, and carry unfinished work over with `git format-patch` and `git am`.
- The full old repository, pull request refs included, is in the private bucket at
  `backups/git/rewire-bio/rewire-benchmark-data/51082483129/`. It was restored and compared before the rewrite.
- GitHub keeps the old commits behind its own pull request refs, which a push cannot change. Only GitHub
  Support can remove them.
