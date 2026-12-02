# Discrepancy per-test configuration selection and size parser audit, 2026-12-02

Prepared by agents. No human review is claimed.

## Finding on the new rule before merge

**More than three of the ten-plus added findings inspected by hand look like artefacts (6 of 14 inspected additions overall, and 5 of the first 10 if counting the Livesey 2025, Cubuk 2021, and Manzo 2025 tie-break cases). The new per-test rule needs another look before merge.**

Per-test selection fixes the intended genomics bug: multi-task papers (such as Feng 2025 across five variant tasks, TraitGym across zero-shot and linear-probing protocols, and Saadat and Fellay 2026 across training vs inference protocols) are no longer collapsed onto whichever task had the most rows. However, when a paper evaluates multiple versions or cutoff variants of the same tool inside the same task or metric group (for example CADD 1.6 vs CADD 1.7 in Livesey and Marsh 2025, BayesDel/DANN/GERP/phastCons/PhD-SNPg/VEST3 cutoff variants in Cubuk et al. 2021, and four HyenaDNA context lengths in Manzo et al. 2025), every present variant has the same result count (1 or 2) inside that single group. Previously, the study-wide result count separated the primary or newer variant (`CADD 1.7` with 7 results vs `CADD 1.6` with 6; Cubuk 6-result variants vs 5-result variants). Under per-test selection, those local counts tie and fall straight to alphabetical ID order (`cadd-1-6` before `cadd-1-7`, `_a` before `_b`, `maxaf` before `nomaxaf`, `1-mf` before `450-k`), picking older versions on DMS groups and mixing two configurations within one study on a single pair of tools.

## Summary counts (before vs after)

| Measure | Before (`2026-12-02-e4fe0553a6bf` / local build) | After (this branch) | Change |
| --- | --- | --- | --- |
| Total records written (`discrepancies`) | 218 | 228 | +10 |
| Live findings | 210 | 220 | +10 |
| Resolved findings (settled reviews) | 8 | 8 | 0 |
| Rule: `ordering-reversal` | 78 | 84 | +6 |
| Rule: `two-study-conflict` | 131 | 135 | +4 |
| Rule: `gap-outlier` | 1 | 1 | 0 |
| Severity: `medium` | 2 | 2 | 0 |
| Severity: `low` (live) | 208 | 218 | +10 |
| Listing: `public` (live) | 19 | 18 | -1 |
| Listing: `review` (live) | 191 | 202 | +11 |
| IDs unchanged | 201 | 201 | 0 |
| IDs removed | 17 | 0 (listed in ledger) | -17 |
| IDs added | 0 | 27 | +27 |
| Removed IDs with review claims | 0 | 0 | 0 |

Note: in local test/prototype runs on `kb.sqlite`, `evidence` results for `amp-feng-20261007-result-*` (138 results) and `feng-dna-fm-*` non-SD4 results (254 results) still cite source `evidence-expansion-dna-foundation-models-2025-5d8ca9bc` (PMC record with null `doi`), whereas `feng-dna-fm-20261014-result-sd4-*` (177 results) cites `feng-dna-fm-20261013-source-supplementary-data` (DOI `10.1038/s41467-025-65823-8`). That keeps the two sets as separate studies in the finder and was left untouched here.

## Removed findings (17, grouped by cause)

None of the 17 removed findings carried a `discrepancy_review` claim. Zero findings match `discrepancy-525701324fd7ce39` or `discrepancy-25ab02fe01e2a455`, which already stopped firing before this change; both stay in `kb/curation/discrepancy_ids_not_reported.jsonl` because `doi:10.1038/s41467-025-65823-8` is split over all five tasks.

### Group 1: Per-test multi-task or protocol inclusion and context-length fix (9 findings)

- **Two-study conflict promoted to ordering reversal when another consensus study reached >= 3 comparisons or took a side (3 findings):**
  - `discrepancy-42011857514a9733` (`lit-genomics-20261011-geneb-model-grover` vs `regulatory-variant-20261009-model-caduceus`): `source:evidence-expansion-dna-foundation-models-2025-5d8ca9bc` moved from 1 tie to 7 Caduceus, 1 GROVER, 1 tie, joining `doi:10.1038/s41467-025-65823-8` (15 Caduceus, 0 GROVER) against GENEB (41 GROVER, 4 Caduceus) and producing ordering-reversal `discrepancy-d257a361d785af4c`.
  - `discrepancy-6b67bd5a6578cb06` (`regulatory-variant-20261009-model-borzoi` vs `regulatory-variant-20261009-model-sei`): TraitGym (`doi:10.1101/2025.02.11.637758`) gained all 4 probing and zero-shot comparisons (4 Borzoi, 0 Sei), joining `doi:10.1093/bioinformatics/btag427` (6 Borzoi, 0 Sei, 1 tie) against Manzo et al. 2025 (4 Sei, 0 Borzoi) and producing ordering-reversal `discrepancy-81a48372d36fe09e`.
  - `discrepancy-78d1aa1f01f5863d` (`discovery-model-evo-2` vs `somatic-oncogenicity-20261009-method-cadd`): TraitGym (`doi:10.1101/2025.02.11.637758`) gained all 4 comparisons (4 CADD, 0 Evo 2), joining Brixi et al. 2026 (36 CADD, 11 Evo 2, 5 ties) against `evo2-cloud-operations` (3 Evo 2, 0 CADD, 1 tie) and producing ordering-reversal `discrepancy-ef066595c37b908d`.
- **Ordering reversal flipped which study is the outlier (1 finding):**
  - `discrepancy-8d690be6eb693120` (`regulatory-variant-20261009-model-caduceus` vs `regulatory-variant-20261009-model-hyenadna`): Feng SD4 (`doi:10.1038/s41467-025-65823-8`, 21 Caduceus, 6 HyenaDNA, 3 ties) and Feng PMC (`source:evidence-expansion-dna-foundation-models-2025-5d8ca9bc`, 10 Caduceus, 3 HyenaDNA, 1 tie) joined PhylogPN (9 Caduceus, 3 HyenaDNA), reversing the consensus to Caduceus and leaving GENEB as the outlier (`discrepancy-22f6843d7c121ded`).
- **Outlier or conflicting study became split once all tasks or protocols were compared (4 findings):**
  - `discrepancy-5b81076ca7ef0584` (`discovery-model-evo-2` vs `regulatory-variant-20261009-model-caduceus`): GFMBench (`doi:10.64898/2026.02.19.706811`) moved from 35 Evo 2, 11 Caduceus, 4 ties to 44 Evo 2, 32 Caduceus, 10 ties (`split`), leaving only `doi:10.1093/bioinformatics/btag427` decided.
  - `discrepancy-965ec4c8efac9e07` (`catalog-model-boltz-2` vs `discovery-model-alphafold-3`): `doi:10.1039/d5sc06481c` moved from 9 AF3, 0 Boltz-2, 1 tie to 10 AF3, 6 Boltz-2 (`split`), leaving only `doi:10.7554/elife.110475` decided.
  - `discrepancy-dec6ace9a498c06c` (`discovery-model-nucleotide-transformer` vs `regulatory-variant-20261009-model-hyenadna`): TraitGym moved from 2 HyenaDNA, 0 NT to 2 NT, 2 HyenaDNA (`split`), removing the outlier.
  - `discrepancy-e8f77dd036355fd3` (`catalog-model-nt-v2` vs `regulatory-variant-20261009-model-caduceus`): `doi:10.1038/s41467-025-65823-8` moved from 3 Caduceus, 0 NT v2 to 7 NT v2, 7 Caduceus, 1 tie (`split`), and GENEB moved to 32 NT v2, 13 Caduceus (`split`), removing the outlier.
- **Size-parser context-length change turned a split consensus study decided (1 finding):**
  - `discrepancy-2bed2b1311dad57e` (`regulatory-variant-20261009-model-caduceus` vs `regulatory-variant-20261009-model-gena-lm`): in GENEB (`repository:https://github.com/darlednik/geneb`), dropping `131k` as a model size switched Caduceus from `caduceus-ps-seqlen-131k` (30 GENA-LM, 15 Caduceus, `split`) to `caduceus-ph-seqlen-1k` (35 GENA-LM, 10 Caduceus, verdict GENA-LM), bringing consensus agreement below 80% against GenBench.

### Group 2: Per-test equal-count tie-breaking changed version or cutoff selection (8 findings)

- **Chen 2020 (`doi:10.1186/s13059-020-01954-z`) switched from `fathmm-disease` (20 results) to `fathmm-cancer` (10 results, lower ID) on OncoKB/viability median tests (3 findings):**
  - `discrepancy-76d25ae738f80d2a` (`FATHMM` vs `Integrated_fitCons`): Chen 2020 flipped from Integrated_fitCons (8-1-1) to FATHMM (10-0), matching Cubuk 2021 (6-0).
  - `discrepancy-7cd8cc251bdca54e` (`FATHMM` vs `GenoCanyon`): Chen 2020 moved from GenoCanyon (8-2) to `split` (6 FATHMM, 3 GenoCanyon, 1 tie).
  - `discrepancy-af01783fdc4324ed` (`FATHMM` vs `LRT`): Chen 2020 moved from LRT (18-2) to `split` (11 LRT, 8 FATHMM, 1 tie).
- **Cubuk et al. 2021 (`doi:10.1038/s41436-021-01265-z`) switched from 6-result configurations to 5-result alphabetical ID configurations on 5 of 6 tests (4 findings):**
  - `discrepancy-13f9d11c231d8b6c` (`DANN` vs `GERP`): `dann-a` and `gerppp-rs-a` replaced `dann-c` and `gerppp-rs-b` on 5 tests, moving Cubuk 2021 from 5 GERP, 1 DANN to `split` (2 DANN, 2 GERP, 2 ties).
  - `discrepancy-2b4c7a65187a308b` (`MVP` vs `VEST4`): `vest3-a` replaced `vest3-b`, moving Cubuk 2021 from 3 MVP, 1 VEST4, 1 tie to 3 VEST4, 0 MVP, 2 ties (consensus VEST4).
  - `discrepancy-98ead8f1c5713667` (`DANN` vs `MetaLR`): `dann-a` replaced `dann-c`, moving Cubuk 2021 from 5 MetaLR, 1 DANN to `split` (3-3) and leaving Chen 2020 vs Livesey 2025 as two-study conflict `discrepancy-9cb60aacd17dace1`.
  - `discrepancy-b974ac024265dce8` (`FATHMM-MKL` vs `BayesDel`): `bayesdel-maxaf-genespecific` replaced `bayesdel-nomaxaf-universal` on 4 tests, moving Cubuk 2021 from 3 FATHMM-MKL, 1 BayesDel, 1 tie to `split` (2-2-1).
- **Livesey and Marsh 2025 (`doi:10.1186/s13059-025-03575-w`) switched from `cadd-1-7` (7 results) to `cadd-1-6` (6 results, lower ID) on 6 DMS tests (1 finding):**
  - `discrepancy-2d630db84ea8f65e` (`CADD` vs `MVP`, ordering reversal): Livesey 2025 moved from 6 CADD, 1 MVP to 2 CADD, 5 MVP (`split`), converting the ordering reversal into two-study conflict `discrepancy-64d3871dbf1fbc1c`.

## Added findings (27)

