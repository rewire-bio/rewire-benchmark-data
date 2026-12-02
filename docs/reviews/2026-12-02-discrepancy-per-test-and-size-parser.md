# Discrepancy configuration choice and size parser audit, 2026-12-02

Prepared by agents. No human review is claimed.

## The rule

A comparison is one study's results on one test: the same protocol, dataset, metric, unit, qualifier, split, aggregation and conditions. In each comparison a model's candidates are its tested configurations still tied after, in order: most results in this comparison, most results in the whole study, larger parsed parameter count. If a model has several candidates, the comparison has an answer only when every candidate pair gives the same answer (all one way, or all within the tie tolerance). A comparison whose answer depends on the candidate counts in the study's verdict as favouring neither model. So a study takes a side on two models only when that holds for at least three quarters of its comparisons of them whichever variant of each tool is picked. The gap rule reads values, so it uses only comparisons with one candidate per model. A sequence length, context length, cell or transcriptome count or species count is not read as a model size (see the size parser audit below).

The release rule chose one configuration per study and model for all of the study's tests, by result count, then size, then ID. A model tested on several tasks of one study was compared only on the chosen configuration's task, and where several variants had the same count the ID decided.

## Rules tried

Four ways of choosing among a model's variants inside one comparison were built and audited against the store. In each audit the values were read from `kb/build/kb.sqlite`, and a finding counts as an artefact of the configuration choice when a deciding study's verdict does not hold with each single tied variant used throughout that study.

| Rule | Live findings | Unchanged, added, removed | Audited findings that fire | Artefacts |
| --- | --- | --- | --- | --- |
| Most results in the comparison, then size, then ID | 220 | 201, 27, 17 | 14 added | 6 |
| As above, then most results in the study, then best value in the comparison, then ID | 212 | 177, 43, 41 | 11 | 3 clear, 4 more that hold for only some variants |
| Tied candidates must agree; comparisons that depend on the variant are left out | 193 | 174, 27, 44 | 12 | about 9 |
| Tied candidates must agree; comparisons that depend on the variant count as favouring neither (this change) | 155 | 149, 14, 69 | 14 added | 0 |

Examples of what failed:

- Choosing by ID picked `cadd-1-6` over `cadd-1-7` in Livesey and Marsh 2025 (`discrepancy-382b8ed9fd5d3f58`, CADD against MetaSVM, and three more CADD findings) and one of four HyenaDNA context lengths in Manzo et al. 2025 (`discrepancy-646fb5eb5fccc11f`).
- Best value per comparison mixed the score cut-offs of Cubuk et al. 2021: GERP++ cut-off b on the benignity likelihood ratio and cut-off c on the positive likelihood ratio gave GERP 3 wins, 1 loss and 2 ties against GenoCanyon (`discrepancy-025fc9a71ba1c1b7`), although each cut-off alone gives a split. The same happened for PANTHER against GERP (`discrepancy-0ebf5df859e6be2b`) and Grantham against PrimateAI (`discrepancy-2dae7e84541a33a4`). It also gives a model with many variants a best-of-N advantage.
- Leaving out variant-dependent comparisons and judging only the rest let a study take a side on a small subset. ProteinGym on RITA against UniRep evotuned was 0 to 6 with 13 comparisons left out; RITA-S alone gives UniRep 0 to 19, while RITA-M, L and XL are each split (`discrepancy-8ca8c7e1fa9c9de7`). Other cases: `discrepancy-93f29fbdade037b2` (holds for RiNALMo-micro only), `discrepancy-3878fc529574f1a3`, `discrepancy-62e6a311c7db1ad8`, `discrepancy-56dca411ca6ea2b4`, `discrepancy-4b0b61a6adf1ef72`, `discrepancy-2ec450e76a51ca87`, `discrepancy-1d10700e526651b7`.

None of these eleven findings, nor the six artefacts of the first rule, fires under this change.

## Counts

| Measure | Release 2026-12-02-e4fe0553a6bf | This change |
| --- | --- | --- |
| Records | 218 | 163 |
| Live | 210 | 155 |
| Resolved | 8 | 8 |
| `ordering-reversal` | 78 | 54 |
| `two-study-conflict` | 131 | 100 |
| `gap-outlier` | 1 | 1 |
| Severity `medium` | 2 | 1 |
| Severity `low` | 208 | 154 |
| Listing `public` | 19 | 12 |
| Listing `review` | 191 | 143 |

Against release 2026-12-02-e4fe0553a6bf: 149 IDs unchanged, 14 added, 69 removed. No removed ID has a review claim. The medium finding removed is `discrepancy-44e5640b79522964` (PROVEAN against SIFT).

## Added findings (14)

Each was read by hand. For every deciding study (the outlier, or the two parties) the verdict holds with each single tied variant used throughout the study, so none is an artefact of the configuration choice.

