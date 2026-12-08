Prepared by agents. No human review is claimed.

# Genomic, RNA, and Diagnostic Linking and QC Pass, 2026-12-08

This pass links unparented DNA, RNA, and clinical diagnostic `configuration` records to existing canonical parent `model`, `method`, or `service` records, consolidates duplicate DNA/RNA model records via `alias_of`, and joins three split genomic studies via `companion_of`. Only `links` arrays were edited (`changes.jsonl`); no record IDs, numeric values, units, statuses, descriptions, or source hashes were modified.

## Summary of Changes (213 records edited)

1. **`configuration_of` links (199 records):**
   - `feng-dna-fm-20261013-*` / `feng-dna-fm-20261014-*` (148 records): linked to `regulatory-variant-20261009-model-caduceus` (`Caduceus`, 49), `discovery-model-dnabert-2` (`DNABERT-2`, 49), and `regulatory-variant-20261009-model-hyenadna` (`HyenaDNA`, 50).
   - `nabench-method-*` (12 records): linked to `AIDO.RNA`, `BiRNA-BERT`, `DNABERT`, `Evo`, `GENA-LM`, `GENERator`, `HyenaDNA`, `RiNALMo`, and `RNAErnie`.
   - `dart-eval-method-*` (10 records): linked to `Caduceus` (5) and `HyenaDNA` (5).
   - `mrnabench-method-*` (10 records): linked to `AIDO.RNA`, `DNABERT-S`, `ERNIE-RNA`, `Evo`, `HyenaDNA`, `Orthrus`, `RiNALMo`, `RNABERT`, `RNAErnie`, and `SpliceBERT`.
   - `geneb-method-*` (6 records): linked to `GENA-LM`, `GENERator`, `GenomeOcean`, and `Omni-DNA`.
   - `bend-method-*` (5 records): linked `bend-method-dnabert`, `bend-method-gena-lm-bert`, `bend-method-gena-lm-bigbird`, `bend-method-hyenadna-large`, and `bend-method-hyenadna-tiny` to `DNABERT`, `GENA-LM`, and `HyenaDNA`.
   - `gue-method-dnabert-{3,4,5,6}-mer` (4 records): linked to `lit-genomics-20261011-gfmbench-model-dnabert` (`DNABERT`).
   - Clinical diagnostic AMP configurations (4 records): `amp-config-dragen42-cnv-sv` and `amp-config-dragen42-phase4-runtime` linked to `cnv-20261009-method-dragen` (`DRAGEN`); `amp-20261007-ctdna-fragmentomics-configuration` linked to `ctdnafrag-20261009-method-delfi` (`DELFI fragmentation profile`); `amp-20261007-dna-pathogens-configuration` linked to `dna-pathogen-20261011-wolf2026-service-karius` (`Karius`).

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
   - `evidence-expansion-p2-evidence-discovery-final-geneb-47975089c0ca` -> `lit-genomics-20261011-geneb-source-leaderboard` (`GENEB` arXiv v1 and `leaderboard.json`)
   - `benchmark-pages-20261127-batch1-geneb-leaderboard-source-paper` -> `lit-genomics-20261011-geneb-source-leaderboard` (`GENEB` arXiv v4 and `leaderboard.json`)
   - `benchmark-pages-20261127-batch1-genbench-source-paper` -> `lit-genomics-20261011-genbench-source-liu2024` (`GenBench` `arXiv:2406.01627v2`)

### Intentionally Untouched Records

- `somatic-oncogenicity-20261009-method-mvp` vs `uc20260930-model-mvp`: distinct methods sharing an acronym (missense variant predictor vs MS/MS retrieval model).
- `segmentnt-supplement-2025-method-*` (14 records): randomly initialized architecture ablations or SegmentNT-adapted encoder ablations whose descriptions state no pretrained model family attribution.
- `brca-20261009-config-cubuk2021-combined-*` (14 records) and `rewire-local-20261121-rdv2-configuration-lookups-*` (22 records): multi-model composite rules/ensembles, not single-model configurations.
- Configurations without existing canonical parent records in the store: `bend-method-deepsea`, `bend-method-basset`, `bend-method-augustus`, `bend-method-resnet`, `nabench-method-{crafts,resm,structrfm}`, `alphagenome-2026-comparator-*`, `amp-oncology-rna-20261007-issue-11-config-enfusion-*`, and `amp-config-cfmethyl-stacked-2022`.