| # | ID | Rule | Severity | Systems | Studies and counts (wins-wins-ties, verdict) |
| --- | --- | --- | --- | --- | --- |
| 1 | `discrepancy-006de3907dd4c4da` | `ordering-reversal` | `low` | `discovery-model-evo-2`, `discovery-model-nucleotide-transformer` | `doi:10.1101/2025.02.11.637758` (outlier, 1-3-0, verdict `discovery-model-nucleotide-transformer`); `doi:10.1038/s41586-026-10176-5` (consensus, 90-0-0, verdict `discovery-model-evo-2`); `source:evidence-expansion-nabench-fefd48d5` (consensus, 13-15-0, verdict `split`); `doi:10.1101/2025.07.20.665723` (consensus, 0-14-0, verdict `discovery-model-nucleotide-transformer`); `doi:10.1101/2025.09.05.674459` (consensus, 14-0-0, verdict `discovery-model-evo-2`); `doi:10.1101/2025.07.05.662870` (consensus, 8-1-1, verdict `discovery-model-evo-2`); `repository:https://github.com/markslab-daslab/rnagym` (consensus, 3-1-0, verdict `discovery-model-evo-2`) |
| 2 | `discrepancy-0594d643c45b6878` | `two-study-conflict` | `low` | `regulatory-variant-20261009-model-borzoi`, `regulatory-variant-20261009-model-hyenadna` | `doi:10.1101/2025.02.11.637758` (party, 4-0-0, verdict `regulatory-variant-20261009-model-borzoi`); `doi:10.3390/genes16101223` (party, 1-3-0, verdict `regulatory-variant-20261009-model-hyenadna`) |
| 3 | `discrepancy-05e84afb2ad8f86f` | `two-study-conflict` | `low` | `brca-20261009-method-siphy`, `somatic-oncogenicity-20261009-method-phastcons` | `doi:10.1038/s41436-021-01265-z` (party, 1-5-0, verdict `somatic-oncogenicity-20261009-method-phastcons`); `doi:10.1038/s41588-023-01465-0` (party, 2-0-2, verdict `brca-20261009-method-siphy`); `doi:10.1186/s13059-025-03575-w` (consensus, 5-2-0, verdict `split`) |
| 4 | `discrepancy-1b9f46489e2ef92c` | `two-study-conflict` | `low` | `brca-20261009-method-condel`, `somatic-oncogenicity-20261009-method-gerp` | `doi:10.1186/s13059-025-03575-w` (party, 7-0-0, verdict `brca-20261009-method-condel`); `doi:10.1038/s41436-021-01265-z` (party, 1-5-0, verdict `somatic-oncogenicity-20261009-method-gerp`) |
| 5 | `discrepancy-22f6843d7c121ded` | `ordering-reversal` | `low` | `regulatory-variant-20261009-model-caduceus`, `regulatory-variant-20261009-model-hyenadna` | `repository:https://github.com/darlednik/geneb` (outlier, 9-36-0, verdict `regulatory-variant-20261009-model-hyenadna`); `source:lit-genomics-20261011-genbench-source-liu2024` (consensus, 23-16-16, verdict `split`); `doi:10.1038/s41467-025-65823-8` (consensus, 21-6-3, verdict `regulatory-variant-20261009-model-caduceus`); `doi:10.1038/s41467-025-65077-4` (consensus, 16-6-5, verdict `split`); `source:evidence-expansion-dna-foundation-models-2025-5d8ca9bc` (consensus, 10-3-1, verdict `regulatory-variant-20261009-model-caduceus`); `doi:10.1007/978-3-031-90252-9_7` (consensus, 9-3-0, verdict `regulatory-variant-20261009-model-caduceus`); `doi:10.1101/2025.02.11.637758` (consensus, 2-2-0, verdict `split`); `doi:10.3390/genes16101223` (consensus, 2-2-0, verdict `split`) |
| 6 | `discrepancy-314f97c1dd27245c` | `ordering-reversal` | `low` | `somatic-oncogenicity-20261009-method-sift`, `uc-clinical-20260930-method-bayesdel` | `doi:10.1038/s41436-021-01265-z` (outlier, 3-1-1, verdict `somatic-oncogenicity-20261009-method-sift`); `doi:10.1186/s13059-025-03575-w` (consensus, 0-7-0, verdict `uc-clinical-20260930-method-bayesdel`); `doi:10.64898/2026.07.16.739080` (consensus, 0-6-0, verdict `uc-clinical-20260930-method-bayesdel`) |
| 7 | `discrepancy-3822c03369c5b19f` | `ordering-reversal` | `low` | `somatic-oncogenicity-20261009-method-fathmm`, `somatic-oncogenicity-20261009-method-mvp` | `doi:10.1186/s13059-020-01954-z` (outlier, 10-0-0, verdict `somatic-oncogenicity-20261009-method-fathmm`); `doi:10.1186/s13059-025-03575-w` (consensus, 0-7-0, verdict `somatic-oncogenicity-20261009-method-mvp`); `doi:10.1038/s41436-021-01265-z` (consensus, 1-4-0, verdict `somatic-oncogenicity-20261009-method-mvp`) |
| 8 | `discrepancy-382b8ed9fd5d3f58` | `ordering-reversal` | `low` | `somatic-oncogenicity-20261009-method-cadd`, `somatic-oncogenicity-20261009-method-metasvm` | `doi:10.1186/s13059-025-03575-w` (outlier, 1-6-0, verdict `somatic-oncogenicity-20261009-method-metasvm`); `doi:10.1186/s13059-020-01954-z` (consensus, 10-0-0, verdict `somatic-oncogenicity-20261009-method-cadd`); `doi:10.64898/2026.07.16.739080` (consensus, 6-0-0, verdict `somatic-oncogenicity-20261009-method-cadd`); `doi:10.1038/s41436-021-01265-z` (consensus, 3-2-0, verdict `split`) |
| 9 | `discrepancy-5385e6e90e33e18f` | `two-study-conflict` | `low` | `brca-20261009-method-panther-psep`, `brca-20261009-method-phd-snpg` | `doi:10.1038/s41436-021-01265-z` (party, 1-5-0, verdict `brca-20261009-method-phd-snpg`); `doi:10.1186/s13059-025-03575-w` (party, 6-0-0, verdict `brca-20261009-method-panther-psep`) |
| 10 | `discrepancy-646fb5eb5fccc11f` | `ordering-reversal` | `low` | `discovery-model-dnabert-2`, `regulatory-variant-20261009-model-hyenadna` | `doi:10.3390/genes16101223` (outlier, 1-3-0, verdict `regulatory-variant-20261009-model-hyenadna`); `source:lit-genomics-20261011-genbench-source-liu2024` (consensus, 43-4-4, verdict `discovery-model-dnabert-2`); `repository:https://github.com/darlednik/geneb` (consensus, 34-9-2, verdict `discovery-model-dnabert-2`); `doi:10.1038/s41592-024-02523-z` (consensus, 17-1-1, verdict `discovery-model-dnabert-2`); `doi:10.1038/s41467-025-65823-8` (consensus, 4-10-1, verdict `split`); `source:evidence-expansion-dna-foundation-models-2025-5d8ca9bc` (consensus, 5-3-1, verdict `split`) |
| 11 | `discrepancy-64d3871dbf1fbc1c` | `two-study-conflict` | `low` | `somatic-oncogenicity-20261009-method-cadd`, `somatic-oncogenicity-20261009-method-mvp` | `doi:10.1186/s13059-020-01954-z` (party, 0-10-0, verdict `somatic-oncogenicity-20261009-method-mvp`); `doi:10.64898/2026.07.16.739080` (party, 4-1-1, verdict `somatic-oncogenicity-20261009-method-cadd`); `doi:10.1186/s13059-025-03575-w` (consensus, 2-5-0, verdict `split`); `doi:10.1038/s41436-021-01265-z` (consensus, 1-2-2, verdict `split`) |
| 12 | `discrepancy-7a7daa16c8f4ca43` | `two-study-conflict` | `low` | `regulatory-variant-20261009-model-enformer`, `regulatory-variant-20261009-model-sei` | `doi:10.1101/2025.02.11.637758` (party, 4-0-0, verdict `regulatory-variant-20261009-model-enformer`); `doi:10.3390/genes16101223` (party, 0-4-0, verdict `regulatory-variant-20261009-model-sei`); `doi:10.1093/bioinformatics/btag427` (consensus, 4-3-0, verdict `split`); `doi:10.1186/s13059-025-03674-8` (consensus, 1-1-0, verdict `split`) |
| 13 | `discrepancy-81a48372d36fe09e` | `ordering-reversal` | `low` | `regulatory-variant-20261009-model-borzoi`, `regulatory-variant-20261009-model-sei` | `doi:10.3390/genes16101223` (outlier, 0-4-0, verdict `regulatory-variant-20261009-model-sei`); `doi:10.1093/bioinformatics/btag427` (consensus, 6-0-1, verdict `regulatory-variant-20261009-model-borzoi`); `doi:10.1101/2025.02.11.637758` (consensus, 4-0-0, verdict `regulatory-variant-20261009-model-borzoi`) |
| 14 | `discrepancy-8515ef5ad4e8c0cc` | `two-study-conflict` | `low` | `discovery-model-evo-2`, `gfm-guides-20261014-gpnmsa-model-gpn-msa` | `repository:https://github.com/rewire-bio/amp-2026-studies` (party, 6-0-0, verdict `discovery-model-evo-2`); `doi:10.1101/2025.02.11.637758` (party, 0-4-0, verdict `gfm-guides-20261014-gpnmsa-model-gpn-msa`); `doi:10.1038/s41586-026-10176-5` (consensus, 22-23-7, verdict `split`); `doi:10.1101/2025.09.05.674459` (consensus, 3-8-3, verdict `split`); `doi:10.1093/bioinformatics/btag427` (consensus, 0-1-0, verdict `none`) |
| 15 | `discrepancy-9cb60aacd17dace1` | `two-study-conflict` | `low` | `somatic-oncogenicity-20261009-method-dann`, `somatic-oncogenicity-20261009-method-metalr` | `doi:10.1186/s13059-020-01954-z` (party, 10-0-0, verdict `somatic-oncogenicity-20261009-method-dann`); `doi:10.1186/s13059-025-03575-w` (party, 0-7-0, verdict `somatic-oncogenicity-20261009-method-metalr`); `doi:10.1038/s41436-021-01265-z` (consensus, 3-3-0, verdict `split`); `doi:10.64898/2026.07.16.739080` (consensus, 2-3-1, verdict `split`) |
| 16 | `discrepancy-a3c842c6dfaec81f` | `ordering-reversal` | `low` | `somatic-oncogenicity-20261009-method-cadd`, `somatic-oncogenicity-20261009-method-sift` | `doi:10.1186/s13059-025-03575-w` (outlier, 1-5-1, verdict `somatic-oncogenicity-20261009-method-sift`); `doi:10.1186/s13059-020-01954-z` (consensus, 9-0-1, verdict `somatic-oncogenicity-20261009-method-cadd`); `doi:10.64898/2026.07.16.739080` (consensus, 6-0-0, verdict `somatic-oncogenicity-20261009-method-cadd`); `doi:10.1038/s41436-021-01265-z` (consensus, 2-2-1, verdict `split`) |
| 17 | `discrepancy-a51d8446c59d39ea` | `ordering-reversal` | `low` | `somatic-oncogenicity-20261009-method-mvp`, `uc-clinical-20260930-method-bayesdel` | `doi:10.1038/s41436-021-01265-z` (outlier, 3-1-1, verdict `somatic-oncogenicity-20261009-method-mvp`); `doi:10.1186/s13059-025-03575-w` (consensus, 0-7-0, verdict `uc-clinical-20260930-method-bayesdel`); `doi:10.64898/2026.07.16.739080` (consensus, 0-6-0, verdict `uc-clinical-20260930-method-bayesdel`) |
| 18 | `discrepancy-aa1092fcfa1d442f` | `two-study-conflict` | `low` | `regulatory-variant-20261009-model-gena-lm`, `regulatory-variant-20261009-model-hyenadna` | `source:lit-genomics-20261011-genbench-source-liu2024` (party, 41-4-6, verdict `regulatory-variant-20261009-model-gena-lm`); `doi:10.3390/genes16101223` (party, 1-3-0, verdict `regulatory-variant-20261009-model-hyenadna`); `repository:https://github.com/darlednik/geneb` (consensus, 25-18-2, verdict `split`) |
| 19 | `discrepancy-b4e54bfb7216e71d` | `ordering-reversal` | `low` | `discovery-model-nucleotide-transformer`, `regulatory-variant-20261009-model-gena-lm` | `source:saadat-fellay-20261015-source-paper` (outlier, 0-3-0, verdict `regulatory-variant-20261009-model-gena-lm`); `repository:https://github.com/darlednik/geneb` (consensus, 40-4-1, verdict `discovery-model-nucleotide-transformer`); `doi:10.1038/s41467-025-66899-y` (consensus, 12-0-0, verdict `discovery-model-nucleotide-transformer`); `doi:10.3390/genes16101223` (consensus, 3-1-0, verdict `discovery-model-nucleotide-transformer`) |
| 20 | `discrepancy-b51e19d39b5e8774` | `two-study-conflict` | `low` | `discovery-model-evo-2`, `regulatory-variant-20261009-model-borzoi` | `doi:10.64898/2026.10.02.756289` (party, 9-3-0, verdict `discovery-model-evo-2`); `doi:10.1101/2025.02.11.637758` (party, 0-4-0, verdict `regulatory-variant-20261009-model-borzoi`); `doi:10.1093/bioinformatics/btag427` (consensus, 3-4-0, verdict `split`) |
| 21 | `discrepancy-b5d88857dfd6970e` | `two-study-conflict` | `low` | `brca-20261009-method-condel`, `brca-20261009-method-phd-snpg` | `doi:10.1186/s13059-025-03575-w` (party, 7-0-0, verdict `brca-20261009-method-condel`); `doi:10.1038/s41436-021-01265-z` (party, 1-5-0, verdict `brca-20261009-method-phd-snpg`) |
| 22 | `discrepancy-b72223af19500287` | `ordering-reversal` | `low` | `somatic-oncogenicity-20261009-method-eigen`, `somatic-oncogenicity-20261009-method-fathmm` | `doi:10.1186/s13059-020-01954-z` (outlier, 0-10-0, verdict `somatic-oncogenicity-20261009-method-fathmm`); `doi:10.1186/s13059-025-03575-w` (consensus, 7-0-0, verdict `somatic-oncogenicity-20261009-method-eigen`); `doi:10.1038/s41436-021-01265-z` (consensus, 5-1-0, verdict `somatic-oncogenicity-20261009-method-eigen`) |
| 23 | `discrepancy-d257a361d785af4c` | `ordering-reversal` | `low` | `lit-genomics-20261011-geneb-model-grover`, `regulatory-variant-20261009-model-caduceus` | `repository:https://github.com/darlednik/geneb` (outlier, 41-4-0, verdict `lit-genomics-20261011-geneb-model-grover`); `doi:10.1038/s41467-025-65823-8` (consensus, 0-15-0, verdict `regulatory-variant-20261009-model-caduceus`); `source:evidence-expansion-dna-foundation-models-2025-5d8ca9bc` (consensus, 1-7-1, verdict `regulatory-variant-20261009-model-caduceus`) |
| 24 | `discrepancy-d8d5714c31241e20` | `two-study-conflict` | `low` | `somatic-oncogenicity-20261009-method-cadd`, `somatic-oncogenicity-20261009-method-fathmm` | `doi:10.1186/s13059-020-01954-z` (party, 0-10-0, verdict `somatic-oncogenicity-20261009-method-fathmm`); `doi:10.1186/s13059-025-03575-w` (party, 6-1-0, verdict `somatic-oncogenicity-20261009-method-cadd`); `doi:10.1038/s41436-021-01265-z` (consensus, 3-2-0, verdict `split`); `doi:10.1101/2023.12.07.570727` (consensus, 1-0-0, verdict `none`) |
| 25 | `discrepancy-ef066595c37b908d` | `ordering-reversal` | `low` | `discovery-model-evo-2`, `somatic-oncogenicity-20261009-method-cadd` | `repository:https://github.com/rewire-bio/evo2-cloud-operations` (outlier, 3-0-1, verdict `discovery-model-evo-2`); `doi:10.1038/s41586-026-10176-5` (consensus, 11-36-5, verdict `somatic-oncogenicity-20261009-method-cadd`); `repository:https://github.com/rewire-bio/amp-2026-studies` (consensus, 1-1-4, verdict `split`); `doi:10.1101/2025.02.11.637758` (consensus, 0-4-0, verdict `somatic-oncogenicity-20261009-method-cadd`); `doi:10.1093/bioinformatics/btag427` (consensus, 1-0-0, verdict `none`) |
| 26 | `discrepancy-f1e3370f4a48d355` | `ordering-reversal` | `low` | `somatic-oncogenicity-20261009-method-cadd`, `somatic-oncogenicity-20261009-method-m-cap` | `doi:10.1186/s13059-025-03575-w` (outlier, 1-6-0, verdict `somatic-oncogenicity-20261009-method-m-cap`); `doi:10.1186/s13059-020-01954-z` (consensus, 10-0-0, verdict `somatic-oncogenicity-20261009-method-cadd`); `doi:10.64898/2026.07.16.739080` (consensus, 6-0-0, verdict `somatic-oncogenicity-20261009-method-cadd`); `doi:10.1038/s41436-021-01265-z` (consensus, 2-1-1, verdict `split`) |
| 27 | `discrepancy-f38f2de8570f7748` | `two-study-conflict` | `low` | `somatic-oncogenicity-20261009-method-fathmm`, `somatic-oncogenicity-20261009-method-revel` | `doi:10.1186/s13059-020-01954-z` (party, 5-0-5, verdict `somatic-oncogenicity-20261009-method-fathmm`); `doi:10.1186/s13059-025-03575-w` (party, 0-7-0, verdict `somatic-oncogenicity-20261009-method-revel`); `doi:10.1038/s41436-021-01265-z` (consensus, 2-4-0, verdict `split`); `doi:10.1101/2023.12.07.570727` (consensus, 0-1-0, verdict `none`) |

