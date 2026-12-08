# Genomic Foundation-Model Linking and Diagnostic QC Batch (2026-12-08)

Prepared by automated agents. No human review is claimed.

## Summary of Changes (213 link-only record edits)

This batch adds missing graph edges (`links`) only. No record IDs, numeric values, units, statuses, descriptions, or source hashes were altered.

1. **`configuration_of` links (199 records):**
   - `feng-dna-fm-20261013-*` / `feng-dna-fm-20261014-*` (148 records): linked to canonical parents `regulatory-variant-20261009-model-caduceus` (`Caduceus`), `discovery-model-dnabert-2` (`DNABERT-2`), and `regulatory-variant-20261009-model-hyenadna` (`HyenaDNA`) based on unambiguous configuration names (`Caduceus-Ph*`, `DNABERT-2*`, `HyenaDNA*`).
   - `dart-eval-method-*` (10 records): linked to `Caduceus` and `HyenaDNA`.
   - `nabench-method-*` (12 records): linked to `AIDO.RNA`, `BiRNA-BERT`, `DNABERT`, `Evo`, `GENA-LM`, `GENERator`, `HyenaDNA`, `RiNALMo`, and `RNAErnie`.
   - `mrnabench-method-*` (10 records): linked to `AIDO.RNA`, `DNABERT-S`, `ERNIE-RNA`, `Evo`, `HyenaDNA`, `Orthrus`, `RiNALMo`, `RNABERT`, `RNAErnie`, and `SpliceBERT`.
   - `geneb-method-*` (6 records): linked to `GENA-LM`, `GENERator`, `GenomeOcean`, and `Omni-DNA`.
   - `bend-method-*` (5 records): linked `bend-method-dnabert`, `bend-method-gena-lm-bert`, `bend-method-gena-lm-bigbird`, `bend-method-hyenadna-large`, `bend-method-hyenadna-tiny` to `DNABERT`, `GENA-LM`, and `HyenaDNA`.
   - `gue-method-dnabert-{3,4,5,6}-mer` (4 records): linked to `lit-genomics-20261011-gfmbench-model-dnabert` (`DNABERT`).
   - Diagnostic/clinical AMP configurations (4 records): `amp-config-dragen42-cnv-sv` and `amp-config-dragen42-phase4-runtime` linked to `cnv-20261009-method-dragen` (`DRAGEN`); `amp-20261007-ctdna-fragmentomics-configuration` linked to `ctdnafrag-20261009-method-delfi` (`DELFI`); `amp-20261007-dna-pathogens-configuration` linked to `dna-pathogen-20261011-wolf2026-service-karius` (`Karius`).

2. **`alias_of` links (10 duplicate model/method pairs):**
   - `gfm2-20261011-you2026-model-dnabert` -> `lit-genomics-20261011-gfmbench-model-dnabert` (`DNABERT`)
   - `lit-genomics-20261011-geneb-model-dnabert-s` -> `gfm2-20261011-buzkova2026-model-dnabert-s` (`DNABERT-S`)
   - `gfm2-20261011-datta2026-model-omni-dna` -> `lit-genomics-20261011-geneb-model-omni-dna` (`Omni-DNA`)
   - `lit-genomics-20261011-geneb-model-splicebert` -> `gfm2-20261011-you2026-model-splicebert` (`SpliceBERT`)
   - `lit-microbial-20261011-virobench-model-aido-rna` -> `lit-rna-20261011-rnalm-zeroshot-model-aido-rna` (`AIDO.RNA`)
   - `lit-microbial-20261011-virobench-model-birna-bert` -> `lit-rna-20261011-rnalm-zeroshot-model-birna-bert` (`BiRNA-BERT`)
   - `lit-microbial-20261011-virobench-model-mp-rna` -> `lit-rna-20261011-rnalm-zeroshot-model-mp-rna` (`MP-RNA`)
   - `lit-microbial-20261011-virobench-model-rinalmo` -> `lit-rna-20261011-rnalm-zeroshot-model-rinalmo` (`RiNALMo`)
   - `gfm2-20261011-datta2026-model-generator-v2` -> `lit-genomics-20261011-geneb-model-generator` (`GENERator`)
   - `lit-genomics-20261011-traitgym-method-phastcons` -> `somatic-oncogenicity-20261009-method-phastcons` (`phastCons`)

3. **`companion_of` split-study source links (4 records):**
   - `rewire-local-20261121-evo2ops-source-current-predictors` -> `rewire-local-20261121-evo2ops-source-results` (same commit `f8ae11c9a1c45505487c978b4cb7e064c4e59905` in `rewire-bio/evo2-cloud-operations`)
   - `evidence-expansion-p2-evidence-discovery-final-geneb-47975089c0ca` -> `lit-genomics-20261011-geneb-source-leaderboard` (`GENEB` arXiv v1 + leaderboard.json)
   - `benchmark-pages-20261127-batch1-geneb-leaderboard-source-paper` -> `lit-genomics-20261011-geneb-source-leaderboard` (`GENEB` arXiv v4 + leaderboard.json)
   - `benchmark-pages-20261127-batch1-genbench-source-paper` -> `lit-genomics-20261011-genbench-source-liu2024` (`GenBench` `arXiv:2406.01627v2`)

## Intentionally Untouched Records

- `somatic-oncogenicity-20261009-method-mvp` vs `uc20260930-model-mvp`: distinct methods sharing an acronym (missense variant predictor vs MS/MS retrieval model).
- `segmentnt-supplement-2025-method-*` (14 records): randomly initialized architecture ablations or SegmentNT-adapted encoder ablations whose descriptions state no pretrained model family attribution.
- `brca-20261009-config-cubuk2021-combined-*` (14 records) and `rewire-local-20261121-rdv2-configuration-lookups-*` (22 records): multi-model composite rules/ensembles, not single-model configurations.
- Configurations without an existing parent model/method record in `models.jsonl`/`methods.jsonl`: `bend-method-deepsea`, `bend-method-basset`, `bend-method-augustus`, `bend-method-resnet`, `nabench-method-{crafts,resm,structrfm}`, `alphagenome-2026-comparator-{3345062f39a14a1b,35ddb6f95c711f59,6fe20c10fe629804,c0a1a3adac98a0c4}`, `amp-oncology-rna-20261007-issue-11-config-enfusion-*`, `amp-config-cfmethyl-stacked-2022`. Creating new canonical model records is out of scope for a link-only change pass.
