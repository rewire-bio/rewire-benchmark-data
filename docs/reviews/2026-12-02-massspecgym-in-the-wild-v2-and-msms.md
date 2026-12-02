# MassSpecGym in the Wild v2 and Primary MS/MS Literature Review, 2026-12-02

Prepared by Claude agents. No human review is claimed.

## Summary

Batch `data/omics/msgwild-v2-msms-20261202` adds *MassSpecGym in the Wild* v2 (`arXiv:2606.19624v2`, 29 October 2026) and extracts primary MassSpecGym benchmark evaluations across eight primary MS/MS papers: JESTR (`PMC12233093`), MVP (`PMC12980492`), FLARE (`PMC12873900`), MADGEN (`arXiv:2501.01950v4`), DiffMS (`arXiv:2502.09571v2`), MS-BART (`arXiv:2510.20615v1`), FOAM (`arXiv:2602.07709v1`) and FRIGID v3 (`arXiv:2604.16648v3`).

It also promotes the MassSpecGym benchmark suite, its three task records, DreaMS, MSAlign, and all 24 MassSpecGym 2024 (`arXiv:2410.23326v1`) baseline configurations and evaluations from `discovered` or `needs_review` to `source_checked` with backed `configuration_of` links, adds backed `configuration_of` links for MSAlign v1 comparators, connects formula-free mass-based retrieval protocols from MassSpecGym 2024, JESTR 2025 and *MassSpecGym in the Wild* v2 to `use-case-mass-spectrum-molecule-shortlisting`, and updates the use case and its summary claim.

## Primary Sources and SHA-256 Digests

| Record ID | Artifact / Version | SHA-256 |
| --- | --- | --- |
| `msgwild-v2-20261202-source-liu2026-v2` | `arXiv:2606.19624v2` HTML (PDF also verified: `9dd52f846f8b0cdac0f96282eb34e7912eb1267c809d8a1f68e973d533b96691`) | `c6de5fafa7f03099c5321ff250fd86eb8ff39d1a46840085d43bddbf40709578` |
| `part2-massspecgym-arxiv-v1` | `arXiv:2410.23326v1` PDF | `82176d50e8947c8b9baa2a0d91493f5680c0e4c7e25a2266ff7879f48a58c40c` |
| `msgwild-v2-20261202-source-bohde2025-diffms` | `arXiv:2502.09571v2` HTML | `2b7099451be5563200b81a009013ec0067ae2721fa1131989177176878e934f9` |
| `msgwild-v2-20261202-source-wang2025-madgen` | `arXiv:2501.01950v4` HTML | `58b18b916ebaec635590925501e15dc55dc8445e7b8a4357bc4006a25dd1fea9` |
| `msgwild-v2-20261202-source-han2025-ms-bart` | `arXiv:2510.20615v1` HTML | `c608ce6af99dfa6d559b914c67ef3074b5f739ca6f023c6809fcca7cb71fe454` |
| `msgwild-v2-20261202-source-manjrekar2026-foam` | `arXiv:2602.07709v1` HTML | `c9843f4fd00e4646c307dafa932496b42d5eab8f83196f971fe867e80d901efd` |
| `msgwild-v2-20261202-source-bohde2026-frigid-v3` | `arXiv:2604.16648v3` HTML | `1c3a8ea412d553beb522bf27b4c554250ce20fb1ab6f19038044c918366e5934` |
| `model-pages-20261127-batch9-jestr-source-paper` | JESTR `PMC12233093` XML | `0b04695a142c0e1607b20b67367b4034e1cbd18e6659d96a152310757d513d94` |
| `model-pages-20261127-batch9-mvp-source-paper` | MVP `PMC12980492` XML | `7a759c443a3c615058d1275ea8276863016d665526c7cb123ebddbe943cd5937` |
| `model-pages-20261127-batch9-flare-source-paper` | FLARE `PMC12873900` XML | `ff3f316c77336a43235956d0a264cd963fd802ada6f7e4769b97ceea81b7101e` |

