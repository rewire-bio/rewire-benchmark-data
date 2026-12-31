# Outside benchmark suite: aggregate test results

Summary of unseen `--split test` evaluations recorded with `kb/outside/outside_score.py --split test` between 24 and 25 December 2026. Only aggregate totals, paper means, commit SHAs, and methodological caveats are recorded here. Raw keys and PDFs (including CC BY-NC MetaLead annotations) stay off this public repository.

## Scoreboard (`--split test`, USD 0.00 via Claude subscription Sonnet)

| Set | Unseen papers | Targets | Method and commit | Value found | Slot checks | All right (pooled / paper mean) | Precision floor |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `metalead` | 37 PDF-only | 3,215 | Legacy pipeline pre-data-list (`4d665d4`) | 2,684 (0.835) | metric 2,596 (0.807), dataset 1,482 (0.461) | 1,420 (0.442 / 0.487) | 2,684 / 3,669 (0.732) |
| `metalead` | 37 PDF-only | 3,215 | Legacy pipeline with data list (`96a1c65`) | 2,692 (0.837) | metric 2,607 (0.811), dataset 1,642 (0.511) | 1,577 (0.491 / 0.543) | 2,692 / 3,557 (0.757) |
| `metalead` | 37 PDF-only | 3,215 | `rows` stage, `--figures` (`6b6eee1`) | 3,009 (0.936) | metric 2,690 (0.837), dataset 1,838 (0.572) | 1,566 (0.487 / 0.560) | 3,009 / 4,032 (0.746) |
| `metalead` | 37 PDF-only | 3,215 | `rows` stage, whole captions, `--figures --text` (`eb9576a`) | 3,007 (0.935) | metric 2,699 (0.840), dataset 1,901 (0.591) | 1,624 (0.505 / 0.591) | 3,007 / 4,058 (0.741) |
| `metalead` | 37 PDF-only | 3,215 | `curate` before `#1000` (no PDF reader, no `--figures`, `b94c88a`) | 308 (0.096) | metric 292, dataset 215 | 211 (0.066 / 0.103) | 308 / 342 (0.901) |
| `metalead` | 37 PDF-only | 3,215 | `curate` with `--figures`, no PDF reader (`b94c88a`) | 2,885 (0.897) | metric 2,555, dataset 1,791 | 1,509 (0.469 / 0.574) | 2,885 / 4,221 (0.683) |
| `metalead` | 37 PDF-only | 3,215 | `curate` with PDF reader ON, no `--figures` (`b94c88a`) | 3,004 (0.934) | metric 2,696, dataset 1,902 | 1,625 (0.505 / 0.591) | 3,004 / 3,774 (0.796) |
| `metalead` | 37 PDF-only | 3,215 | `curate` with PDF reader ON and `--figures` (`b94c88a`) | 3,053 (0.950) | metric 2,744, dataset 1,941 | 1,667 (0.519 / 0.596) | 3,053 / 4,503 (0.678) |
| `enzyme` | 27 OA PMC | 2,175 | Legacy pipeline (`4808bea`) | 1,825 (0.839) | constant 1,784 (0.820), substrate 1,614 (0.742), variant 1,786 (0.821) | 1,568 (0.721 / 0.645) | 1,825 / 3,048 (0.599) |
| `enzyme` | 27 OA PMC | 2,175 | `rows` stage, `--figures --text` (`96a1c65`) | 1,999 (0.919) | constant 1,989 (0.914), substrate 1,827 (0.840), variant 1,935 (0.890) | 1,778 (0.817 / 0.771) | 1,999 / 2,427 (0.824) |
| `gwas` | 30 OA PMC | 1,386 (486 in article XML) | Legacy pipeline (`4808bea`, XML only) | 371 (0.268) | p value 15 (0.011) | 13 (0.009 / 0.022) | 371 / 539 (0.688) |
| `gwas` | 30 OA PMC | 1,386 (486 in article XML) | `rows` stage, auto-proposed schema (`30c09e3`, XML only) | 342 (0.247) | p value 292 (0.211) | 282 (0.203 / 0.369; 0.580 of in-XML) | 342 / 527 (0.649) |
| `gwas` | 30 OA PMC | 1,386 (486 in article XML) | `pipeline curate --supplements` (`eb9576a`, `--supplement-rows 200`) | 1,047 (0.755) | p value 939 (0.677) | 897 (0.647 / 0.593; 0.868 of in-XML) | 1,047 / 5,514 (0.190) |

Note on the `enzyme` `96a1c65` row: the first `rows` run (`6b6eee1`, without `--text`) scored 1,994 found and 1,776 all right (0.817 / 0.753), floor 1,994 / 2,422 (0.823).

## Key Findings and Subsequent Fixes

- **PDF table reading is the critical default for `curate`**: at `b94c88a`, `curate` did not set `PIPELINE_TABLE_READER`, collapsing MetaLead recall from 93.4% to 9.6%. Turning on the PDF table reader by default (merged in PR `#1000`) restores 93.4% recall and raises the precision floor to 0.796 without `--figures`.
- **Supplementary files dominate GWAS recall**: 900 of 1,386 catalogued targets live outside `article.xml`. Reading supplements raised overall GWAS all-right recall from 20.3% to 64.7% and in-article recall from 58.0% to 86.8%.
- **Multiple-run caveat on MetaLead**: the 37 unseen MetaLead papers were scored across seven rows/curate iterations following pooled miss counts, so future method comparisons should treat MetaLead as reported rather than strictly untouched.
- **Scorer integrity**: precision is always a lower bound because each external key omits valid reported values. Later scorer fixes in `kb/outside/` tighten MetaLead substring matching, enzyme unit checking, and GWAS 0- and 1-decimal effect matching.
