# History cut of 23 December 2026

Tim asked for the history to be cut down to that day's state. Every commit id changed again, and all
earlier history, branches, tags and releases were removed. The files did not change.

The new history starts at the commit the latest release (`2026-12-23-ab1cd23b41ad`) was built from, as
one commit with no parent. The release commit follows it, then each commit that was on `main` after the
release, with its message, author and dates kept.

One thing changed in the files: `source_revision` in `data/omics/release-config.json` names the new id of
the first commit, because the release checks compare the two.

- `commit-map.tsv` gives the new id of each commit that was kept. Commits older than the first one have
  no new id. The map of 22 December (`../history-2026-12-22/commit-map.tsv`) is superseded: the ids in
  its `new` column no longer exist, except through this map.
- Only the latest release and its two tags, `serving/2026-12-23-ab1cd23b41ad` and
  `kg/2026-12-23-ab1cd23b41ad`, were kept. Older releases and their files were deleted from GitHub.
- Seven tags without a release were removed too: `gold-protocol-v1`, `gold-protocol-v1.2`, `gold-scorer-v1` to
  `gold-scorer-v4` and `harness-freeze-20261207`. They are in the backup.
- A clone that does not hold this file was made before the cut. It must not be merged or pushed: that
  brings the removed history back. Clone again, and carry unfinished work over with `git format-patch`
  and `git am`.
- The full repository before the cut, every branch and tag, is in the private bucket at
  `backups/git/rewire-bio/rewire-benchmark-data/51359585743/`. It was restored and compared by the backup
  run. The older releases' files are not in that backup.
- GitHub keeps the old commits behind its own pull request refs, which a push cannot change. Only GitHub
  Support can remove them.
