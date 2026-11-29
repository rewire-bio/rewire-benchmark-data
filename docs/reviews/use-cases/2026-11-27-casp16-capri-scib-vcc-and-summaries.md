# Review of CASP16, CAPRI round 61, scIB, VCC 2026 mappings and Tier 1 summaries

Date: 2026-11-29
Batch directory: `data/omics/casp16-capri-scib-vcc-summaries-20261127`

## 1. Benchmark promotions and use-case mappings (7 protocols)

All seven target protocols, their seven dataset subsets, their 1,232 configurations, and their 1,307 evaluations were promoted from `discovered` to `source_checked` alongside verified `source_checked` results and primary artifacts whose SHA-256 hashes match the store records with zero open evidence concerns:

1. CASP16 protein domain (`acquired-protocol-8068932c1a23c9c3f049`, target `T1201-D1`, 90 evaluations, 270 results across GDT_TS, LDDT, and TMscore for first submitted model `model 1`) mapped as `proxy` to `use-case-structural-hypotheses-experiments`.
2. CAPRI round 61 predictors (`acquired-protocol-287b8fe8904985b6e420` T312.1, `acquired-protocol-95bb2d71a1d51316f506` T314.1, `acquired-protocol-e7121a74a668c30652c8` T315.1, `acquired-protocol-cedd42f89ef2860a1fc7` T316.1; 25 predictor `M01` evaluations and 100 results each) mapped as `proxy` to `use-case-structural-hypotheses-experiments`. Recorded that each target is an antibody-antigen interface and all four targets share the same antigen (`challenges/artifacts/capri-assessment.gz`).
3. scIB official RNA metrics export (`acquired-protocol-3f6fa62242423922b5f2`, dataset subset `pancreas`, 69 evaluations, 821 results across 13 scIB metrics) mapped as `direct` to `use-case-single-cell-data-integration`. Recorded that comparisons hold only within each `(scaling, features)` preprocessing setting across the four settings, that `scgen_full` (4 runs) and `scanvi_embed` (2 runs) use cell-type labels even though supervision is not tagged in `conditions`, that 145 missing matrix cells are preserved, and that `scib-kbet` and `scib-clisi` are already oriented higher-is-better. Updated `use-case-single-cell-data-integration` `evidence_gaps` to reflect three reviewed studies instead of two.
4. Virtual Cell Challenge 2026 (`acquired-protocol-7f9c60e5c29f16e44637`, dataset subset `vcc2026-val-1`, 1,048 evaluations, 1,048 `vcc-score` results) mapped as `proxy` to `use-case-genetic-perturbation-response`. Recorded that the source is a non-final validation snapshot (`is_final: false`, 300 perturbations across contexts A, B, and C), that negative scores are allowed (428 of 1,048 evaluations below zero, range `-1.014322` to `0.345223`), that only the composite score is extracted without the six sub-components, that submission and team labels are unresolved, and that this is a single study.

Independent verification outcome: 7 of 7 kept, 0 dropped, 5 caveat and gap additions applied.

## 2. Tier 1 use-case summaries (8 claims)

Three new Tier 1 summary claims were authored and reviewed (`genomic-sequence-element-annotation`, `missense-pp3-bp4-calibrated-evidence`, `rna-structure-prediction`), and five existing Tier 1 summary claims with stale pins were updated and re-pinned against the current boards and protocols (`patient-rna-splicing-validation`, `splicing-follow-up`, `regulatory-variant-gene-follow-up`, `brca1-brca2-germline-interpretation`, `rare-disease-candidate-ranking`).

Independent verification checked every figure, model rank interval, study count, comparison-group count, and denominator against `kb/build/boards.json` and the record store (8 of 8 required specific wording and count adjustments before pinning, all applied).