| ID | Rule | Systems | Deciding studies (verdict, wins-wins-ties) |
| --- | --- | --- | --- |
| `discrepancy-2a8f187f8953811f` | `two-study-conflict` | siphy, gerp | `doi:10.1186/s13059-025-03575-w` (party, gerp, 1-6-0); `doi:10.1038/s41588-023-01465-0` (party, siphy, 4-0-0) |
| `discrepancy-35226c91191ea529` | `two-study-conflict` | mutationassessor, sift | `doi:10.1186/s13059-025-03575-w` (party, mutationassessor, 7-0-0); `doi:10.1038/s41436-021-01265-z` (party, sift, 1-4-0) |
| `discrepancy-44c5c89fee6196fc` | `two-study-conflict` | clinpred, revel | `doi:10.1186/s13059-025-03575-w` (party, revel, 1-6-0); `doi:10.64898/2026.07.16.739080` (party, clinpred, 6-0-0) |
| `discrepancy-4fbf74c6d7212ea9` | `two-study-conflict` | nt-v2, nucleotide-transformer | `repository:https://github.com/darlednik/geneb` (party, nucleotide-transformer, 7-37-1); `source:evidence-expansion-nabench-fefd48d5` (party, nt-v2, 20-6-2) |
| `discrepancy-6289b4fcc5245b06` | `two-study-conflict` | nucleotide-transformer, gena-lm | `doi:10.1038/s41467-025-66899-y` (party, nucleotide-transformer, 12-0-0); `source:saadat-fellay-20261015-source-paper` (party, gena-lm, 0-3-0) |
| `discrepancy-72e6c2fb0f199283` | `two-study-conflict` | bayesdel, esm-1b | `doi:10.1038/s41588-023-01465-0` (party, bayesdel, 8-0-0); `doi:10.1186/s13059-025-03575-w` (party, esm-1b, 1-6-0) |
| `discrepancy-7a7daa16c8f4ca43` | `two-study-conflict` | enformer, sei | `doi:10.1101/2025.02.11.637758` (party, enformer, 4-0-0); `doi:10.3390/genes16101223` (party, sei, 0-4-0) |
| `discrepancy-81a48372d36fe09e` | `ordering-reversal` | borzoi, sei | `doi:10.3390/genes16101223` (outlier, sei, 0-4-0) |
| `discrepancy-8515ef5ad4e8c0cc` | `two-study-conflict` | evo-2, gpn-msa | `repository:https://github.com/rewire-bio/amp-2026-studies` (party, evo-2, 6-0-0); `doi:10.1101/2025.02.11.637758` (party, gpn-msa, 0-3-0) |
| `discrepancy-a75b5161b14d8b54` | `two-study-conflict` | mvp, polyphen2 | `doi:10.1186/s13059-020-01954-z` (party, mvp, 10-0-0); `doi:10.1186/s13059-025-03575-w` (party, polyphen2, 0-6-0) |
| `discrepancy-a91a1f5428c97f66` | `ordering-reversal` | dnabert-2, caduceus | `source:lit-genomics-20261011-genbench-source-liu2024` (outlier, dnabert-2, 41-7-3) |
| `discrepancy-d257a361d785af4c` | `ordering-reversal` | grover, caduceus | `repository:https://github.com/darlednik/geneb` (outlier, grover, 39-1-0) |
| `discrepancy-fa87d60c97aa6ec8` | `two-study-conflict` | polyphen2, primateai | `doi:10.1186/s13059-020-01954-z` (party, primateai, 3-16-0); `doi:10.1186/s13059-025-03575-w` (party, polyphen2, 6-0-0) |
| `discrepancy-feeb56a3b2fe8fe7` | `two-study-conflict` | primateai, sift | `doi:10.1186/s13059-020-01954-z` (party, primateai, 17-1-0); `doi:10.1186/s13059-025-03575-w` (party, sift, 0-6-0) |

Notes on the audit:

- `discrepancy-d257a361d785af4c` (GROVER against Caduceus) is real in direction (GENEB: GROVER 39 to 1, holding for both Caduceus variants), but it is an ordering reversal only because one paper counts as two studies; see below.
- `discrepancy-6289b4fcc5245b06` compares Saadat and Fellay 2026, whose comparisons are efficiency metrics (peak memory, perplexity agreement), with You et al. 2026 on accuracy. Its scope says so.
- Six of the fourteen replace a removed ordering reversal on the same pair because a consensus study became split: `44c5c89f` replaces `1b316167`, `72e6c2fb` replaces `29307751`, `feeb56a3` replaces `6540d73b`, `fa87d60c` replaces `d0beb6a0`, `4fbf74c6` replaces `7a45e33d`, `2a8f187f` replaces `f751e8d3`. `81a48372` replaces `6b67bd5a` because TraitGym now gives a verdict.

## Removed findings (69)

66 removed findings involve comparisons that depend on the variant: a deciding or consensus study no longer reaches three quarters once those are counted. Three (`5b81076c`, `6b67bd5a`, `e8f77dd0`) are removed only because each study is now compared on all of its tests. Every removed ID is in `kb/curation/discrepancy_ids_not_reported.jsonl` with the reason below.