## Independent Second-Agent Verification Findings and Fixes

An independent `research` subagent audited every record in the frozen pre-fix extraction (`416` results, `416` evaluations, `12` sources, `10` use-case mapping claims, and the use-case summary claim) against the pinned HTML, XML and PDF artifacts:

- Numeric cell values and uncertainty bounds: `0 / 416` errors (`0.00%` numeric error rate across 416 programmatic checks plus 45 seeded manual cell checks).
- Printed-string formatting: `1 / 416` minor whitespace error (`"1.54 %"` corrected to `"1.54%"` on `MADGEN` Top-10 Accuracy in DiffMS Table 1). Primary-source typo in MVP Table 2 (`15.4 (15.1 to 15.3)` confidence interval for `MIST` MCES@1, where the printed mean exceeds the printed upper CI; stored verbatim in the database) is documented without silent alteration.
- Evaluation origins: `12 / 416` origin errors (`2.88%`) fixed before final ingestion (`OMG (ESP)` in FOAM Table 1 changed from `independent_paper` to `paper_compilation`; `Spec2Mol` in *MassSpecGym in the Wild* v2 Table 5 changed from `independent_paper` to `paper_compilation`), plus `ESP` in FLARE Table 1 updated to `paper_compilation` and `ESP` in MVP Table 2 scoped to `independent_paper` on `MCES@1` and `paper_compilation` on copied `Hit rate@1/@5/@20`.
- Missing JESTR `@5` / `@20` rows: `24` missing evaluation/result pairs (`MassSpecGym candidates by mass` and `by formula` at `@5` and `@20`) were detected on the two empty `use-case-mapping-*` claims and extracted by fixing the JATS XML `rowspan` spacer-cell condition (`len == 8 and r[0] == ""`).
- Source metadata: `4 / 12` metadata corrections (`CC-BY-NC-SA-4.0` licences on DiffMS, FOAM and FRIGID v3; exact FRIGID paper title; removed stale `17 of 26` note on `msgwild-v2-20261202-source-liu2026-v2` because both the v2 Abstract and Section 1 report `at least 18 of 26`).
- Use-case exclusions, summary numbers and prose rules: `0` unexcluded formula-conditioned rows on active mappings, `0` summary number mismatches against pinned sources, and `0` prohibited dashes or arrows in the new batch. All new and updated claims on `use-case-mass-spectrum-molecule-shortlisting` were repinned via `npm run use-cases:repin`.

## Leaderboard and Discrepancy Verification

After repinning all 27 `source_checked` shortlisting claims against this review, `npm run omics:release` and `python3 kb/board.py --use-cases` produced a multi-study Bradley-Terry ranking for `mass-spectrum-molecule-shortlisting`: 4 models compared in two or more studies (`JESTR`, `MassSpecGym DeepSets fingerprint predictor`, `MassSpecGym Fingerprint FFN` and `Random`), built from 34 comparison groups across 4 studies (`MassSpecGym 2024`, `JESTR 2025`, `MSAlign 2026` and *MassSpecGym in the Wild*), with 6 single-study models (`MSAlign`, `CMSSP`, `ESP`, `SAIL`, `Emb-Cos` and clean `MIST`) withheld from ranking as one-study systems.

Running `python3 kb/discrepancies.py --db kb/build/kb.sqlite --release unreleased` exited cleanly with status 0 (`210` active discrepancies, `8` resolved, `0` disputed results, and `0` study-level MassSpecGym discrepancies). Because cross-study rules in schema v5 exclude `paper_compilation` copies and pool comparisons per study with a `0.75` consistency floor across independent configurations, cross-paper protocol shifts (such as `MVP` vs `JESTR` single-spectrum vs consensus retrieval in `FLARE` and `MVP`) and copied baseline threshold mismatches (`MCES thld=100` vs `15`) remain separated for protocol-stratified inspection rather than triggering false whole-study alerts.