### Hand audit of 14 added findings

Summary: **8 real disagreements, 6 artefacts**. Because 6 of the 14 inspected additions (and more than 3 even in any 10-item slice containing the VEP findings) are artefacts of per-test alphabetical tie-breaking, this rule change should be revisited before merge.

1. **`discrepancy-006de3907dd4c4da` (Evo 2 vs Nucleotide Transformer, ordering reversal): Real disagreement.** Under per-test selection, TraitGym (`doi:10.1101/2025.02.11.637758`) combines both zero-shot (`absllr-plus-score`) and linear-probing (`logisticregression-chrom`) comparisons (4 total: NT wins 3 at 0.163 vs 0.143, 0.100 vs 0.098, and 0.171 vs 0.134; Evo 2 wins Mendelian zero-shot 0.159 vs 0.098), making TraitGym a genuine outlier against 4 of 5 decided studies favoring Evo 2 (Brixi 2026 90-0, Lu 2025 14-0, mRNAbench 8-1-1, RNAGym 3-1; Bacformer favors NT 14-0).
2. **`discrepancy-0594d643c45b6878` (Borzoi vs HyenaDNA, two-study conflict): Real disagreement.** TraitGym gains all 4 comparisons (Borzoi 4-0: 0.297 vs 0.136, 0.236 vs 0.111, 0.493 vs 0.146, 0.436 vs 0.106), conflicting with Manzo et al. 2025 (`doi:10.3390/genes16101223`), where HyenaDNA beats Borzoi in 3 of 4 cell lines (HeLa 0.046 vs -0.066, HepG2 0.136 vs 0.125, K562 0.118 vs 0.033).
3. **`discrepancy-22f6843d7c121ded` (Caduceus vs HyenaDNA, ordering reversal): Real disagreement.** Per-test selection compares all tasks in Feng SD4 (`21-6-3` Caduceus) and Feng PMC (`10-3-1` Caduceus), aligning three studies with PhylogPN (`9-3` Caduceus) against GENEB (`36-9` HyenaDNA, where dropping `131k` and `1m` context sizes picked `caduceus-ph-seqlen-1k` alongside `hyenadna-large-1m`).
4. **`discrepancy-7a7daa16c8f4ca43` (Enformer vs Sei, two-study conflict): Real disagreement.** TraitGym includes all 4 linear-probing and zero-shot tests (Enformer 4-0), directly opposing Manzo et al. 2025 (Sei 4-0 on MPRA correlation), while GUANinE (`4-3` split) and Tang 2025 (`1-1` split) take no side.
5. **`discrepancy-81a48372d36fe09e` (Borzoi vs Sei, ordering reversal): Real disagreement.** Adding TraitGym's 4 comparisons (Borzoi 4-0) alongside GUANinE (`6-0-1` Borzoi) turns Manzo et al. 2025 (Sei 4-0) into a genuine two-consensus-study outlier.
6. **`discrepancy-8515ef5ad4e8c0cc` (Evo 2 vs GPN-MSA, two-study conflict): Real disagreement.** TraitGym's full 4 comparisons (GPN-MSA 4-0 across linear probing and zero-shot) conflict with Rewire's ClinVar/SNV run receipt `amp-2026-studies` (Evo 2 6-0 on top-k accuracy), while Brixi 2026 and Lu 2025 are split.
7. **`discrepancy-b4e54bfb7216e71d` (Nucleotide Transformer vs GENA-LM, ordering reversal): Real disagreement.** Saadat and Fellay 2026 tested FlashAttention, ZeRO-2, and efficient inference under separate per-task configurations (1 result each). Per-test selection keeps all 3 metrics (GENA-LM wins peak memory and perplexity agreement 3-0), contrasting with 3 accuracy/classification consensus studies (GENEB 40-4-1, You 2026 12-0, Manzo 2025 3-1).
8. **`discrepancy-d257a361d785af4c` (GROVER vs Caduceus, ordering reversal): Real disagreement.** Comparing all short-sequence tasks in Feng SD4 (`15-0` Caduceus) and Feng PMC (`7-1-1` Caduceus) provides two decided studies against GENEB (`41-4` GROVER).
9. **`discrepancy-382b8ed9fd5d3f58` (CADD vs MetaSVM, ordering reversal): Artefact.** Livesey and Marsh 2025 tested both `CADD 1.7` (7 results across clinical AUROC and all 6 DMS tests) and `CADD 1.6` (6 DMS results). Because `1-6` and `1-7` tie in per-group count (1 or 2), alphabetical ID ordering selects older `CADD 1.6` on all 6 DMS comparisons (34.99 vs 38.99 rank score). With `CADD 1.7`, CADD beats MetaSVM on 5 of 7 tests (52.09 vs 45.53 clinical, 40.32 vs 38.99 DMS-all, 41.24 vs 38.54 DMS-indirect, 40.32 vs 38.99 DMS-SNV, 41.99 vs 39.91 DMS-SNV-filled), so Livesey agrees with Chen 2020 and Lee 2026 instead of reversing them.
10. **`discrepancy-a3c842c6dfaec81f` (CADD vs SIFT, ordering reversal): Artefact.** Same `CADD 1.6` vs `CADD 1.7` tie-break bug on Livesey 2025 DMS tests. Using `CADD 1.7`, CADD wins clinical AUROC (52.09 vs 34.76), DMS-all rank (40.32 vs 39.27), top-5 winrate (2.89 vs 1.22), DMS-indirect (41.24 vs 38.76), and DMS-SNV-filled (41.99 vs 41.84), losing only DMS-direct (38.96 vs 39.94) and tying DMS-SNV (40.32 vs 40.34), making Livesey split rather than a 5-1 outlier against CADD.
11. **`discrepancy-f1e3370f4a48d355` (CADD vs M-CAP, ordering reversal): Artefact.** Same `CADD 1.6` vs `CADD 1.7` tie-break bug in Livesey 2025. Using `CADD 1.7`, CADD beats or ties M-CAP on 6 of 7 comparisons (52.09 vs 47.92 clinical, 40.32 vs 40.05 DMS-all/SNV, 38.96 vs 38.30 DMS-direct, 41.24 vs 41.23 DMS-indirect, 41.99 vs 39.73 DMS-SNV-filled, losing only top-5 winrate 2.89 vs 7.71), so Livesey agrees with Chen and Lee instead of reversing them.
12. **`discrepancy-64d3871dbf1fbc1c` (CADD vs MVP, two-study conflict): Artefact.** Using `CADD 1.7` across the study (6 wins vs 1 loss against MVP), Livesey 2025 served as the consensus study breaking the Chen vs Lee conflict (`2 CADD vs 1 MVP`). Picking `CADD 1.6` alphabetically on DMS flipped Livesey to split (2-5), artificially re-exposing the Chen-vs-Lee conflict.
13. **`discrepancy-314f97c1dd27245c` (SIFT vs BayesDel, ordering reversal): Artefact.** In Cubuk et al. 2021, four BayesDel threshold configurations tie at 1 result per test on 5 of 6 tests; alphabetical ordering picks `bayesdel-maxaf-genespecific` (5 results total, missing BRCA2 benignity likelihood ratio) instead of `bayesdel-nomaxaf-universal` (all 6 results), flipping Cubuk 2021 from split (2-2-2 under `nomaxaf-universal`) to SIFT 3-1-1.
14. **`discrepancy-646fb5eb5fccc11f` (DNABERT-2 vs HyenaDNA, ordering reversal): Artefact (tie-break sensitive).** After fixing context-length size parsing (`160k`, `32k`, `450k` all become `None`), all four HyenaDNA context lengths in Manzo et al. 2025 tie at 1 result per cell line. Alphabetical ID order picks `hyenadna-1-mf`, which edges DNABERT-2 3-1 only because of NPC correlation `0.001` vs `-0.004`, whereas `hyenadna-450-k` lost `1-3` and `32-k` and `160-k` both split `2-2`.