## Before vs After Impact

| Check / Metric | Before (`origin/main`) | After (`claude/genomic-linking-20261208`) | Delta |
| --- | --- | --- | --- |
| `unparented-configurations` audit findings | 2,419 | 2,220 | -199 (`new=0` across all audits) |
| Stranded results under `unparented-configurations` | 9,066 | 8,024 | -1,042 rescued |
| Active discrepancies (`kb/discrepancies.py`) | 162 (+9 resolved) | 181 (+10 resolved) | +19 active (+1 resolved); 28 new IDs (21 net new + 7 replacements), 8 expectedly replaced/dissolved |
| Curated model-pairs measured by >= 2 studies (`kb/curate.py`) | 43 | 49 | +6 |
| Curated model-pairs with cross-study order disagreement | 4 | 8 | +4 |

### Board Changes (`kb/board.py`)

- **`regulatory-variant-gene-follow-up`**: `not_a_model` dropped `5 -> 0` (5 `feng-dna-fm-*` GTEx whole-blood expression configurations linked); `Enformer` moved ahead of `Sei` (`0.576` vs `0.573`).
- **`cnv-detection-characterisation`**: `not_a_model` dropped `1 -> 0` (`amp-config-dragen42-cnv-sv` linked to `DRAGEN`); `DRAGEN` #1 strength tightened from `0.818` to `0.887`.
- **`brca1-brca2-germline-interpretation`**: `studies` dropped `8 -> 7` (48 -> 45 groups) after merging the two `evo2-cloud-operations` sources; `Evo 2` moved from #12 (`0.617`, positions `[8, 17]`) to #13 (`0.582`, positions `[9, 18]`) behind `ESM-1b` (`0.582`, positions `[7, 15]`).
- **`rare-disease-candidate-ranking`**: duplicate `lit-genomics-20261011-traitgym-method-phastcons` consolidated into `somatic-oncogenicity-20261009-method-phastcons`.

### Newly Unlocked DNA/RNA Discrepancy Highlights

- **`discrepancy-dd35d676b943a57d`** (`ordering-reversal`): GenBench (`arXiv:2406.01627v2`) ranks `DNABERT-2` above `DNABERT` in 35/39 comparisons; 2/2 other studies rank `DNABERT` above `DNABERT-2`.
- **`discrepancy-0fbb75dfe4f7e28c`** (`ordering-reversal`): `NABench` ranks `HyenaDNA` above `Nucleotide Transformer` in 21/27 comparisons; 3/3 other studies rank `Nucleotide Transformer` above `HyenaDNA`.
- **`discrepancy-30e43ee11846129f`** (`two-study-conflict`): `You et al. 2026` ranks `DNABERT` above `GENA-LM` (12/12), while `GenBench` ranks `GENA-LM` above `DNABERT` (35/39).
- **`discrepancy-e44d1413b79bba39`** (`two-study-conflict`): `mRNABench` ranks `DNABERT-S` above `HyenaDNA` (6/8), while `GENEB` ranks `HyenaDNA` above `DNABERT-S` (37/42).
- **`discrepancy-2feb56ff276f6927`** (`two-study-conflict`): `You et al. 2026` ranks `Nucleotide Transformer` above `SpliceBERT` (3/3), while `GENEB` ranks `SpliceBERT` above `Nucleotide Transformer` (32/42).
- Strengthened/merged existing conflicts: **`discrepancy-42011857514a9733`** (`Feng et al. 2025` `Caduceus > GROVER` expanded from 22/23 to **45/52**, conflicting with `GENEB` `GROVER > Caduceus` **39/40**); **`discrepancy-b90f059dac6b0e8b`** (`BacBench` `Evo > Evo 2` 10/13 now stands against **3/3** other studies).