| ID | Rule | Systems | Cause |
| --- | --- | --- | --- |
| `discrepancy-0fd88561eedbd7c2` | `two-study-conflict` | metarnn, varity | doi:10.64898/2026.07.16.739080 (party) went from metarnn 3, varity 1, 2 ties (metarnn) with one configuration per study to metarnn 1, varity 1, 2 ties and 2 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-1391f838245b107e` | `two-study-conflict` | esm-1b, tranception | doi:10.1101/2023.12.07.570727 (party) went from esm-1b 4, tranception 15, 0 ties (tranception) with one configuration per study to esm-1b 3, tranception 2, 0 ties and 14 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-13f9d11c231d8b6c` | `ordering-reversal` | dann, gerp | doi:10.1038/s41436-021-01265-z (outlier) went from dann 1, gerp 5, 0 ties (gerp) with one configuration per study to dann 0, gerp 4, 0 ties and 2 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-1593d9dbfee36f07` | `two-study-conflict` | boltz-2, protenix | doi:10.1039/d5sc06481c (party) went from boltz-2 26, protenix 2, 4 ties (boltz-2) with one configuration per study to boltz-2 26, protenix 2, 0 ties and 10 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-19afbd79d4501258` | `two-study-conflict` | mutformer, sift | doi:10.64898/2026.07.16.739080 (party) went from mutformer 1, sift 3, 2 ties (sift) with one configuration per study to mutformer 1, sift 3, 0 ties and 2 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-1b316167f071db7e` | `ordering-reversal` | clinpred, revel | doi:10.1038/s41436-021-01265-z (consensus) went from clinpred 3, revel 1, 1 tie (clinpred) with one configuration per study to clinpred 2, revel 0, 0 ties and 3 comparisons that depend on which variant is picked (split). The pair is now reported as discrepancy-44c5c89fee6196fc. |
| `discrepancy-29307751aa00b662` | `ordering-reversal` | bayesdel, esm-1b | doi:10.64898/2026.07.16.739080 (consensus) went from bayesdel 6, esm-1b 0, 0 ties (bayesdel) with one configuration per study to bayesdel 3, esm-1b 0, 0 ties and 3 comparisons that depend on which variant is picked (split). The pair is now reported as discrepancy-72e6c2fb0f199283. |
| `discrepancy-2b4c7a65187a308b` | `ordering-reversal` | mvp, vest4 | doi:10.1038/s41436-021-01265-z (outlier) went from mvp 3, vest4 1, 1 tie (mvp) with one configuration per study to mvp 2, vest4 1, 0 ties and 2 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-2bed2b1311dad57e` | `ordering-reversal` | caduceus, gena-lm | repository:https://github.com/darlednik/geneb (consensus) went from caduceus 10, gena-lm 35, 0 ties (gena-lm) with one configuration per study to caduceus 0, gena-lm 29, 0 ties and 16 comparisons that depend on which variant is picked (split); doi:10.1093/bioinformatics/btag427 (consensus) went from caduceus 5, gena-lm 0, 1 tie (caduceus) with one configuration per study to caduceus 3, gena-lm 0, 0 ties and 3 comparisons that depend on which variant is picked (split); doi:10.3390/genes16101223 (consensus) went from caduceus 3, gena-lm 1, 0 ties (caduceus) with one configuration per study to caduceus 1, gena-lm 1, 0 ties and 2 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-2e38241654c727a4` | `two-study-conflict` | esm-2, tranception | doi:10.1101/2023.12.07.570727 (party) went from esm-2 2, tranception 16, 1 tie (tranception) with one configuration per study to esm-2 2, tranception 1, 0 ties and 16 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-2eecdc1a21f0ad8f` | `two-study-conflict` | esm-1v, deepsequence | doi:10.1101/2023.12.07.570727 (party) went from esm-1v 4, deepsequence 13, 2 ties (deepsequence) with one configuration per study to esm-1v 1, deepsequence 12, 0 ties and 6 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-336e9f906c6f0246` | `ordering-reversal` | mvp, revel | doi:10.1038/s41436-021-01265-z (outlier) went from mvp 4, revel 1, 0 ties (mvp) with one configuration per study to mvp 3, revel 1, 0 ties and 1 comparison that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-358e3e0180d12c5d` | `two-study-conflict` | condel, sift | doi:10.1186/s13059-025-03575-w (party) went from condel 7, sift 0, 0 ties (condel) with one configuration per study to condel 2, sift 0, 0 ties and 5 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-38894d9b0dbfe89b` | `ordering-reversal` | genocanyon, sift | doi:10.1186/s13059-020-01954-z (outlier) went from genocanyon 6, sift 2, 2 ties (genocanyon) with one configuration per study to genocanyon 5, sift 2, 0 ties and 3 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-38aa6b70c75c912b` | `two-study-conflict` | lrt, polyphen2 | doi:10.1186/s13059-020-01954-z (party) went from lrt 14, polyphen2 4, 2 ties (lrt) with one configuration per study to lrt 12, polyphen2 4, 0 ties and 4 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-38fc71356acdd111` | `ordering-reversal` | dnabert-2, nucleotide-transformer | source:evidence-expansion-gue-49300ace (outlier) went from dnabert-2 24, nucleotide-transformer 2, 2 ties (dnabert-2) with one configuration per study to dnabert-2 11, nucleotide-transformer 2, 0 ties and 15 comparisons that depend on which variant is picked (split); source:evidence-expansion-p2-evidence-discovery-final-dart-4194b137ba55 (consensus) went from dnabert-2 3, nucleotide-transformer 14, 5 ties (nucleotide-transformer) with one configuration per study to dnabert-2 1, nucleotide-transformer 0, 0 ties and 22 comparisons that depend on which variant is picked (no verdict). The pair stays reported as discrepancy-31564883eee95750. |
| `discrepancy-3ed9b6f7dd01671f` | `two-study-conflict` | carp, tranception | doi:10.1101/2023.12.07.570727 (party) went from carp 0, tranception 19, 0 ties (tranception) with one configuration per study to carp 0, tranception 4, 0 ties and 15 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-42011857514a9733` | `two-study-conflict` | grover, caduceus | doi:10.1038/s41467-025-65823-8 (party) went from grover 0, caduceus 3, 0 ties (caduceus) with one configuration per study to grover 0, caduceus 15, 0 ties (caduceus); source:evidence-expansion-dna-foundation-models-2025-5d8ca9bc (consensus) went from grover 0, caduceus 0, 1 tie (no verdict) with one configuration per study to grover 1, caduceus 7, 1 tie (caduceus); repository:https://github.com/darlednik/geneb (party) went from grover 41, caduceus 4, 0 ties (grover) with one configuration per study to grover 39, caduceus 1, 0 ties and 5 comparisons that depend on which variant is picked (grover). The pair is now reported as discrepancy-d257a361d785af4c. |
| `discrepancy-44e5640b79522964` | `ordering-reversal` | provean, sift | doi:10.1038/s41588-023-01465-0 (outlier) went from provean 0, sift 3, 1 tie (sift) with one configuration per study to provean 0, sift 1, 0 ties and 3 comparisons that depend on which variant is picked (no verdict); doi:10.1186/s13059-020-01954-z (consensus) went from provean 17, sift 1, 2 ties (provean) with one configuration per study to provean 13, sift 0, 0 ties and 7 comparisons that depend on which variant is picked (split); doi:10.1186/s13059-025-03575-w (consensus) went from provean 7, sift 0, 0 ties (provean) with one configuration per study to provean 1, sift 0, 0 ties and 6 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-4b84abffe22c4395` | `ordering-reversal` | phylop, sift | doi:10.64898/2026.07.16.739080 (outlier) went from phylop 3, sift 1, 2 ties (phylop) with one configuration per study to phylop 0, sift 1, 0 ties and 5 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-4cf7bd0a18aff65c` | `two-study-conflict` | lrt, phylop | doi:10.1038/s41436-021-01265-z (consensus) went from lrt 2, phylop 4, 0 ties (split) with one configuration per study to lrt 1, phylop 0, 0 ties and 5 comparisons that depend on which variant is picked (no verdict); doi:10.1038/s41588-023-01465-0 (party) went from lrt 4, phylop 0, 0 ties (lrt) with one configuration per study to lrt 1, phylop 0, 0 ties and 3 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-4e0b09b88defebfd` | `two-study-conflict` | mutscore, varity | doi:10.64898/2026.07.16.739080 (party) went from mutscore 4, varity 0, 2 ties (mutscore) with one configuration per study to mutscore 2, varity 0, 0 ties and 4 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-54abddcb23c8175b` | `ordering-reversal` | gpn-msa, gpn-star | doi:10.1038/s41586-026-11005-5 (consensus) went from gpn-msa 0, gpn-star 7, 0 ties (gpn-star) with one configuration per study to gpn-msa 0, gpn-star 0, 0 ties and 8 comparisons that depend on which variant is picked (no verdict); repository:https://github.com/rewire-bio/rewire-benchmarks (outlier) went from gpn-msa 6, gpn-star 0, 0 ties (gpn-msa) with one configuration per study to gpn-msa 0, gpn-star 0, 0 ties and 6 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-57a10eb53a2a403c` | `two-study-conflict` | deepsequence, vespa | doi:10.1101/2023.12.07.570727 (party) went from deepsequence 4, vespa 13, 2 ties (vespa) with one configuration per study to deepsequence 3, vespa 13, 1 tie and 2 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-5b81076ca7ef0584` | `two-study-conflict` | evo-2, caduceus | doi:10.64898/2026.02.19.706811 (party) went from evo-2 35, caduceus 11, 4 ties (evo-2) with one configuration per study to evo-2 44, caduceus 32, 10 ties (split). No disagreement between studies remains for this pair. |
| `discrepancy-6540d73b41df1105` | `ordering-reversal` | primateai, sift | doi:10.64898/2026.07.16.739080 (consensus) went from primateai 6, sift 0, 0 ties (primateai) with one configuration per study to primateai 4, sift 0, 0 ties and 2 comparisons that depend on which variant is picked (split). The pair is now reported as discrepancy-feeb56a3b2fe8fe7. |
| `discrepancy-66f24d743b1c30aa` | `ordering-reversal` | revel, bayesdel | doi:10.1038/s41436-021-01265-z (consensus) went from revel 4, bayesdel 1, 1 tie (revel) with one configuration per study to revel 1, bayesdel 0, 0 ties and 5 comparisons that depend on which variant is picked (no verdict); doi:10.64898/2026.07.16.739080 (outlier) went from revel 0, bayesdel 6, 0 ties (bayesdel) with one configuration per study to revel 0, bayesdel 2, 0 ties and 4 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-6b67bd5a6578cb06` | `two-study-conflict` | borzoi, sei | doi:10.1101/2025.02.11.637758 (other) went from borzoi 0, sei 0, 0 ties (no verdict) with one configuration per study to borzoi 4, sei 0, 0 ties (borzoi). The pair is now reported as discrepancy-81a48372d36fe09e. |
| `discrepancy-6fb9e2f3e5141650` | `two-study-conflict` | eigen, provean | doi:10.64898/2026.07.16.739080 (party) went from eigen 1, provean 4, 1 tie (provean) with one configuration per study to eigen 1, provean 1, 0 ties and 4 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-78d1aa1f01f5863d` | `two-study-conflict` | evo-2, cadd | doi:10.1038/s41586-026-10176-5 (party) went from evo-2 11, cadd 36, 5 ties (cadd) with one configuration per study to evo-2 10, cadd 35, 3 ties and 4 comparisons that depend on which variant is picked (split); doi:10.1101/2025.02.11.637758 (other) went from evo-2 0, cadd 0, 0 ties (no verdict) with one configuration per study to evo-2 0, cadd 4, 0 ties (cadd); repository:https://github.com/rewire-bio/evo2-cloud-operations (party) went from evo-2 3, cadd 0, 1 tie (evo-2) with one configuration per study to evo-2 1, cadd 0, 0 ties and 3 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-7a3e787a382ff84d` | `two-study-conflict` | evo, lucaone | doi:10.1093/bib/bbag098 (party) went from evo 6, lucaone 0, 0 ties (evo) with one configuration per study to evo 1, lucaone 0, 0 ties and 5 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-7a45e33dabf92d71` | `ordering-reversal` | nt-v2, nucleotide-transformer | doi:10.1038/s41592-024-02523-z (consensus) went from nt-v2 14, nucleotide-transformer 1, 4 ties (nt-v2) with one configuration per study to nt-v2 8, nucleotide-transformer 0, 0 ties and 11 comparisons that depend on which variant is picked (split). The pair is now reported as discrepancy-4fbf74c6d7212ea9. |
| `discrepancy-7ba0b807f99da183` | `two-study-conflict` | condel, polyphen2 | doi:10.1038/s41436-021-01265-z (party) went from condel 1, polyphen2 4, 1 tie (polyphen2) with one configuration per study to condel 0, polyphen2 4, 1 tie and 1 comparison that depend on which variant is picked (polyphen2); doi:10.1186/s13059-025-03575-w (party) went from condel 6, polyphen2 0, 0 ties (condel) with one configuration per study to condel 1, polyphen2 0, 0 ties and 5 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-8402149354cd1ed7` | `two-study-conflict` | phactboost, bayesdel | doi:10.64898/2026.07.16.739080 (party) went from phactboost 1, bayesdel 4, 1 tie (bayesdel) with one configuration per study to phactboost 1, bayesdel 0, 0 ties and 5 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-847650b9e481c666` | `two-study-conflict` | kraken2, sourmash | doi:10.1186/s12859-022-05103-0 (party) went from kraken2 5, sourmash 24, 19 ties (sourmash) with one configuration per study to kraken2 5, sourmash 24, 15 ties and 4 comparisons that depend on which variant is picked (split); doi:10.1073/pnas.2122636119 (party) went from kraken2 2, sourmash 0, 2 ties (kraken2) with one configuration per study to kraken2 7, sourmash 2, 2 ties (kraken2). No disagreement between studies remains for this pair. |
| `discrepancy-8578ef712aabd5f1` | `two-study-conflict` | clinpred, varity | doi:10.64898/2026.07.16.739080 (party) went from clinpred 4, varity 0, 2 ties (clinpred) with one configuration per study to clinpred 1, varity 0, 2 ties and 3 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-8d690be6eb693120` | `ordering-reversal` | caduceus, hyenadna | source:evidence-expansion-dna-foundation-models-2025-5d8ca9bc (other) went from caduceus 0, hyenadna 1, 0 ties (no verdict) with one configuration per study to caduceus 10, hyenadna 3, 1 tie (caduceus); repository:https://github.com/darlednik/geneb (consensus) went from caduceus 9, hyenadna 36, 0 ties (hyenadna) with one configuration per study to caduceus 1, hyenadna 29, 0 ties and 15 comparisons that depend on which variant is picked (split); doi:10.1101/2025.02.11.637758 (consensus) went from caduceus 0, hyenadna 2, 0 ties (hyenadna) with one configuration per study to caduceus 2, hyenadna 0, 0 ties and 2 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-90de3081fb83384a` | `two-study-conflict` | eigen, fathmm-xf | doi:10.64898/2026.07.16.739080 (party) went from eigen 1, fathmm-xf 4, 1 tie (fathmm-xf) with one configuration per study to eigen 1, fathmm-xf 1, 0 ties and 4 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-965ec4c8efac9e07` | `two-study-conflict` | boltz-2, alphafold-3 | doi:10.1039/d5sc06481c (party) went from boltz-2 0, alphafold-3 9, 1 tie (alphafold-3) with one configuration per study to boltz-2 0, alphafold-3 0, 0 ties and 16 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-9840f7ae39e9d89a` | `ordering-reversal` | mvp, polyphen2 | doi:10.1038/s41436-021-01265-z (consensus) went from mvp 4, polyphen2 1, 0 ties (mvp) with one configuration per study to mvp 3, polyphen2 1, 0 ties and 1 comparison that depend on which variant is picked (split); doi:10.64898/2026.07.16.739080 (consensus) went from mvp 4, polyphen2 1, 1 tie (mvp) with one configuration per study to mvp 3, polyphen2 1, 0 ties and 2 comparisons that depend on which variant is picked (split). The pair is now reported as discrepancy-a75b5161b14d8b54. |
| `discrepancy-a671743148e9f1f0` | `two-study-conflict` | muse, neusomatic | doi:10.1186/s13059-021-02592-9 (party) went from muse 7, neusomatic 67, 3 ties (neusomatic) with one configuration per study to muse 0, neusomatic 24, 0 ties and 53 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-a79a672f2e6ae90f` | `ordering-reversal` | genocanyon, phylop | doi:10.1038/s41436-021-01265-z (consensus) went from genocanyon 0, phylop 5, 1 tie (phylop) with one configuration per study to genocanyon 0, phylop 3, 0 ties and 3 comparisons that depend on which variant is picked (split); doi:10.1038/s41588-023-01465-0 (outlier) went from genocanyon 3, phylop 0, 1 tie (genocanyon) with one configuration per study to genocanyon 0, phylop 0, 0 ties and 4 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-b6930d66f4550517` | `two-study-conflict` | mutformer, phylop | doi:10.64898/2026.07.16.739080 (party) went from mutformer 1, phylop 4, 1 tie (phylop) with one configuration per study to mutformer 1, phylop 0, 0 ties and 5 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-b7026f393dee36cc` | `two-study-conflict` | dnabert, rnabert | doi:10.1093/bib/bbag098 (party) went from dnabert 2, rnabert 24, 4 ties (rnabert) with one configuration per study to dnabert 0, rnabert 21, 1 tie and 8 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-b75e4b397013ad74` | `ordering-reversal` | dnabert-2, gena-lm | doi:10.1038/s41467-025-66899-y (consensus) went from dnabert-2 12, gena-lm 0, 0 ties (dnabert-2) with one configuration per study to dnabert-2 4, gena-lm 0, 0 ties and 8 comparisons that depend on which variant is picked (split); doi:10.1093/bioinformatics/btag427 (outlier) went from dnabert-2 0, gena-lm 6, 0 ties (gena-lm) with one configuration per study to dnabert-2 0, gena-lm 5, 0 ties and 1 comparison that depend on which variant is picked (gena-lm); doi:10.3390/genes16101223 (consensus) went from dnabert-2 3, gena-lm 1, 0 ties (dnabert-2) with one configuration per study to dnabert-2 1, gena-lm 1, 0 ties and 2 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-b8029ae0331d3e9a` | `two-study-conflict` | lrt, mutpred | doi:10.1038/s41436-021-01265-z (party) went from lrt 5, mutpred 1, 0 ties (lrt) with one configuration per study to lrt 4, mutpred 1, 0 ties and 1 comparison that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-bb2f7932158438c5` | `two-study-conflict` | esm-1v, msa-transformer | doi:10.1101/2023.12.07.570727 (party) went from esm-1v 3, msa-transformer 16, 0 ties (msa-transformer) with one configuration per study to esm-1v 0, msa-transformer 12, 0 ties and 7 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-befd4edf81887f7d` | `two-study-conflict` | rnaernie, evo | doi:10.1093/bib/bbag098 (party) went from rnaernie 0, evo 6, 0 ties (evo) with one configuration per study to rnaernie 0, evo 4, 0 ties and 2 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-c0936bf21ec7768f` | `ordering-reversal` | cadd, polyphen2 | doi:10.1186/s13059-020-01954-z (consensus) went from cadd 9, polyphen2 0, 1 tie (cadd) with one configuration per study to cadd 4, polyphen2 0, 0 ties and 6 comparisons that depend on which variant is picked (split); doi:10.64898/2026.07.16.739080 (consensus) went from cadd 6, polyphen2 0, 0 ties (cadd) with one configuration per study to cadd 4, polyphen2 0, 0 ties and 2 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-c17b66edca7cc924` | `two-study-conflict` | vest4, bayesdel | doi:10.1038/s41436-021-01265-z (consensus) went from vest4 2, bayesdel 3, 1 tie (split) with one configuration per study to vest4 0, bayesdel 0, 0 ties and 6 comparisons that depend on which variant is picked (no verdict); doi:10.64898/2026.07.16.739080 (party) went from vest4 0, bayesdel 5, 1 tie (bayesdel) with one configuration per study to vest4 0, bayesdel 0, 0 ties and 6 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-c2045a4947684849` | `two-study-conflict` | acdc-nn, maestro | doi:10.1093/bib/bbab555 (party) went from acdc-nn 7, maestro 2, 1 tie (acdc-nn) with one configuration per study to acdc-nn 7, maestro 2, 0 ties and 1 comparison that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-c332f3dd95f7d5e3` | `two-study-conflict` | centrifuge, genome-detective | doi:10.1101/2022.01.21.22269647 (party) went from centrifuge 1, genome-detective 12, 15 ties (genome-detective) with one configuration per study to centrifuge 0, genome-detective 9, 5 ties and 14 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-c3abcb1fbfb29cb1` | `two-study-conflict` | evmutation, tranception | doi:10.1101/2023.12.07.570727 (party) went from evmutation 3, tranception 15, 1 tie (tranception) with one configuration per study to evmutation 3, tranception 1, 0 ties and 15 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-c50c986603a470b5` | `two-study-conflict` | tranception, vespal | doi:10.1101/2023.12.07.570727 (party) went from tranception 17, vespal 1, 1 tie (tranception) with one configuration per study to tranception 2, vespal 1, 0 ties and 16 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-c7dde594d21e2285` | `two-study-conflict` | esm-1v, tranception | doi:10.1101/2023.12.07.570727 (party) went from esm-1v 3, tranception 14, 2 ties (tranception) with one configuration per study to esm-1v 0, tranception 1, 0 ties and 18 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-d0beb6a019b188e7` | `ordering-reversal` | polyphen2, primateai | doi:10.64898/2026.07.16.739080 (consensus) went from polyphen2 1, primateai 5, 0 ties (primateai) with one configuration per study to polyphen2 1, primateai 3, 0 ties and 2 comparisons that depend on which variant is picked (split). The pair is now reported as discrepancy-fa87d60c97aa6ec8. |
| `discrepancy-d194c8b448707ff4` | `two-study-conflict` | evo, aido-rna | doi:10.1093/bib/bbag098 (party) went from evo 5, aido-rna 0, 1 tie (evo) with one configuration per study to evo 0, aido-rna 0, 0 ties and 6 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-d24c4c0032dc7dc1` | `two-study-conflict` | progen2, tranception | doi:10.1101/2023.12.07.570727 (party) went from progen2 0, tranception 19, 1 tie (tranception) with one configuration per study to progen2 0, tranception 0, 0 ties and 20 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-de34f6389e26787e` | `ordering-reversal` | siphy, phylop | doi:10.1038/s41436-021-01265-z (consensus) went from siphy 0, phylop 6, 0 ties (phylop) with one configuration per study to siphy 0, phylop 3, 0 ties and 3 comparisons that depend on which variant is picked (split); doi:10.1038/s41588-023-01465-0 (outlier) went from siphy 3, phylop 1, 0 ties (siphy) with one configuration per study to siphy 0, phylop 0, 0 ties and 4 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-de4baabd59543adf` | `ordering-reversal` | geneformer, scgpt | doi:10.1186/s13059-025-03574-x (outlier) went from geneformer 5, scgpt 84, 8 ties (scgpt) with one configuration per study to geneformer 1, scgpt 49, 0 ties and 47 comparisons that depend on which variant is picked (split). The pair stays reported as discrepancy-1980d1e1d257348a, discrepancy-80cbd3e7a2363fde. |
| `discrepancy-dec6ace9a498c06c` | `ordering-reversal` | nucleotide-transformer, hyenadna | doi:10.1038/s41592-024-02523-z (consensus) went from nucleotide-transformer 19, hyenadna 0, 0 ties (nucleotide-transformer) with one configuration per study to nucleotide-transformer 0, hyenadna 0, 0 ties and 19 comparisons that depend on which variant is picked (no verdict); doi:10.1101/2025.02.11.637758 (outlier) went from nucleotide-transformer 0, hyenadna 2, 0 ties (hyenadna) with one configuration per study to nucleotide-transformer 2, hyenadna 0, 0 ties and 2 comparisons that depend on which variant is picked (split); doi:10.3390/genes16101223 (consensus) went from nucleotide-transformer 3, hyenadna 1, 0 ties (nucleotide-transformer) with one configuration per study to nucleotide-transformer 2, hyenadna 0, 0 ties and 2 comparisons that depend on which variant is picked (split); doi:10.1186/s13059-025-03674-8 (consensus) went from nucleotide-transformer 1, hyenadna 1, 0 ties (split) with one configuration per study to nucleotide-transformer 1, hyenadna 0, 0 ties and 1 comparison that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-e05599ffec82fd2f` | `ordering-reversal` | nucleotide-transformer, evo | repository:https://github.com/markslab-daslab/rnagym (outlier) went from nucleotide-transformer 1, evo 3, 0 ties (evo) with one configuration per study to nucleotide-transformer 1, evo 1, 0 ties and 2 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-e5d071db722314d6` | `two-study-conflict` | chrombpnet, gena-lm | doi:10.1093/bioinformatics/btag427 (party) went from chrombpnet 1, gena-lm 3, 2 ties (gena-lm) with one configuration per study to chrombpnet 0, gena-lm 3, 0 ties and 3 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-e69a3e36da1a1ef8` | `two-study-conflict` | metalr, polyphen2 | doi:10.1186/s13059-025-03575-w (party) went from metalr 6, polyphen2 0, 0 ties (metalr) with one configuration per study to metalr 0, polyphen2 0, 0 ties and 6 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-e767b35a491c6f41` | `two-study-conflict` | panther-psep, sift | doi:10.1186/s13059-025-03575-w (party) went from panther-psep 5, sift 1, 0 ties (panther-psep) with one configuration per study to panther-psep 0, sift 1, 0 ties and 5 comparisons that depend on which variant is picked (no verdict). No disagreement between studies remains for this pair. |
| `discrepancy-e8f77dd036355fd3` | `ordering-reversal` | nt-v2, caduceus | doi:10.1038/s41467-025-65823-8 (outlier) went from nt-v2 0, caduceus 3, 0 ties (caduceus) with one configuration per study to nt-v2 7, caduceus 7, 1 tie (split); source:evidence-expansion-dna-foundation-models-2025-5d8ca9bc (consensus) went from nt-v2 0, caduceus 0, 1 tie (no verdict) with one configuration per study to nt-v2 4, caduceus 4, 1 tie (split). No disagreement between studies remains for this pair. |
| `discrepancy-ee4e9764074d9a0b` | `two-study-conflict` | chrombpnet, borzoi | doi:10.1093/bioinformatics/btag427 (party) went from chrombpnet 0, borzoi 5, 2 ties (borzoi) with one configuration per study to chrombpnet 0, borzoi 5, 0 ties and 2 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-f614080a531c182c` | `ordering-reversal` | fathmm-xf, polyphen2 | doi:10.1186/s13059-020-01954-z (consensus) went from fathmm-xf 16, polyphen2 1, 3 ties (fathmm-xf) with one configuration per study to fathmm-xf 14, polyphen2 1, 1 tie and 4 comparisons that depend on which variant is picked (split); doi:10.64898/2026.07.16.739080 (consensus) went from fathmm-xf 4, polyphen2 0, 2 ties (fathmm-xf) with one configuration per study to fathmm-xf 2, polyphen2 0, 0 ties and 4 comparisons that depend on which variant is picked (split). No disagreement between studies remains for this pair. |
| `discrepancy-f751e8d31b2c2117` | `ordering-reversal` | siphy, gerp | doi:10.1038/s41436-021-01265-z (consensus) went from siphy 0, gerp 5, 1 tie (gerp) with one configuration per study to siphy 0, gerp 4, 0 ties and 2 comparisons that depend on which variant is picked (split). The pair is now reported as discrepancy-2a8f187f8953811f. |

### Was the removal right? Ten removed findings in ID order

| ID | Verdict |
| --- | --- |
| `discrepancy-0fd88561eedbd7c2` | Right. Lee et al. 2026 favours MetaRNN only with the VARITY_ER variants; VARITY_R gives VARITY 3 to 1. |
| `discrepancy-1391f838245b107e` | Real signal lost. ProteinGym favours Tranception over ESM-1b with both retrieval variants (L: 15 to 4, M: 15 to 3) but not without retrieval. |
| `discrepancy-13f9d11c231d8b6c` | Real signal lost. Cubuk 2021 favours GERP 5 to 1 with cut-off b and with cut-off c, but the two disagree on two tests, which now count as favouring neither (4 of 6). |
| `discrepancy-1593d9dbfee36f07` | Real signal lost. Shen et al. 2025 favours Boltz-2 over Protenix with most single scorers (ipTM 26 to 2, min-iPAE 30 to 2); 10 scorer-dependent comparisons bring it to 26 of 38. |
| `discrepancy-19afbd79d4501258` | Real signal lost. Lee et al. 2026 favours SIFT over MutFormer with SIFT and with SIFT4G. |
| `discrepancy-1b316167f071db7e` | Right in form. Cubuk 2021 favours ClinPred only with REVEL cut-off a; the Lee against Livesey disagreement stays as `discrepancy-44c5c89fee6196fc`. |
| `discrepancy-29307751aa00b662` | Right in form. Lee et al. 2026 favours BayesDel only with addAF; the disagreement stays as `discrepancy-72e6c2fb0f199283`. |
| `discrepancy-2b4c7a65187a308b` | Right. Cubuk 2021 favours MVP only with VEST3 cut-off b (VEST3 is recorded under VEST4); VEST3 c and VEST4 are split. |
| `discrepancy-2bed2b1311dad57e` | Right. The Caduceus consensus rested on Manzo et al. 2025 with GENA-LM b-multi only (1 of 4 GENA-LM variants). |
| `discrepancy-2e38241654c727a4` | Real signal lost. Same as the Tranception case above, against ESM-2 15B. |

Five of the ten were right to go and five lost a disagreement that holds for each single variant. A further known loss: NT-bench (`doi:10.1038/s41592-024-02523-z`) favoured Nucleotide Transformer over HyenaDNA 19 to 0, but the 2.5B model trained from scratch is a tied candidate with the fine-tuned 2.5B models, so all 19 comparisons depend on the variant and the study takes no side (`discrepancy-dec6ace9a498c06c`).

The losses have two causes. The rule is stricter than "the verdict holds with each single variant": two cut-offs can each favour one tool overall while disagreeing on individual tests. And steps 1 to 3 cannot tell a study's main configuration from an ablation or a secondary scorer (Tranception without retrieval, NT trained from scratch, Boltz-2 speed settings). A missed lead costs less than a false one sent to a model's developers, so the loss is accepted here; grounding results to a checkpoint or version would remove both causes.

## Group 2 findings

Of the eight findings removed by the first rule because ID order picked an older version or a different cut-off, six fire with their release IDs: `discrepancy-76d25ae738f80d2a`, `discrepancy-7cd8cc251bdca54e`, `discrepancy-af01783fdc4324ed`, `discrepancy-98ead8f1c5713667`, `discrepancy-b974ac024265dce8`, `discrepancy-2d630db84ea8f65e`. Two do not: `discrepancy-13f9d11c231d8b6c` (DANN against GERP, see above) and `discrepancy-2b4c7a65187a308b` (MVP against VEST4, see above).

## The two findings no longer reported since 29 November

`discrepancy-525701324fd7ce39` and `discrepancy-25ab02fe01e2a455` stay in the ledger. Under this rule the counts in `doi:10.1038/s41467-025-65823-8` are unchanged: HyenaDNA 10, DNABERT-2 4, 1 tie, and HyenaDNA 8, GROVER 6, 1 tie, both split. No comparison depends on the variant there.

## Weaknesses in steps 1 to 3

- Step 2 (most results in the study) can keep a smaller model and drop a larger one that the study tested on fewer tasks. Known for GUANinE Evo 2 (1B kept, 7B dropped), and a scan of parsed sizes finds it in 28 more comparisons over five study and model pairs: GUANinE Nucleotide Transformer v3 (100M kept, 650M dropped), Buzkova et al. 2026 Nucleotide Transformer (a 650M v3 configuration kept, a 2.5B v1 one dropped), and the HyRA results for ESM-2 (650M kept, 3B dropped), ESM C (600M kept, 6B dropped) and DPLM (650M kept, 3B dropped). Uncommon, but more than one case. Comparing parsed size before the study count when both configurations have a size would fix it; it is not changed here.
- Step 3 cannot separate sizes it does not parse: RITA S, M, L and XL; RiNALMo micro, mega and giga; Tranception S, M and L. These stay tied candidates. ESM-1v single against ensemble, Tranception with and without retrieval, and NT 2.5B trained from scratch against fine-tuned are not size differences at all.

## One paper counted as two studies

Feng et al. 2025 (`doi:10.1038/s41467-025-65823-8`) has results under two study keys. The `amp-feng-20261007-result-*` results (138) and the non-SD4 `feng-dna-fm-*` results (254) cite source `evidence-expansion-dna-foundation-models-2025-5d8ca9bc`, a PubMed Central record with no `doi`. The `feng-dna-fm-20261014-result-sd4-*` results (177) cite `feng-dna-fm-20261013-source-supplementary-data`, which has the DOI. So the paper counts as two studies.

`discrepancy-d257a361d785af4c` (GROVER against Caduceus) is an ordering reversal only because of this: its consensus is the two Feng keys and nothing else. `discrepancy-a91a1f5428c97f66` also lists both keys, but one is split and two other studies agree, so it does not depend on the double count. To fix it, `evidence-expansion-dna-foundation-models-2025-5d8ca9bc` needs `doi` 10.1038/s41467-025-65823-8, or a `companion_of` link to `feng-dna-fm-20261013-source-supplementary-data`. That is not changed here.

## How the two finders were checked

`kb/discrepancies.py` (on `kb/build/kb.sqlite` after `kb/migrate.py`) and the graph build (`npm run kg:bundle`, `public/kg/discrepancies.json`) wrote byte-identical files. `kb/tests/test_discrepancies.py` and `scripts/kg/tests/test_build.py` test both.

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
