# Withdrawal of 23 December 2026

Tim asked on 23 December 2026 that the archive hold no zips and no code copied from GitHub, and at
13:47 UTC approved deleting the packed files once their unpacked files are checked, the program source
copied from a code host, and the repository snapshots once their records point to the commit
(specification, section 4.8).

Each list here is passed to `archive-build.yml` as `withdraw`. A line is a work id, a tab and the
sha256 of the file to withdraw; `#` starts a comment.

| List | What |
| --- | --- |
| `trial.tsv` | One small zip and one code file, run end to end before the rest. Done in build 51386170753: 2 files and 121,029 bytes removed, 2,395 of 2,395 objects valid before and after |
| `rest.tsv` | Everything else the dry run listed: the 43 packed files of unidentified and `url:` works, 244 code files and the repository snapshot (288 files, 287,888,583 bytes), and the 51 packed files of 45 paper works (369,254,216 bytes). 339 files, 657,142,799 bytes |
| `release-downloads.tsv` | The four release downloads the trial build unpacked, one member each (dry run 51414906120). 4 files, 23,979 bytes |

The candidates and their checks came from the dry run of 16:10 UTC (run 51377849667): 95 packed
files, 245 code files and 1 repository snapshot, 341 files and 657,263,828 bytes, none held back.
The legacy copy of each file in the flat `<sha256>.gz` store is not touched.

The packed files of paper works were first held back, because the pipeline's stored extractions were
read from those zips. Tim asked for them to go the same day (17:42 UTC, "Don't wait till Jan do the
zips now please"); an extraction that goes stale is rebuilt from the member files.

Two files stay packed: a Zenodo tarball with a member over 200 MiB, and a repository zip of unknown
origin (rule A20).