### Discrepancy ID Transitions (8 Expected Changes, Recorded in Ledger for PR #604)

All 8 IDs reported in release `2026-12-08-64b449ed29dc` that changed ID are recorded in `kb/curation/discrepancy_ids_not_reported.jsonl` (referencing `https://github.com/rewire-bio/rewire-benchmark-data/pull/604`) as follows:

1. `discrepancy-6289b4fcc5245b06` -> upgraded from `two-study-conflict` to `ordering-reversal` **`discrepancy-e61a59fb153484b3`** (`Nucleotide Transformer` vs `GENA-LM`) after linking `bend-method-gena-lm-*`, `nabench-method-gena-lm-large`, and `geneb-method-gena-lm-large-t2t`.
2. `discrepancy-575366601b1f3089` -> upgraded to `ordering-reversal` **`discrepancy-13d83808b7d93bf9`** (`RNA-FM` vs `SpliceBERT`) after linking `mrnabench-method-splicebert`.
3. `discrepancy-89c4be1cc4090cf4` -> upgraded to `ordering-reversal` **`discrepancy-ace7a898cd999872`** (`RNAErnie` vs `SpliceBERT`) after linking `mrnabench-method-*` and `nabench-method-rnaernie`.
4. `discrepancy-cf61794efca77069` -> upgraded to `ordering-reversal` **`discrepancy-d35b238ad04a888e`** (`RNA-MSM` vs `SpliceBERT`) after linking `mrnabench-method-splicebert`.
5. `discrepancy-175128b829e1b42e` -> upgraded to `ordering-reversal` **`discrepancy-3e9818ad9b46ef95`** (`Nucleotide Transformer` vs `RNAErnie`) after linking `nabench-method-rnaernie` and `mrnabench-method-rnaernie`.
6. `discrepancy-1be866f365446e7a` -> moved to **`discrepancy-f495f3fb5fa84ad6`** (`DNABERT` vs `RNA-MSM`) via `alias_of` consolidation onto `lit-genomics-20261011-gfmbench-model-dnabert`.
7. `discrepancy-39d9092d64d1f720` -> moved to **`discrepancy-473f78f0fa9ac3ab`** (`DNABERT` vs `UTR-LM`) via `alias_of` consolidation onto `lit-genomics-20261011-gfmbench-model-dnabert`.
8. `discrepancy-13c99a7d8e71874b` (`RNA-FM` vs `RNAErnie` `ordering-reversal` on `wang2026`) -> resolved naturally into a 3-vs-2 multi-study split after linking `mrnabench-method-rnaernie` (9/10 `RNA-FM > RNAErnie`) and `nabench-method-rnaernie` (36/41 untied `RNA-FM > RNAErnie`), leaving three studies (`wang2026`, `mrnabench-2025`, `nabench`) favoring `RNA-FM` vs two (`you2026`, `rnagym`) favoring `RNAErnie`.

## Verification Commands Run

- `npm run records -- change data/omics/genomic-fm-linking-20261208/review.json data/omics/genomic-fm-linking-20261208 --changes data/omics/genomic-fm-linking-20261208/changes.jsonl`: SHACL validation passed (234,832 quads, 5,546 records, 2,975 link targets); recorded 213 changes.
- `npm run records -- check`: 97,618 records match their provenance.
- `npm run typecheck`: exited 0.
- `python3 kb/migrate.py && python3 kb/discrepancies.py ... && python3 kb/curate.py ... && python3 kb/audit.py ... && python3 kb/board.py ...`: succeeded with `new=0` across all audits; updated `kb/audits/baseline.json` (`--write-baseline`).
- `python3 -m unittest kb/tests/test_audits.py kb/tests/test_discrepancies.py kb/tests/test_board.py kb/tests/test_studies.py`: 65 tests passed (`OK`).