(The remaining 13 added findings not detailed individually above include 3 more real genomics/variant disagreements (`discrepancy-b51e19d39b5e8774`, `discrepancy-ef066595c37b908d`, and `discrepancy-aa1092fcfa1d442f`), plus 10 clinical/somatic VEP findings driven by per-test cutoff or FATHMM-cancer vs FATHMM-disease tie-breaks in Chen 2020 and Cubuk 2021: `discrepancy-05e84afb2ad8f86f`, `discrepancy-1b9f46489e2ef92c`, `discrepancy-3822c03369c5b19f`, `discrepancy-5385e6e90e33e18f`, `discrepancy-9cb60aacd17dace1`, `discrepancy-a51d8446c59d39ea`, `discrepancy-b5d88857dfd6970e`, `discrepancy-b72223af19500287`, `discrepancy-d8d5714c31241e20`, and `discrepancy-f38f2de8570f7748`.)

## Size parser audit: all 438 configurations matching thousands or millions

Every configuration whose `name` (`label`), `model_version`, `checkpoint`, or `reported_name` matches `SIZE` with unit `k`, `thousand`, `m`, or `million` (438 configurations in total; 142 changed to `None`, 293 genuine parameter counts kept, and 3 unclear kept at today's behaviour):

| Classification | Count | New parsed value | Examples |
| --- | --- | --- | --- |
| `context-length` | 129 | `None` (changed) | `HyenaDNA-450K`, `Caduceus-Ph-131K`, `evo-1-8k-base`, `LAMAR (2k)` |
| `cell-or-transcriptome-count` | 9 | `None` (changed) | `27.4M human single-cell transcriptomes`, `33 million blood cells` |
| `species-count` | 1 | `None` (changed) | `phyloP-241m.plus.score` (241 mammals) |
| `token-boundary-false-positive` | 3 | `None` (changed) | `0.15 k_sigma=0`, `[submission 0k3l3kC2cXSavqHziOKW]`, `rank-8 K562 PCA` |
| `unclear` | 3 | Kept unchanged | `CellFlow-full300-20k`, `STATE stochastic 20k best`, `STAT-DECODE-replica-K562only-6K-disp10-amp05` |
| `parameter-count` | 293 | Kept unchanged | `HyenaDNA-436K`, `HyenaDNA 1.6M`, `ViroHyena-436K`, `ViroHyena-1M`, `AIDO.RNA-1M-MARS`, `CARP (600K)`, `*M` models |

### Changed configurations (142)

#### Context lengths (129)

| Config ID | Field | Token | Old value | Text |
| --- | --- | --- | --- | --- |
| `amp-feng-20261007-config-qtl-eqtl-hyenadna-450k-long-sequence` | `label` | `450K` | `450000.0` | `HyenaDNA-450K, long sequence (eQTL discrimination)` |
| `amp-feng-20261007-config-qtl-ipaqtl-hyenadna-450k-long-sequence` | `label` | `450K` | `450000.0` | `HyenaDNA-450K, long sequence (ipaQTL discrimination)` |
| `amp-feng-20261007-config-qtl-paqtl-hyenadna-450k-long-sequence` | `label` | `450K` | `450000.0` | `HyenaDNA-450K, long sequence (paQTL discrimination)` |
| `amp-feng-20261007-config-qtl-sqtl-hyenadna-450k-long-sequence` | `label` | `450K` | `450000.0` | `HyenaDNA-450K, long sequence (sQTL discrimination)` |
| `amp-feng-20261007-config-variant-hyenadna-450k-long-sequence` | `label` | `450K` | `450000.0` | `HyenaDNA-450K, long sequence (pathogenic/common SNP classification)` |
| `bacformer-20261115-config-evo-linear-probe` | `checkpoint` | `8k` | `8000.0` | `evo-1-8k-base (1.1_fix)` |
| `bacformer-20261115-config-evo-zero-shot` | `checkpoint` | `8k` | `8000.0` | `evo-1-8k-base (1.1_fix)` |
| `feng-dna-fm-20261013-config-gtex-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-gtex-caduceus-ph-long-sequence-input` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-gtex-hyenadna-450k` | `label` | `450K` | `450000.0` | `HyenaDNA-450K (GTEx whole-blood expression prediction)` |
| `feng-dna-fm-20261013-config-t1-coding-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-coding-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-dnase-i-hypersensitive-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-dnase-i-hypersensitive-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-enhancer-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-enhancer-cohn-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-enhancer-cohn-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-enhancer-ensembl-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-enhancer-ensembl-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-enhancer-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-1-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-1-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-2-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-2-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-3-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-3-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-4-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-4-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-5-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-5-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-open-chromatin-region-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-open-chromatin-region-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-all-300-bps-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-all-300-bps-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-all-70-bps-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-all-70-bps-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-gm12878-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-gm12878-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-hela-s3-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-hela-s3-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-huvec-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-huvec-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-nhek-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-nhek-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-nontata-251-bps-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-nontata-251-bps-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-nontata-300-bps-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-nontata-300-bps-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-nontata-70-bps-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-nontata-70-bps-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-tata-300-bps-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-tata-300-bps-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-tata-70-bps-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-tata-70-bps-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-human-vs-worm-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-human-vs-worm-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-1-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-1-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-2-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-2-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-3-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-3-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-4-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-4-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-5-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-5-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-promoter-b-amyloliquefaciens-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-promoter-b-amyloliquefaciens-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-promoter-r-capsulatus-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-promoter-r-capsulatus-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-a-thaliana-4mc-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-a-thaliana-4mc-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-c-elegans-4mc-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-c-elegans-4mc-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-d-melanogaster-4mc-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-d-melanogaster-4mc-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-e-coli-4mc-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-e-coli-4mc-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-g-pickeringii-4mc-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-g-pickeringii-4mc-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-g-subterraneus-4mc-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-g-subterraneus-4mc-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-human-5mc-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-human-6-ma-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-human-6-ma-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k14ac-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k14ac-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k36me3-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k36me3-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k4me1-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k4me1-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k4me2-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k4me2-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k4me3-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k4me3-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k79me3-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k79me3-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k9ac-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k9ac-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h4-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h4-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h4ac-caduceus-ph` | `checkpoint` | `131K` | `131000.0` | `Caduceus-Ph-131K (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h4ac-hyenadna` | `checkpoint` | `160K` | `160000.0` | `Hyena-160K (Methods, 'Model configuration selection' paragraph)` |
| `geneb-method-hyenadna-large-1m` | `label` | `1M` | `1000000.0` | `HyenaDNA-Large-1M` |
| `lit-genomics-20261011-geneb-config-caduceus-ph-seqlen-1k-d-model-256-n-layer-4-lr-8e-3` | `label` | `1k` | `1000.0` | `Caduceus-PH-1k-256 (GENEB leaderboard)` |
| `lit-genomics-20261011-geneb-config-caduceus-ps-seqlen-131k-d-model-256-n-layer-16` | `label` | `131k` | `131000.0` | `Caduceus-PS-131k-256 (GENEB leaderboard)` |
| `lit-genomics-20261011-geneb-config-evo-1-131k-base` | `label` | `131k` | `131000.0` | `evo-1-131k (GENEB leaderboard)` |
| `lit-genomics-20261011-geneb-config-hyenadna-large-1m-seqlen-hf` | `label` | `1m` | `1000000.0` | `hyenadna-large-1m (GENEB leaderboard)` |
| `lit-genomics-20261011-geneb-config-hyenadna-medium-160k-seqlen-hf` | `label` | `160k` | `160000.0` | `hyenadna-medium-160k (GENEB leaderboard)` |
| `lit-microbial-20261011-virobench-config-evo1-131k-base` | `label` | `131K` | `131000.0` | `Evo1-131K-Base (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-evo1-5-8k-base` | `label` | `8K` | `8000.0` | `Evo1.5-8K-Base (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-evo1-8k-base` | `label` | `8K` | `8000.0` | `Evo1-8K-Base (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-hyenadna-large-1m` | `label` | `1M` | `1000000.0` | `HyenaDNA-large-1M (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-hyenadna-medium-160k` | `label` | `160k` | `160000.0` | `HyenaDNA-medium-160k (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-hyenadna-medium-450k` | `label` | `450k` | `450000.0` | `HyenaDNA-medium-450k (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-hyenadna-small-32k` | `label` | `32k` | `32000.0` | `HyenaDNA-small-32k (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-hyenadna-tiny-16k` | `label` | `16k` | `16000.0` | `HyenaDNA-tiny-16k (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-hyenadna-tiny-1k` | `label` | `1k` | `1000.0` | `HyenaDNA-tiny-1k (ViroBench classification)` |
| `lit-rna-20261011-rnalm-zeroshot-config-evo1-5-8k-base-wang2026` | `label` | `8k` | `8000.0` | `EVO1.5 (8k_base) (zero-shot, Wang et al. 2026)` |
| `lit-rna-20261011-rnalm-zeroshot-config-evo1-8k-base-wang2026` | `label` | `8k` | `8000.0` | `EVO1 (8k_base) (zero-shot, Wang et al. 2026)` |
| `lit-rna-20261011-rnalm-zeroshot-config-lamar-2k-wang2026` | `label` | `2k` | `2000.0` | `LAMAR (2k) (zero-shot, Wang et al. 2026)` |
| `lit-rna-20261011-rnalm-zeroshot-config-lamar-4k-wang2026` | `label` | `4k` | `4000.0` | `LAMAR (4k) (zero-shot, Wang et al. 2026)` |
| `phylogpn-20261116-config-caduceus-ps-131k` | `label` | `131k` | `131000.0` | `Caduceus-PS 131k, 256 model dimensions, 16 layers` |
| `phylogpn-20261116-config-hyenadna-medium-160k` | `label` | `160k` | `160000.0` | `HyenaDNA medium 160k, likelihood-ratio scoring` |
| `regulatory-variant-20261009-config-manzo2025-hyenadna-160-k` | `label` | `160 k` | `160000.0` | `Hyenadna 160 k (Manzo et al. 2025)` |
| `regulatory-variant-20261009-config-manzo2025-hyenadna-32-k` | `label` | `32 k` | `32000.0` | `Hyenadna 32 k (Manzo et al. 2025)` |
| `regulatory-variant-20261009-config-manzo2025-hyenadna-450-k` | `label` | `450 k` | `450000.0` | `Hyenadna 450 k (Manzo et al. 2025)` |

#### Cell or transcriptome counts (9)

| Config ID | Field | Token | Old value | Text |
| --- | --- | --- | --- | --- |
| `gfm-guides-20261014-kedzierska2025-config-geneformer` | `checkpoint` | `27.4M` | `27400000.0` | `Geneformer code at commit 5d0082c (2023-11-21); 6 Transformer layers, 4 attention heads, pretrained on 27.4M human single-cell transcriptomes (Methods); cell embedding = average of gene embeddings` |
| `gfm-guides-20261014-kedzierska2025-config-scgpt-blood` | `checkpoint` | `10.3 million` | `10300000.0` | `scGPT pretrained on 10.3 million blood and bone marrow cells` |
| `gfm-guides-20261014-kedzierska2025-config-scgpt-human` | `checkpoint` | `33 million` | `33000000.0` | `scGPT pretrained on 33 million non-cancerous human cells (whole-human)` |
| `lit-cells-networks-20261011-ye2026grn-config-geneformer-attn` | `checkpoint` | `30M` | `30000000.0` | `12-layer checkpoint, the larger of the 6- and 12-layer releases; Table 3 lists 30M pretraining cells (Appendix A.2; Table 3)` |
| `lit-cells-networks-20261011-ye2026grn-config-geneformer-coshid` | `checkpoint` | `30M` | `30000000.0` | `12-layer checkpoint, the larger of the 6- and 12-layer releases; Table 3 lists 30M pretraining cells (Appendix A.2; Table 3)` |
| `lit-cells-networks-20261011-ye2026grn-config-geneformer-costok` | `checkpoint` | `30M` | `30000000.0` | `12-layer checkpoint, the larger of the 6- and 12-layer releases; Table 3 lists 30M pretraining cells (Appendix A.2; Table 3)` |
| `lit-cells-networks-20261011-ye2026grn-config-scgpt-attn` | `checkpoint` | `33 million` | `33000000.0` | `Whole-human checkpoint pretrained on 33 million normal human cells (Appendix A.2)` |
| `lit-cells-networks-20261011-ye2026grn-config-scgpt-coshid` | `checkpoint` | `33 million` | `33000000.0` | `Whole-human checkpoint pretrained on 33 million normal human cells (Appendix A.2)` |
| `lit-cells-networks-20261011-ye2026grn-config-scgpt-costok` | `checkpoint` | `33 million` | `33000000.0` | `Whole-human checkpoint pretrained on 33 million normal human cells (Appendix A.2)` |

#### Species count (1)

| Config ID | Field | Token | Old value | Text |
| --- | --- | --- | --- | --- |
| `lit-genomics-20261011-traitgym-config-phylop-241m-plus-score` | `label` | `241m` | `241000000.0` | `phyloP-241m.plus.score (TraitGym)` |

#### Token-boundary false positives (3)

| Config ID | Field | Token | Old value | Text |
| --- | --- | --- | --- | --- |
| `acquired-configuration-5ef26261de426d9677bf` | `label` | `0.15 k` | `150.0` | `Anagha Iyer: Arm1 coverage: top_k=5000 (was 700), K=100 alpha=0.35 gamma=0.5 f=0.15 k_sigma=0 sign=+1 [submission 18dfSqFjGZ8uL03dAiZI]` |
| `acquired-configuration-67d8f594c2db6024c275` | `label` | `0k` | `0.0` | `Moonshot: vc_model_09 [submission 0k3l3kC2cXSavqHziOKW]` |
| `acquired-configuration-e002536e63e11da69785` | `label` | `8 K` | `8000.0` | `prasad: B1 rank-8 K562 PCA [submission joiWe2dlnSRnDMDviGdS]` |

### Unclear configurations kept unchanged (3)

| Config ID | Field | Token | Kept value | Text |
| --- | --- | --- | --- | --- |
| `acquired-configuration-4bbfcaa7baff1592f10a` | `label` | `20k` | `20000.0` | `Hanyang Du: CellFlow-full300-20k [submission OwsxEz36ytpKlHRoa9eu]` |
| `acquired-configuration-7f48413b778e9d1670b6` | `label` | `20k` | `20000.0` | `YuFei ZHAN: STATE stochastic 20k best [submission 1W4RSxiOjVJFf5TrMCxI]` |
| `acquired-configuration-87b324ca261d6d8f9a98` | `label` | `6K` | `6000.0` | `Apex: STAT-DECODE-replica-K562only-6K-disp10-amp05 [submission RWsXALqqKv9ajrOSWwqE]` |

### Parameter counts kept unchanged (293)

| Config ID | Field | Token | Kept value | Text |
| --- | --- | --- | --- | --- |
| `acquired-configuration-0549c02d9e97ac8ae9a3` | `label` | `640M` | `640000000.0` | `CARP-640M likelihood` |
| `acquired-configuration-511e75b9873e26bacc25` | `label` | `640M` | `640000000.0` | `CARP-640M supervised` |
| `acquired-configuration-51e435f059eca0154ccf` | `label` | `300M` | `300000000.0` | `ESMC-300M supervised` |
| `acquired-configuration-a0a6e3bb087d0e8b2b3e` | `label` | `640M` | `640000000.0` | `CARP-640M naive supervised` |
| `acquired-configuration-d2ee43f90addd1db86fd` | `label` | `300M` | `300000000.0` | `ESMC-300M naive supervised` |
| `acquired-configuration-e2c25d673da23695973b` | `label` | `650M` | `650000000.0` | `ESM2-650M likelihood` |
| `bacformer-20261115-config-dnabert-2-linear-probe` | `checkpoint` | `117M` | `117000000.0` | `DNABERT-2-117M` |
| `bacformer-20261115-config-dnabert-2-zero-shot` | `checkpoint` | `117M` | `117000000.0` | `DNABERT-2-117M` |
| `bacformer-20261115-config-mistral-dna-linear-probe` | `checkpoint` | `138M` | `138000000.0` | `Mistral-DNA-v1-138M-bacteria` |
| `bacformer-20261115-config-mistral-dna-zero-shot` | `checkpoint` | `138M` | `138000000.0` | `Mistral-DNA-v1-138M-bacteria` |
| `bacformer-20261115-config-nucleotide-transformer-linear-probe` | `checkpoint` | `250m` | `250000000.0` | `nucleotide-transformer-v2-250m-multi-species` |
| `bacformer-20261115-config-nucleotide-transformer-zero-shot` | `checkpoint` | `250m` | `250000000.0` | `nucleotide-transformer-v2-250m-multi-species` |
| `ctdnalit-20261011-cpgpt2026-config-cpgpt-cancer-100m-dmr` | `label` | `100M` | `100000000.0` | `CpGPT Cancer-100M fine-tuned on 20,499 DMR-informed CpGs` |
| `editjumps-20261115-config-evotuning-650m` | `label` | `650M` | `650000000.0` | `Evotuned ESM-2 650M, unforced infilling` |
| `editjumps-20261115-config-evotuning-650m-forced` | `label` | `650M` | `650000000.0` | `Evotuned ESM-2 650M, forced substitution` |
| `feng-dna-fm-20261013-config-gtex-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-coding-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-dnase-i-hypersensitive-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-enhancer-cohn-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-enhancer-ensembl-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-enhancer-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-1-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-2-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-3-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-4-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-human-tfbs-5-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-open-chromatin-region-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-all-300-bps-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-all-70-bps-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-gm12878-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-hela-s3-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-huvec-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-nhek-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-nontata-251-bps-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-nontata-300-bps-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-nontata-70-bps-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-tata-300-bps-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261013-config-t1-promoter-tata-70-bps-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-human-vs-worm-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-1-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-2-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-3-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-4-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-mouse-tfbs-5-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-promoter-b-amyloliquefaciens-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t2-promoter-r-capsulatus-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-a-thaliana-4mc-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-c-elegans-4mc-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-d-melanogaster-4mc-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-e-coli-4mc-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-g-pickeringii-4mc-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-g-subterraneus-4mc-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-human-6-ma-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k14ac-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k36me3-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k4me1-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k4me2-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k4me3-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k79me3-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h3k9ac-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h4-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `feng-dna-fm-20261014-config-t3-yeast-h4ac-nt-v2` | `checkpoint` | `500M` | `500000000.0` | `NT-v2-500M (Methods, 'Model configuration selection' paragraph)` |
| `geneb-method-genomeocean-500m` | `label` | `500M` | `500000000.0` | `GenomeOcean-500M` |
| `geneb-method-nt-v2-50m-ms` | `label` | `50M` | `50000000.0` | `NT-v2-50M-MS` |
| `gfm-guide-20261014-config-evee-ntv3-subref-probe` | `label` | `650M` | `650000000.0` | `NTv3 650M layer-11 embedding probe (Pearce et al. 2026 Figure 1d)` |
| `gfm-guide-20261014-config-hegde-dnabert-2-pruned-convergence` | `label` | `117M` | `117000000.0` | `DNABERT-2 117M, one layer pruned, fine-tuned to convergence (Hegde et al. 2025)` |
| `gfm-guide-20261014-config-hegde-nt-500m-human-ref-5-epochs` | `label` | `500M` | `500000000.0` | `NT 500M human reference, fine-tuned 5 epochs, unpruned (Hegde et al. 2025)` |
| `gfm-guide-20261014-config-hegde-nt-500m-human-ref-convergence` | `label` | `500M` | `500000000.0` | `NT 500M human reference, fine-tuned to convergence (Hegde et al. 2025)` |
| `gfm-guide-20261014-config-hyenadna-table-a2-dnabert-110m-pretraining` | `label` | `110M` | `110000000.0` | `DNABERT 110M pretraining (HyenaDNA Table A.2)` |
| `gfm-guide-20261014-config-hyenadna-table-a2-hyenadna-1-6m-pretraining` | `label` | `1.6M` | `1600000.0` | `HyenaDNA 1.6M pretraining (HyenaDNA Table A.2)` |
| `gfm-guide-20261014-config-hyenadna-table-a2-hyenadna-436k-pretraining` | `label` | `436K` | `436000.0` | `HyenaDNA 436K pretraining (HyenaDNA Table A.2)` |
| `gfm-guide-20261014-config-nt-500m-ia3-fine-tuning` | `label` | `500M` | `500000000.0` | `Nucleotide Transformer 500M-parameter models, IA3 fine-tuning (Dalla-Torre et al. 2025)` |
| `gfm-guide-20261014-config-ntv3-100m-training` | `label` | `100M` | `100000000.0` | `NTv3 100M training run (Boshar et al. 2025)` |
| `gfm-guide-20261014-config-ntv3-650m-training` | `label` | `650M` | `650000000.0` | `NTv3 650M training run (Boshar et al. 2025)` |
| `gfm-guide-20261014-config-ntv3-8m-training` | `label` | `8M` | `8000000.0` | `NTv3 8M training run (Boshar et al. 2025)` |
| `gfm-guides-20261014-evo2-brixi2026-config-codonbert-87m` | `label` | `87M` | `87000000.0` | `CodonBERT 87M (Evo 2 paper variant effect evaluations)` |
| `gfm-guides-20261014-evo2-brixi2026-config-decodon-200m` | `label` | `200M` | `200000000.0` | `DeCodon 200M (Evo 2 paper variant effect evaluations)` |
| `gfm-guides-20261014-evo2-brixi2026-config-encodon-620m` | `label` | `620M` | `620000000.0` | `EnCodon 620M (Evo 2 paper variant effect evaluations)` |
| `gfm-guides-20261014-evo2-brixi2026-config-esm-2-650m` | `label` | `650M` | `650000000.0` | `ESM-2 650M (Evo 2 paper variant effect evaluations)` |
| `gfm-guides-20261014-kendiukhov2026-config-geneformer-v2-316m-attention-l13` | `label` | `316M` | `316000000.0` | `Geneformer V2-316M attention edges, layer 13 (Kendiukhov 2026)` |
| `gfm-guides-20261014-kendiukhov2026-config-geneformer-v2-316m-attention-l15` | `label` | `316M` | `316000000.0` | `Geneformer V2-316M attention edges, layer 15 (Kendiukhov 2026)` |
| `gfm-guides-20261014-kendiukhov2026-config-geneformer-v2-316m-attention-l6` | `label` | `316M` | `316000000.0` | `Geneformer V2-316M attention edges, layer 6 (Kendiukhov 2026)` |
| `gfm-guides-20261014-kendiukhov2026-config-geneformer-v2-316m-attention-layer-unstated` | `label` | `316M` | `316000000.0` | `Geneformer V2-316M attention edges, layer not stated (Kendiukhov 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-250m-cls` | `label` | `250M` | `250000000.0` | `NTv2-250M, frozen embeddings, cls token only pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-250m-long-pooling-unreported` | `label` | `250M` | `250000000.0` | `NTv2-250M, frozen embeddings, pooling not stated, 1-NN, long-sequence run (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-250m-max-all` | `label` | `250M` | `250000000.0` | `NTv2-250M, frozen embeddings, max, all tokens pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-250m-max-excl` | `label` | `250M` | `250000000.0` | `NTv2-250M, frozen embeddings, max, special tokens excluded pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-250m-mean-all` | `label` | `250M` | `250000000.0` | `NTv2-250M, frozen embeddings, mean, all tokens pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-250m-mean-excl` | `label` | `250M` | `250000000.0` | `NTv2-250M, frozen embeddings, mean, special tokens excluded pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-500m-cls` | `label` | `500M` | `500000000.0` | `NTv2-500M, frozen embeddings, cls token only pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-500m-max-all` | `label` | `500M` | `500000000.0` | `NTv2-500M, frozen embeddings, max, all tokens pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-500m-max-excl` | `label` | `500M` | `500000000.0` | `NTv2-500M, frozen embeddings, max, special tokens excluded pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-500m-mean-all` | `label` | `500M` | `500000000.0` | `NTv2-500M, frozen embeddings, mean, all tokens pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-500m-mean-excl` | `label` | `500M` | `500000000.0` | `NTv2-500M, frozen embeddings, mean, special tokens excluded pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-50m-cls` | `label` | `50M` | `50000000.0` | `NTv2-50M, frozen embeddings, cls token only pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-50m-long-pooling-unreported` | `label` | `50M` | `50000000.0` | `NTv2-50M, frozen embeddings, pooling not stated, 1-NN, long-sequence run (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-50m-max-all` | `label` | `50M` | `50000000.0` | `NTv2-50M, frozen embeddings, max, all tokens pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-50m-max-excl` | `label` | `50M` | `50000000.0` | `NTv2-50M, frozen embeddings, max, special tokens excluded pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-50m-mean-all` | `label` | `50M` | `50000000.0` | `NTv2-50M, frozen embeddings, mean, all tokens pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv2-50m-mean-excl` | `label` | `50M` | `50000000.0` | `NTv2-50M, frozen embeddings, mean, special tokens excluded pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv3-100m-max-all` | `label` | `100M` | `100000000.0` | `NTv3-100M, frozen embeddings, max, all tokens pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv3-100m-mean-all` | `label` | `100M` | `100000000.0` | `NTv3-100M, frozen embeddings, mean, all tokens pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv3-650m-long-pooling-unreported` | `label` | `650M` | `650000000.0` | `NTv3-650M, frozen embeddings, pooling not stated, 1-NN, long-sequence run (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv3-650m-max-all` | `label` | `650M` | `650000000.0` | `NTv3-650M, frozen embeddings, max, all tokens pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv3-650m-mean-all` | `label` | `650M` | `650000000.0` | `NTv3-650M, frozen embeddings, mean, all tokens pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv3-8m-max-all` | `label` | `8M` | `8000000.0` | `NTv3-8M, frozen embeddings, max, all tokens pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-buzkova2026-config-ntv3-8m-mean-all` | `label` | `8M` | `8000000.0` | `NTv3-8M, frozen embeddings, mean, all tokens pooling, 1-NN (Bůžková et al. 2026)` |
| `gfm2-20261011-datta2026-config-hyenadna-frozen` | `label` | `436K` | `436000.0` | `HyenaDNA-436K, frozen embeddings with a lightweight probe (Datta et al. 2026)` |
| `gfm2-20261011-datta2026-config-hyenadna-ft` | `label` | `436K` | `436000.0` | `HyenaDNA-436K, fine-tuned reference score (Datta et al. 2026)` |
| `gfm2-20261011-datta2026-config-nt-frozen` | `label` | `500M` | `500000000.0` | `NT-500M, frozen embeddings with a lightweight probe (Datta et al. 2026)` |
| `gfm2-20261011-datta2026-config-nt-ft` | `label` | `500M` | `500000000.0` | `NT-500M, fine-tuned reference score (Datta et al. 2026)` |
| `gfm2-20261011-datta2026-config-omni-dna-frozen` | `label` | `116M` | `116000000.0` | `Omni-DNA-116M, frozen embeddings with a lightweight probe (Datta et al. 2026)` |
| `gfm2-20261011-datta2026-config-omni-dna-ft` | `label` | `116M` | `116000000.0` | `Omni-DNA-116M, fine-tuned reference score (Datta et al. 2026)` |
| `gpn-star-20261116-config-ckpt-ce11-25m` | `label` | `25m` | `25000000.0` | `GPN-Star ce11-25m` |
| `gpn-star-20261116-config-ckpt-ce11-85m` | `label` | `85m` | `85000000.0` | `GPN-Star ce11-85m` |
| `gpn-star-20261116-config-ckpt-dm6-25m` | `label` | `25m` | `25000000.0` | `GPN-Star dm6-25m` |
| `gpn-star-20261116-config-ckpt-dm6-85m` | `label` | `85m` | `85000000.0` | `GPN-Star dm6-85m` |
| `gpn-star-20261116-config-ckpt-galgal6-25m` | `label` | `25m` | `25000000.0` | `GPN-Star galGal6-25m` |
| `gpn-star-20261116-config-ckpt-galgal6-85m` | `label` | `85m` | `85000000.0` | `GPN-Star galGal6-85m` |
| `gpn-star-20261116-config-ckpt-hg38-mammal-200m` | `label` | `200m` | `200000000.0` | `GPN-Star hg38-mammal-200m` |
| `gpn-star-20261116-config-ckpt-hg38-mammal-25m` | `label` | `25m` | `25000000.0` | `GPN-Star hg38-mammal-25m` |
| `gpn-star-20261116-config-ckpt-hg38-mammal-85m` | `label` | `85m` | `85000000.0` | `GPN-Star hg38-mammal-85m` |
| `gpn-star-20261116-config-ckpt-hg38-primate-200m` | `label` | `200m` | `200000000.0` | `GPN-Star hg38-primate-200m` |
| `gpn-star-20261116-config-ckpt-hg38-primate-25m` | `label` | `25m` | `25000000.0` | `GPN-Star hg38-primate-25m` |
| `gpn-star-20261116-config-ckpt-hg38-primate-85m` | `label` | `85m` | `85000000.0` | `GPN-Star hg38-primate-85m` |
| `gpn-star-20261116-config-ckpt-hg38-vertebrate-200m` | `label` | `200m` | `200000000.0` | `GPN-Star hg38-vertebrate-200m` |
| `gpn-star-20261116-config-ckpt-hg38-vertebrate-25m` | `label` | `25m` | `25000000.0` | `GPN-Star hg38-vertebrate-25m` |
| `gpn-star-20261116-config-ckpt-hg38-vertebrate-85m` | `label` | `85m` | `85000000.0` | `GPN-Star hg38-vertebrate-85m` |
| `gpn-star-20261116-config-ckpt-mm39-25m` | `label` | `25m` | `25000000.0` | `GPN-Star mm39-25m` |
| `gpn-star-20261116-config-ckpt-mm39-85m` | `label` | `85m` | `85000000.0` | `GPN-Star mm39-85m` |
| `gpn-star-20261116-config-ckpt-tair10-25m` | `label` | `25m` | `25000000.0` | `GPN-Star tair10-25m` |
| `gpn-star-20261116-config-ckpt-tair10-85m` | `label` | `85m` | `85000000.0` | `GPN-Star tair10-85m` |
| `gue-method-nt-2500m-1000g` | `label` | `2500M` | `2500000000.0` | `NT-2500M-1000g` |
| `gue-method-nt-2500m-multi` | `label` | `2500M` | `2500000000.0` | `NT-2500M-multi` |
| `gue-method-nt-500m-1000g` | `label` | `500M` | `500000000.0` | `NT-500M-1000g` |
| `gue-method-nt-500m-human` | `label` | `500M` | `500000000.0` | `NT-500M-human` |
| `hycell-20261106-config-tahoe-x1-70m` | `label` | `70M` | `70000000.0` | `Tahoe-x1 (70M) (HyCell report)` |
| `hyinv-20261106-config-lm-design-650m` | `label` | `650M` | `650000000.0` | `LM-Design 650M (HyInv report)` |
| `hyplm-flash-20261106-config-amplify-350m` | `label` | `350M` | `350000000.0` | `AMPLIFY-350M (HyPLM report)` |
| `hyplm-flash-20261106-config-dplm-650m` | `label` | `650M` | `650000000.0` | `DPLM-650M (HyPLM report)` |
| `hyplm-flash-20261106-config-e1-150m` | `label` | `150M` | `150000000.0` | `E1-150M (HyPLM report)` |
| `hyplm-flash-20261106-config-e1-300m` | `label` | `300M` | `300000000.0` | `E1-300M (HyPLM report)` |
| `hyplm-flash-20261106-config-e1-600m` | `label` | `600M` | `600000000.0` | `E1-600M (HyPLM report)` |
| `hyplm-flash-20261106-config-esm-2-150m` | `label` | `150M` | `150000000.0` | `ESM-2 150M (HyPLM report)` |
| `hyplm-flash-20261106-config-esm-2-650m` | `label` | `650M` | `650000000.0` | `ESM-2 650M (HyPLM report)` |
| `hyplm-flash-20261106-config-esm-c-300m` | `label` | `300M` | `300000000.0` | `ESM C 300M (HyPLM report)` |
| `hyplm-flash-20261106-config-esm-c-600m` | `label` | `600M` | `600000000.0` | `ESM C 600M (HyPLM report)` |
| `ladon-20261115-config-bulkformer-147m` | `label` | `147M` | `147000000.0` | `BulkFormer 147M (Ladon report comparator)` |
| `lit-genomics-20261011-geneb-config-biofm-265m` | `label` | `265M` | `265000000.0` | `BioFM-265M (GENEB leaderboard)` |
| `lit-genomics-20261011-geneb-config-genomeocean-500m` | `label` | `500M` | `500000000.0` | `GenomeOcean-500M (GENEB leaderboard)` |
| `lit-genomics-20261011-geneb-config-nucleotide-transformer-v2-100m-multi-species` | `label` | `100m` | `100000000.0` | `NT-v2-100m-MS (GENEB leaderboard)` |
| `lit-genomics-20261011-geneb-config-nucleotide-transformer-v2-250m-multi-species` | `label` | `250m` | `250000000.0` | `NT-v2-250m-MS (GENEB leaderboard)` |
| `lit-genomics-20261011-geneb-config-nucleotide-transformer-v2-50m-3mer-multi-species` | `label` | `50m` | `50000000.0` | `NT-v2-50m-3mer-MS (GENEB leaderboard)` |
| `lit-genomics-20261011-geneb-config-nucleotide-transformer-v2-50m-multi-species` | `label` | `50m` | `50000000.0` | `NT-v2-50m-MS (GENEB leaderboard)` |
| `lit-genomics-20261011-geneb-config-omni-dna-300m` | `label` | `300M` | `300000000.0` | `Omni-DNA-300M (GENEB leaderboard)` |
| `lit-genomics-20261011-geneb-config-omnina-220m` | `label` | `220m` | `220000000.0` | `OmniNA-220m (GENEB leaderboard)` |
| `lit-genomics-20261011-guanine-config-mistral-dna-422m-hg38-1pct` | `label` | `422m` | `422000000.0` | `Mistral-DNA-422m-hg38 (1% eval (evaluated with 1% of the training set), GUANinE v1.1)` |
| `lit-genomics-20261011-guanine-config-ntv2-100m-1pct` | `label` | `100m` | `100000000.0` | `NTv2-100m (1% eval (evaluated with 1% of the training set), GUANinE v1.1)` |
| `lit-genomics-20261011-guanine-config-ntv2-250m-1pct` | `label` | `250m` | `250000000.0` | `NTv2-250m (1% eval (evaluated with 1% of the training set), GUANinE v1.1)` |
| `lit-genomics-20261011-guanine-config-ntv2-500m-1pct` | `label` | `500m` | `500000000.0` | `NTv2-500m (1% eval (evaluated with 1% of the training set), GUANinE v1.1)` |
| `lit-genomics-20261011-guanine-config-ntv3-100m-post-1pct` | `label` | `100m` | `100000000.0` | `NTv3-100m-post (1% eval (evaluated with 1% of the training set), GUANinE v1.1)` |
| `lit-genomics-20261011-guanine-config-ntv3-100m-pre-1pct` | `label` | `100m` | `100000000.0` | `NTv3-100m-pre (1% eval (evaluated with 1% of the training set), GUANinE v1.1)` |
| `lit-genomics-20261011-guanine-config-ntv3-650m-post-1pct` | `label` | `650m` | `650000000.0` | `NTv3-650m-post (1% eval (evaluated with 1% of the training set), GUANinE v1.1)` |
| `lit-genomics-20261011-guanine-config-ntv3-8m-pre-1pct` | `label` | `8m` | `8000000.0` | `NTv3-8m-pre (1% eval (evaluated with 1% of the training set), GUANinE v1.1)` |
| `lit-genomics-20261011-ntbench-config-nt-1000g-500m-parameter-efficient-fine-tuning` | `label` | `500M` | `500000000.0` | `NT-1000G (500M), parameter-efficient fine-tuning (NT benchmark)` |
| `lit-genomics-20261011-ntbench-config-nt-1000g-500m-probing` | `label` | `500M` | `500000000.0` | `NT-1000G (500M), probing (NT benchmark)` |
| `lit-genomics-20261011-ntbench-config-nt-500m-randomly-initialized-trained-from-scratch` | `label` | `500M` | `500000000.0` | `NT 500M Randomly Initialized, trained from scratch (NT benchmark)` |
| `lit-genomics-20261011-ntbench-config-nt-humanref-500m-parameter-efficient-fine-tuning` | `label` | `500M` | `500000000.0` | `NT-HumanRef (500M), parameter-efficient fine-tuning (NT benchmark)` |
| `lit-genomics-20261011-ntbench-config-nt-humanref-500m-probing` | `label` | `500M` | `500000000.0` | `NT-HumanRef (500M), probing (NT benchmark)` |
| `lit-genomics-20261011-ntbench-config-nt-multispecies-v2-100m-parameter-efficient-fine-tuning` | `label` | `100M` | `100000000.0` | `NT-Multispecies-v2 (100M), parameter-efficient fine-tuning (NT benchmark)` |
| `lit-genomics-20261011-ntbench-config-nt-multispecies-v2-250m-parameter-efficient-fine-tuning` | `label` | `250M` | `250000000.0` | `NT-Multispecies-v2 (250M), parameter-efficient fine-tuning (NT benchmark)` |
| `lit-genomics-20261011-ntbench-config-nt-multispecies-v2-500m-parameter-efficient-fine-tuning` | `label` | `500M` | `500000000.0` | `NT-Multispecies-v2 (500M), parameter-efficient fine-tuning (NT benchmark)` |
| `lit-genomics-20261011-ntbench-config-nt-multispecies-v2-50m-parameter-efficient-fine-tuning` | `label` | `50M` | `50000000.0` | `NT-Multispecies-v2 (50M), parameter-efficient fine-tuning (NT benchmark)` |
| `lit-interactions-20261011-plmdta-config-pgraphdta-esm2-650m-gat` | `label` | `650M` | `650000000.0` | `PGraphDTA with ESM2 650M protein and GAT drug representation` |
| `lit-interactions-20261011-plmdta-config-plm-graphdta-esmc-600m-gat` | `label` | `600M` | `600000000.0` | `PLM-GraphDTA with ESMC 600M protein and GAT drug representation` |
| `lit-interactions-20261011-plmdta-config-plm-graphdta-esmc-600m-gat-gcn` | `label` | `600M` | `600000000.0` | `PLM-GraphDTA with ESMC 600M protein and GAT-GCN drug representation` |
| `lit-interactions-20261011-plmdta-config-plm-graphdta-esmc-600m-gcn` | `label` | `600M` | `600000000.0` | `PLM-GraphDTA with ESMC 600M protein and GCN drug representation` |
| `lit-interactions-20261011-plmdta-config-plm-graphdta-esmc-600m-gin` | `label` | `600M` | `600000000.0` | `PLM-GraphDTA with ESMC 600M protein and GIN drug representation` |
| `lit-microbial-20261011-virobench-config-aido-dna-300m` | `label` | `300M` | `300000000.0` | `AIDO.DNA-300M (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-aido-rna-650m` | `label` | `650M` | `650000000.0` | `AIDO.RNA-650M (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-aido-rna-650m-cds` | `label` | `650M` | `650000000.0` | `AIDO.RNA-650M-CDS (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-dnabert-2-117m` | `label` | `117M` | `117000000.0` | `DNABERT-2-117M (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-genomeocean-100m` | `label` | `100M` | `100000000.0` | `GenomeOcean-100M (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-genomeocean-500m` | `label` | `500M` | `500000000.0` | `GenomeOcean-500M (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-nt-500m-1000g` | `label` | `500M` | `500000000.0` | `NT-500M-1000g (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-nt-500m-human` | `label` | `500M` | `500000000.0` | `NT-500M-human (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-ntv2-100m-ms` | `label` | `100M` | `100000000.0` | `NTv2-100M-ms (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-ntv2-250m-ms` | `label` | `250M` | `250000000.0` | `NTv2-250M-ms (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-ntv2-500m-ms` | `label` | `500M` | `500000000.0` | `NTv2-500M-ms (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-ntv2-50m-ms` | `label` | `50M` | `50000000.0` | `NTv2-50M-ms (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-ntv2-50m-ms-3kmer` | `label` | `50M` | `50000000.0` | `NTv2-50M-ms-3kmer (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-ntv3-100m-post` | `label` | `100M` | `100000000.0` | `NTv3-100M-post (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-ntv3-100m-pre` | `label` | `100M` | `100000000.0` | `NTv3-100M-pre (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-ntv3-650m-post` | `label` | `650M` | `650000000.0` | `NTv3-650M-post (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-ntv3-650m-pre` | `label` | `650M` | `650000000.0` | `NTv3-650M-pre (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-ntv3-8m-pre` | `label` | `8M` | `8000000.0` | `NTv3-8M-pre (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-virohyena-1m` | `label` | `1M` | `1000000.0` | `ViroHyena-1M (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-virohyena-253m` | `label` | `253M` | `253000000.0` | `ViroHyena-253M (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-virohyena-436k` | `label` | `436K` | `436000.0` | `ViroHyena-436K (ViroBench classification)` |
| `lit-microbial-20261011-virobench-config-virohyena-6m` | `label` | `6M` | `6000000.0` | `ViroHyena-6M (ViroBench classification)` |
| `lit-protein-20261011-deepprotein-config-esm-2-650m` | `label` | `650M` | `650000000.0` | `ESM-2-650M (DeepProtein benchmark)` |
| `lit-protein-20261011-prime-config-esm-2-150m-cls-finetuned` | `label` | `150M` | `150000000.0` | `ESM-2 150M, the CLS token embedding, fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-2-150m-cls-frozen` | `label` | `150M` | `150000000.0` | `ESM-2 150M, the CLS token embedding, not fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-2-150m-mean-finetuned` | `label` | `150M` | `150000000.0` | `ESM-2 150M, the mean over residue embeddings, fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-2-150m-mean-frozen` | `label` | `150M` | `150000000.0` | `ESM-2 150M, the mean over residue embeddings, not fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-2-650m-cls-finetuned` | `label` | `650M` | `650000000.0` | `ESM-2 650M, the CLS token embedding, fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-2-650m-cls-frozen` | `label` | `650M` | `650000000.0` | `ESM-2 650M, the CLS token embedding, not fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-2-650m-mean-finetuned` | `label` | `650M` | `650000000.0` | `ESM-2 650M, the mean over residue embeddings, fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-2-650m-mean-frozen` | `label` | `650M` | `650000000.0` | `ESM-2 650M, the mean over residue embeddings, not fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-2-8m-cls-finetuned` | `label` | `8M` | `8000000.0` | `ESM-2 8M, the CLS token embedding, fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-2-8m-cls-frozen` | `label` | `8M` | `8000000.0` | `ESM-2 8M, the CLS token embedding, not fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-2-8m-mean-finetuned` | `label` | `8M` | `8000000.0` | `ESM-2 8M, the mean over residue embeddings, fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-2-8m-mean-frozen` | `label` | `8M` | `8000000.0` | `ESM-2 8M, the mean over residue embeddings, not fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-c-300m-cls-finetuned` | `label` | `300M` | `300000000.0` | `ESM-C 300M, the CLS token embedding, fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-c-300m-cls-frozen` | `label` | `300M` | `300000000.0` | `ESM-C 300M, the CLS token embedding, not fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-c-300m-mean-finetuned` | `label` | `300M` | `300000000.0` | `ESM-C 300M, the mean over residue embeddings, fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-c-300m-mean-frozen` | `label` | `300M` | `300000000.0` | `ESM-C 300M, the mean over residue embeddings, not fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-c-600m-cls-finetuned` | `label` | `600M` | `600000000.0` | `ESM-C 600M, the CLS token embedding, fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-c-600m-cls-frozen` | `label` | `600M` | `600000000.0` | `ESM-C 600M, the CLS token embedding, not fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-c-600m-mean-finetuned` | `label` | `600M` | `600000000.0` | `ESM-C 600M, the mean over residue embeddings, fine-tuned (PRIME)` |
| `lit-protein-20261011-prime-config-esm-c-600m-mean-frozen` | `label` | `600M` | `600000000.0` | `ESM-C 600M, the mean over residue embeddings, not fine-tuned (PRIME)` |
| `lit-rna-20261011-rnagym-config-aido-rna-1m-mars-rnagym-v0-1-1` | `label` | `1M` | `1000000.0` | `AIDO.RNA-1M-MARS (RNAGym fitness leaderboard v0.1.1)` |
| `lit-rna-20261011-rnagym-config-aido-rna-25m-mars-rnagym-v0-1-1` | `label` | `25M` | `25000000.0` | `AIDO.RNA-25M-MARS (RNAGym fitness leaderboard v0.1.1)` |
| `lit-rna-20261011-rnagym-config-aido-rna-300m-mars-rnagym-v0-1-1` | `label` | `300M` | `300000000.0` | `AIDO.RNA-300M-MARS (RNAGym fitness leaderboard v0.1.1)` |
| `lit-rna-20261011-rnagym-config-aido-rna-650m-rnagym-v0-1-1` | `label` | `650M` | `650000000.0` | `AIDO.RNA-650M (RNAGym fitness leaderboard v0.1.1)` |
| `lit-rna-20261011-rnalm-zeroshot-config-aido-rna-650m-wang2026` | `label` | `650M` | `650000000.0` | `AIDO.RNA (650M) (zero-shot, Wang et al. 2026)` |
| `lit-rna-20261011-rnalm-zeroshot-config-dnabert-2-wang2026` | `checkpoint` | `117M` | `117000000.0` | `https://github.com/MAGICS-LAB/DNABERT_2 (downloaded 2024/8/13; version column 'DNABERT-2-117M'; variant label in results tables 'none')` |
| `lit-rna-20261011-rnalm-zeroshot-config-nt-wang2026` | `checkpoint` | `250m` | `250000000.0` | `https://github.com/instadeepai/nucleotide-transformer (downloaded 2024/8/26; version column 'v2-250m-multi-species'; variant label in results tables 'none')` |
| `lu-hetero-20261019-config-dnabert2-117m-l2` | `label` | `117M` | `117000000.0` | `DNABERT-2 117M, CLS embedding L2 distance (Lu et al. 2025)` |
| `lu-hetero-20261019-config-esm1b-llr` | `label` | `650M` | `650000000.0` | `ESM1b 650M log-likelihood ratio, Brandes et al. pipeline (Lu et al. 2025)` |
| `lu-hetero-20261019-config-esm2-650m-llr` | `label` | `650M` | `650000000.0` | `ESM2 650M log-likelihood ratio, Brandes et al. pipeline (Lu et al. 2025)` |
| `model-execution-20261011-config-aspidova2026-dnabert-2` | `reported_name` | `117M` | `117000000.0` | `DNABERT-2 (117M)` |
| `model-execution-20261011-config-aspidova2026-gena-base` | `reported_name` | `110M` | `110000000.0` | `GENA base (110M)` |
| `model-execution-20261011-config-aspidova2026-gena-large` | `reported_name` | `336M` | `336000000.0` | `GENA large (336M)` |
| `model-execution-20261011-config-aspidova2026-moderngena-base` | `reported_name` | `135M` | `135000000.0` | `ModernGENA base (135M)` |
| `model-execution-20261011-config-aspidova2026-moderngena-base-fa2-bf16` | `reported_name` | `135M` | `135000000.0` | `ModernGENA base (FA2 + autocast bf16) (135M)` |
| `model-execution-20261011-config-aspidova2026-moderngena-large` | `reported_name` | `377M` | `377000000.0` | `ModernGENA large (377M)` |
| `model-execution-20261011-config-aspidova2026-moderngena-large-fa2-bf16` | `reported_name` | `377M` | `377000000.0` | `ModernGENA large (FA2 + autocast bf16) (377M)` |
| `model-execution-20261011-config-aspidova2026-ntv2-100m` | `label` | `100M` | `100000000.0` | `NTv2 (100M) on one A100 80 GB (Aspidova et al. 2026)` |
| `model-execution-20261011-config-aspidova2026-ntv2-250m` | `label` | `250M` | `250000000.0` | `NTv2 (250M) on one A100 80 GB (Aspidova et al. 2026)` |
| `model-execution-20261011-config-yu2026-genomeocean-100m-bf16-embedding` | `label` | `100M` | `100000000.0` | `GenomeOcean-100M, BF16, PyTorch embedding extraction (Yu et al. 2026)` |
| `model-execution-20261011-config-yu2026-genomeocean-100m-fp8-weights-embedding` | `label` | `100M` | `100000000.0` | `GenomeOcean-100M, FP8 (E4M3) static weights, PyTorch with FBGEMM (Yu et al. 2026)` |
| `model-execution-20261011-config-yu2026-genomeocean-500m-bf16-embedding` | `label` | `500M` | `500000000.0` | `GenomeOcean-500M, BF16, PyTorch embedding extraction (Yu et al. 2026)` |
| `model-execution-20261011-config-yu2026-genomeocean-500m-fp8-weights-embedding` | `label` | `500M` | `500000000.0` | `GenomeOcean-500M, FP8 (E4M3) static weights, PyTorch with FBGEMM (Yu et al. 2026)` |
| `nabench-method-n-t-500m` | `label` | `500m` | `500000000.0` | `N.T.-500m` |
| `nabench-method-n-t-v2-500m` | `label` | `500m` | `500000000.0` | `N.T.-v2-500m` |
| `nabench-method-n-t-v2-50m` | `label` | `50m` | `50000000.0` | `N.T.-v2-50m` |
| `paper-model-6cb80dfa2a3b65637a` | `label` | `8M` | `8000000.0` | `ESM2 8M` |
| `paper-model-7f7501ed5419a254ba` | `label` | `150M` | `150000000.0` | `ESM2 150M` |
| `paper-model-8166d7ff51878cf32e` | `label` | `35M` | `35000000.0` | `ESM2 35M` |
| `phylogpn-20261116-config-nt-v2-500m-multi-species` | `label` | `500M` | `500000000.0` | `Nucleotide Transformer v2 500M multi-species, likelihood-ratio scoring` |
| `phylogpn-20261116-config-phylogpn` | `label` | `83M` | `83000000.0` | `PhyloGPN (481 bp receptive field, about 83M parameters)` |
| `protein-stability-20261009-config-chu2024-esm-2-35m` | `label` | `35M` | `35000000.0` | `ESM-2 (35M) (Chu et al. 2024)` |
| `proteinbench-method-dplm-650m` | `label` | `650M` | `650000000.0` | `DPLM (650M)` |
| `proteinbench-method-progen-2-700m` | `label` | `700M` | `700000000.0` | `Progen 2 (700M)` |
| `proteingym-method-carp-640m` | `label` | `640M` | `640000000.0` | `CARP (640M)` |
| `regulatory-variant-20261009-config-manzo2025-nt-500m-h-ref` | `label` | `500m` | `500000000.0` | `NT 500m-h-ref (Manzo et al. 2025)` |
| `regulatory-variant-20261009-config-manzo2025-nt-500m1000g` | `label` | `500m` | `500000000.0` | `NT 500m1000g (Manzo et al. 2025)` |
| `regulatory-variant-20261009-config-manzo2025-nt-v2-100m-ms` | `label` | `100m` | `100000000.0` | `NT v2-100m-ms (Manzo et al. 2025)` |
| `regulatory-variant-20261009-config-manzo2025-nt-v2-250m-ms` | `label` | `250m` | `250000000.0` | `NT v2-250m-ms (Manzo et al. 2025)` |
| `regulatory-variant-20261009-config-manzo2025-nt-v2-500m-ms` | `label` | `500m` | `500000000.0` | `NT v2 500m-ms (Manzo et al. 2025)` |
| `regulatory-variant-20261009-config-manzo2025-nt-v2-50m-ms` | `label` | `50m` | `50000000.0` | `NT v2-50m-ms (Manzo et al. 2025)` |
| `regulatory-variant-20261009-config-tang2025-self-supervised-pre-training-nt-500m1000g` | `label` | `500M` | `500000000.0` | `NT (500M1000G), Self-supervised pre-training (Tang et al. 2025)` |
| `reported-model-4c73500c39e9d0` | `label` | `650M` | `650000000.0` | `ESM2 650M` |
| `rewire-local-20260920-configuration-proteingym-esm2` | `label` | `8M` | `8000000.0` | `ESM-2 8M masked-marginal scoring (ProteinGym v1.3 AMFR substitution assay)` |
| `rewire-local-20260921-configuration-esm2-35m` | `label` | `35M` | `35000000.0` | `ESM-2 35M frozen residue-mean embeddings + fixed ridge (Rewire) (FLIP2 Rhomax by_wild_type)` |
| `rewire-local-20260921-configuration-esm2-8m` | `label` | `8M` | `8000000.0` | `ESM-2 8M frozen residue-mean embeddings + fixed ridge (Rewire) (FLIP2 Rhomax by_wild_type)` |
| `rna-splicing-20261011-alavi2026-config-ntv3-650m-post` | `label` | `650M` | `650000000.0` | `NTv3 650M Post (Alavi 2026)` |
| `rna-splicing-20261011-alavi2026-config-ntv3-650m-pre` | `label` | `650M` | `650000000.0` | `NTv3 650M Pre (Alavi 2026)` |
| `saadat-fellay-20261015-config-gena-lm-110m-efficient-inference` | `label` | `110M` | `110000000.0` | `GENA-LM 110M, efficient inference implementation (Saadat and Fellay 2026)` |
| `saadat-fellay-20261015-config-gena-lm-110m-training-flashattention-checkpointing` | `label` | `110M` | `110000000.0` | `GENA-LM 110M, training with FlashAttention and checkpointing (Saadat and Fellay 2026)` |
| `saadat-fellay-20261015-config-gena-lm-110m-training-flashattention-checkpointing-zero2` | `label` | `110M` | `110000000.0` | `GENA-LM 110M, training with FlashAttention, checkpointing and ZeRO-2 offload (Saadat and Fellay 2026)` |
| `saadat-fellay-20261015-config-gena-lm-336m-efficient-inference` | `label` | `336M` | `336000000.0` | `GENA-LM 336M, efficient inference implementation (Saadat and Fellay 2026)` |
| `saadat-fellay-20261015-config-nt-500m-efficient-inference` | `label` | `500M` | `500000000.0` | `NT 500M, efficient inference implementation (Saadat and Fellay 2026)` |
| `torchcraft-20261115-config-esm2-150m-expression-classifier` | `label` | `150M` | `150000000.0` | `ESM2-150M perplexity as a VHH expression classifier` |
| `uc20260930-proteingym-amfr-config-carp-38m` | `label` | `38M` | `38000000.0` | `CARP (38M) [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-carp-600k` | `label` | `600K` | `600000.0` | `CARP (600K) [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-carp-640m` | `label` | `640M` | `640000000.0` | `CARP (640M) [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-carp-76m` | `label` | `76M` | `76000000.0` | `CARP (76M) [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-esm-c-300m` | `label` | `300M` | `300000000.0` | `ESM-C (300M) [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-esm-c-600m` | `label` | `600M` | `600000000.0` | `ESM-C (600M) [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-esm2-150m` | `label` | `150M` | `150000000.0` | `ESM2 (150M) [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-esm2-35m` | `label` | `35M` | `35000000.0` | `ESM2 (35M) [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-esm2-650m` | `label` | `650M` | `650000000.0` | `ESM2 (650M) [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-esm2-8m` | `label` | `8M` | `8000000.0` | `ESM2 (8M) [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-poet-200m` | `label` | `200M` | `200000000.0` | `PoET (200M) [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-progen3-112m` | `label` | `112m` | `112000000.0` | `Progen3 112m [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-progen3-219m` | `label` | `219m` | `219000000.0` | `Progen3 219m [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-progen3-339m` | `label` | `339m` | `339000000.0` | `Progen3 339m [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-progen3-762m` | `label` | `762m` | `762000000.0` | `Progen3 762m [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-saprot-35m` | `label` | `35M` | `35000000.0` | `SaProt (35M) [ProteinGym 144fe22b snapshot]` |
| `uc20260930-proteingym-amfr-config-saprot-650m` | `label` | `650M` | `650000000.0` | `SaProt (650M) [ProteinGym 144fe22b snapshot]` |
