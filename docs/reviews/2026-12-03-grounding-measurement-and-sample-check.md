# Configuration grounding measurement and 40-item sample check

Date: 2026-12-03
Tool: `kb/ground.py` (`kb/ground.py@1`)
Scope: decision-only evaluation (nothing applied to the store) across the two real papers used in promotion and the 2,597 active unparented configurations in the store.

## 1. Real papers (cold promotion without pre-ingested paper configurations)

Both XML artifacts were pulled from `archive/objects-5` and ingested and promoted against a copy of the catalogue's models, methods, baselines, pipelines, services, and unrelated sources.

### Paper 1: `10.1093/bioinformatics/btaf417` (`2OMe-LM`, `54fe4db6f35c03d0d4f3ef4da720eb26a832199372c56d0956609ff07af750ee`)

Promoted configurations: 13

| Metric | Value | Count |
| --- | --- | --- |
| Decision | `grounded` | 0 |
| Decision | `new_model` | 1 |
| Decision | `baseline_or_method` | 8 |
| Decision | `undecided` | 4 |
| Rule | `paper_introduces_new_model` | 1 |
| Rule | `non_model_baseline_or_method` | 8 |
| Rule | `default_undecided` | 4 |

Breakdown:
- `2OMe-LM` (`configuration-0703790354bb9f3e0906`): `new_model` (`paper_introduces_new_model`). Proposal carries DOI `10.1093/bioinformatics/btaf417`, GitHub `csubiogroup/2ome-lm`, web server URL `https://csuligroup.com:9200/2ome-lm`, and sentence from the paper abstract/results.
- `2OMe-LM-exclude-LM`, `2OMe-LM-exclude-word2vec`: `baseline_or_method` (`non_model_baseline_or_method`, ablation variants).
- `GloVe + MLP`, `GloVe + TextCNN + MLP`, `GloVe + Transformer + MLP`, `Word2vec + MLP`, `Word2vec + TextCNN + MLP`, `Word2Vec + Transformer + MLP`: `baseline_or_method` (`non_model_baseline_or_method`, classical embedding and backbone compositions).
- `BERT2OME` (DOI `10.1109/tcbb.2023.3237769`, GitHub `seferlab/bert2ome`), `H2Opred` (`https://balalab-skku.org/h2opred`), `Meta-2OM` (`http://kurata35.bio.kyutech.ac.jp/meta-2om`), `NmRF` (`http://lab.malab.cn/∼acy/nmrf`): `undecided` (`default_undecided`, external predictors with no matching public `model` record in the store).

### Paper 2: `10.1186/s13321-024-00920-2` (`CLAPE-SMB`, `5ff537854494ba9db1e1b29f69ecc14acb2ad0a334d2987f3c5e9bba1ad311c5`)

Promoted configurations: 4

| Metric | Value | Count |
| --- | --- | --- |
| Decision | `grounded` | 0 |
| Decision | `new_model` | 1 |
| Decision | `baseline_or_method` | 0 |
| Decision | `undecided` | 3 |
| Rule | `paper_introduces_new_model` | 1 |
| Rule | `default_undecided` | 3 |

Breakdown:
- `CLAPE-SMB` (`configuration-8510679609c43438649b`): `new_model` (`paper_introduces_new_model`). Proposal carries DOI `10.1186/s13321-024-00920-2` and GitHub `juewangthu/clape-smb`.
- `DeepProSite` (DOI `10.1093/bioinformatics/btad718`), `GraphBind` (DOI `10.1093/nar/gkab044`), `P2Rank` (DOI `10.1186/s13321-018-0285-8`): `undecided` (`default_undecided`, external predictors with no matching public `model` record in the store).

## 2. Active unparented configurations in the store (2,597 records)

Run command: `kb/ground.py --store-unparented` (decisions only; nothing written to store records).

Total evaluated: 2,597

| Category | Key | Count |
| --- | --- | --- |
| Decision | `grounded` | 216 |
| Decision | `new_model` | 2 |
| Decision | `baseline_or_method` | 45 |
| Decision | `undecided` | 2,334 |
| Rule | `rule_1_exact_name_or_alias` | 209 |
| Rule | `rule_2_name_plus_size_or_checkpoint` | 7 |
| Rule | `rule_3_source_identifier` | 0 |
| Rule | `rule_4_ambiguous_or_variant_conflict` | 32 |
| Rule | `non_model_baseline_or_method` | 45 |
| Rule | `paper_introduces_new_model` | 2 |
| Rule | `default_undecided` | 2,302 |

Notes on counts:
- All 216 `grounded` decisions pass `kb/verify.py`'s configuration grounding name and public-parent check (216/216).
- The 2 `new_model` decisions are `paper-model-1008740464cdd2bd0f` (`2OMe-LM`) and `reported-model-7f5b8234967c54` (`2OMe-LM`), matching the cached `2ome-lm-2025` XML source.
- Most `default_undecided` records are competition/challenge submission labels (`acquired-configuration-*`, 1,716 records including CAFA3, CASP16, and VCC submissions) or external comparators whose models are not yet catalogued.
- `Rule 4` caught 32 ambiguous or version/variant-conflicting configurations (for example, duplicate unlinked models for `DNABERT`, `AIDO.RNA`, `BiRNA-BERT`, `RiNALMo`, `SpliceBERT`, `GENERator`, `Omni-DNA`, `UniRep`, `Transformer`, `CNN`; and version/variant differences such as `Genie 2`, `MULAN-ESM2 S`, `Protenix-v1 (MSA)`, `Evo_1.5_8k_base`, `DNABERT (6-mer)`, and `GENA-LM BERT`).
- Cross-kind collisions such as `GENIE3` (matching `method` record `discovery-model-genie3`) were separated from `Genie 3` (`model` record `discovery-model-genie-3`) and classified as `baseline_or_method`.

## 3. Random sample of 40 grounded decisions checked against the opposite hypothesis

Sampling procedure:
- Pool from the two cold-promoted papers: 0 `grounded` (since `2OMe-LM`, `CLAPE-SMB`, and their comparators do not yet have public `model` records in the store).
- Pool from the store: 216 `grounded` decisions sorted by `configuration_id`.
- Fixed seed: `random.Random(20261203).sample(store_grounded, 40)`.

Each row states the strongest reason the assigned `parent_id` (and optional `checkpoint`) might be wrong, whether that objection holds, and the verdict.

| # | Configuration ID | Reported name | Parent ID (rule, checkpoint) | Strongest reason parent might be wrong | Objection holds? | Verdict |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `feng-dna-fm-20261013-config-t1-human-tfbs-3-dnabert-2` | `DNABERT-2` | `discovery-model-dnabert-2` (`rule_1`, `None`) | Store has a second public `DNABERT-2` model (`catalog-model-dnabert-2`), separate `DNABERT` and `DNABERT-S` models, and `discovery-model-dnabert-2` has status `discovered`. | No: `catalog-model-dnabert-2` explicitly links `alias_of` `discovery-model-dnabert-2` (same MAGICS-LAB DNABERT-2 identity, 44 configs already linked), status `discovered` is public, and configuration explicitly specifies `DNABERT-2`. | Correct |
| 2 | `feng-dna-fm-20261013-config-t1-coding-dnabert-2` | `DNABERT-2` | `discovery-model-dnabert-2` (`rule_1`, `None`) | Same as row 1 (`catalog-model-dnabert-2` `alias_of` duplicate and `discovered` status). | No: `catalog-model-dnabert-2` is consolidated onto `discovery-model-dnabert-2` via `alias_of`, and reported name is exact `DNABERT-2`. | Correct |
| 3 | `feng-dna-fm-20261013-config-t1-promoter-all-300-bps-dnabert-2` | `DNABERT-2` | `discovery-model-dnabert-2` (`rule_1`, `None`) | Same as row 1 (`catalog-model-dnabert-2` `alias_of` duplicate and `discovered` status). | No: same `alias_of` canonical model identity (`discovery-model-dnabert-2`), passing verifier and PR gate checks. | Correct |
| 4 | `feng-dna-fm-20261014-config-t2-human-vs-worm-hyenadna` | `HyenaDNA` | `regulatory-variant-20261009-model-hyenadna` (`rule_1`, `None`) | Six `pipeline` records (`mimic` / `mrnabench`) overlap on `HyenaDNA`, and Feng et al. evaluated `Hyena-160K` while the parent model lacks a `checkpoints` array. | No: overlapping records are `pipeline` records rather than competing `model` records; `regulatory-variant-20261009-model-hyenadna` is the unique public `HyenaDNA` model spanning 32 kb to 1 Mb checkpoints. | Correct |
| 5 | `feng-dna-fm-20261013-config-t1-promoter-nontata-70-bps-grover` | `GROVER` | `lit-genomics-20261011-geneb-model-grover` (`rule_1`, `None`) | Could `GROVER` in this benchmark use a retrained variant or wrong checkpoint of GROVER? | No: unique canonical `GROVER` model, Feng et al. state "its only published checkpoint", and decision conservatively leaves `checkpoint=None`. | Correct |
| 6 | `reported-model-d0d5df2beb02b2` | `ESM-2` | `discovery-model-esm-2` (`rule_1`, `None`) | Store has `catalog-model-esm-2` (`alias_of` `discovery-model-esm-2`), plus `ESM-1b`, `ESM-1v`, `ESM-C`, and parent status is `discovered`; config uses `8M` version. | No: `catalog-model-esm-2` is `alias_of` `discovery-model-esm-2` (44 existing configs), config sources cite `facebookresearch/esm` `ESM-2`, and `8M` is preserved via `attributes.version`. | Correct |
| 7 | `feng-dna-fm-20261013-config-t1-enhancer-ensembl-dnabert-2` | `DNABERT-2` | `discovery-model-dnabert-2` (`rule_1`, `None`) | Same as row 1 (`catalog-model-dnabert-2` `alias_of` duplicate). | No: `catalog-model-dnabert-2` links `alias_of` `discovery-model-dnabert-2`, and reported name is exact `DNABERT-2`. | Correct |
| 8 | `feng-dna-fm-20261014-config-t3-yeast-h3k4me2-hyenadna` | `HyenaDNA` | `regulatory-variant-20261009-model-hyenadna` (`rule_1`, `None`) | Same as row 4 (six `pipeline` overlaps and downstream RF head over frozen embeddings). | No: unique canonical `HyenaDNA` model; downstream probing head belongs on the `configuration` record. | Correct |
| 9 | `feng-dna-fm-20261014-config-t2-mouse-tfbs-5-grover` | `GROVER` | `lit-genomics-20261011-geneb-model-grover` (`rule_1`, `None`) | Same as row 5 (frozen-embedding + RF probing setup linked to base model). | No: unique public `GROVER` model; probing head is configuration-level. | Correct |
| 10 | `feng-dna-fm-20261013-config-t1-human-tfbs-3-grover` | `GROVER` | `lit-genomics-20261011-geneb-model-grover` (`rule_1`, `None`) | Same as row 5. | No: unique public `GROVER` model (`source_checked`). | Correct |
| 11 | `feng-dna-fm-20261013-config-t1-enhancer-ensembl-hyenadna` | `HyenaDNA` | `regulatory-variant-20261009-model-hyenadna` (`rule_1`, `None`) | Same as row 4 (`Hyena-160K` checkpoint under unversioned reported name `HyenaDNA`). | No: unique public `HyenaDNA` model (`source_checked`). | Correct |
| 12 | `mrnabench-method-ernie-rna` | `ERNIE-RNA` | `lit-rna-20261011-rnalm-zeroshot-model-ernie-rna` (`rule_1`, `None`) | mRNABench reports fine-tuned "best checkpoint", and other RNA models (`RNA-FM`, `RNA-MSM`, `MP-RNA`) share the `RNA` token. | No: `lit-rna-20261011-rnalm-zeroshot-model-ernie-rna` is the unique public `ERNIE-RNA` model (`source_checked`), distinct from other RNA LMs. | Correct |
| 13 | `feng-dna-fm-20261014-config-t3-yeast-h3k4me2-dnabert-2` | `DNABERT-2` | `discovery-model-dnabert-2` (`rule_1`, `None`) | Same as row 1. | No: `catalog-model-dnabert-2` links `alias_of` `discovery-model-dnabert-2`. | Correct |
| 14 | `feng-dna-fm-20261014-config-t3-d-melanogaster-4mc-grover` | `GROVER` | `lit-genomics-20261011-geneb-model-grover` (`rule_1`, `None`) | Same as row 5. | No: unique public `GROVER` model (`source_checked`). | Correct |
| 15 | `feng-dna-fm-20261014-config-t3-e-coli-4mc-hyenadna` | `HyenaDNA` | `regulatory-variant-20261009-model-hyenadna` (`rule_1`, `None`) | Same as row 4. | No: unique public `HyenaDNA` model (`source_checked`). | Correct |
| 16 | `nabench-method-space` | `SPACE` | `lit-genomics-20261011-geneb-model-space` (`rule_1`, `None`) | Short common uppercase word `"SPACE"` could collide with a non-genomic method or pipeline. | No: config description states `"SPACE: Nucleotide foundation model"`, matching the unique public `SPACE` supervised DNA model (`source_checked`). | Correct |
| 17 | `proteinbench-method-chroma` | `Chroma` | `lit-structure-20261011-scaffoldlab-model-chroma` (`rule_1`, `None`) | ProteinBench omits version (`v.0` vs `v.1`) and uses ProteinBench evaluation settings. | No: `configuration_of` links unversioned model configurations to the canonical `Chroma` model family (`source_checked`). | Correct |
| 18 | `nabench-method-lucavirus` | `LucaVirus` | `lit-microbial-20261011-virobench-model-lucavirus` (`rule_1`, `None`) | Could `LucaVirus` be a variant of `LucaOne` requiring `LucaOne` as parent instead? | No: store holds `LucaVirus` as its own first-class `model` record (`lit-microbial-20261011-virobench-model-lucavirus`, `source_checked`). | Correct |
| 19 | `feng-dna-fm-20261013-config-t1-human-tfbs-5-dnabert-2` | `DNABERT-2` | `discovery-model-dnabert-2` (`rule_1`, `None`) | Same as row 1. | No: `catalog-model-dnabert-2` links `alias_of` `discovery-model-dnabert-2`. | Correct |
| 20 | `proteinbench-method-frameflow` | `FrameFlow` | `lit-structure-20261011-scaffoldlab-model-frameflow` (`rule_1`, `None`) | ProteinBench uses fixed default settings under unversioned `FrameFlow` label. | No: `lit-structure-20261011-scaffoldlab-model-frameflow` is the unique canonical `FrameFlow` model (`source_checked`). | Correct |
| 21 | `proteingym-method-unirep-evotuned` | `UniRep evotuned` | `uc20260930-model-unirep-evotuned` (`rule_1`, `None`) | `source_locator` reads `Table 2, row(Hybrid UniRep evotuned)` while `name` is `UniRep evotuned`, and un-evotuned `UniRep` models exist. | No: `"Hybrid"` is the ProteinGym Table 2 section grouping (`proteingym-method-unirep` is in the `Protein` section), and sibling verified config `uc20260930-proteingym-amfr-config-unirep-evotuned` already links to `uc20260930-model-unirep-evotuned`. | Correct |
| 22 | `feng-dna-fm-20261014-config-t2-human-vs-worm-grover` | `GROVER` | `lit-genomics-20261011-geneb-model-grover` (`rule_1`, `None`) | Same as row 5. | No: unique public `GROVER` model (`source_checked`). | Correct |
| 23 | `reported-model-d25dab1a9c4fff` | `ESM-2` | `discovery-model-esm-2` (`rule_1`, `None`) | Same as row 6 (`catalog-model-esm-2` `alias_of` duplicate and `discovered` status; evaluated in `pst-2025`). | No: `catalog-model-esm-2` links `alias_of` `discovery-model-esm-2`, config cites `facebookresearch/esm`, and `ESM-2` matches directly. | Correct |
| 24 | `feng-dna-fm-20261014-config-t3-yeast-h3k4me3-hyenadna` | `HyenaDNA` | `regulatory-variant-20261009-model-hyenadna` (`rule_1`, `None`) | Same as row 4. | No: unique canonical `HyenaDNA` model (`source_checked`). | Correct |
| 25 | `feng-dna-fm-20261013-config-t1-promoter-nontata-70-bps-dnabert-2` | `DNABERT-2` | `discovery-model-dnabert-2` (`rule_1`, `None`) | Same as row 1. | No: `catalog-model-dnabert-2` links `alias_of` `discovery-model-dnabert-2`. | Correct |
| 26 | `feng-dna-fm-20261014-config-t3-yeast-h3k79me3-dnabert-2` | `DNABERT-2` | `discovery-model-dnabert-2` (`rule_1`, `None`) | Same as row 1. | No: `catalog-model-dnabert-2` links `alias_of` `discovery-model-dnabert-2`. | Correct |
| 27 | `proteingym-method-trancepteve-m` | `TranceptEVE M` | `uc20260930-model-trancepteve` (`rule_2`, `TranceptEVE M`) | Trailing `M` token might represent an independent model variant (`Tranception` vs `TranceptEVE`) rather than a size checkpoint. | No: `uc20260930-model-trancepteve` explicitly records checkpoints `['TranceptEVE S', 'TranceptEVE M', 'TranceptEVE L']`, and ProteinGym itself scores that medium size variant. | Correct |
| 28 | `feng-dna-fm-20261014-config-t3-yeast-h3k4me1-dnabert-2` | `DNABERT-2` | `discovery-model-dnabert-2` (`rule_1`, `None`) | Same as row 1. | No: `catalog-model-dnabert-2` links `alias_of` `discovery-model-dnabert-2`. | Correct |
| 29 | `reported-model-7c595040de69bc` | `GenePT-w` | `lit-cells-networks-20261011-chen2026-model-genept` (`rule_1`, `None`) | `-w` suffix could be an unrecorded variant differing from base `GenePT` or confused with `GenePT-s`. | No: `lit-cells-networks-20261011-chen2026-model-genept` explicitly records `reported_name='GenePT-w'` (`source_checked`) from the primary paper (`10.1101/2023.10.16.562533`). | Correct |
| 30 | `mrnabench-method-orthrus` | `Orthrus` | `lit-rna-20261011-rnagym-model-orthrus` (`rule_1`, `None`) | Four sibling records (`mimic-2026-mrnabench-method-orthrus`, `mrnabench-variants-2025-method-orthrus-*`) exist in the store. | No: those four siblings are `pipeline` / `configuration` records; `lit-rna-20261011-rnagym-model-orthrus` is the sole canonical `model` record named `Orthrus`. | Correct |
| 31 | `feng-dna-fm-20261014-config-t2-promoter-r-capsulatus-hyenadna` | `HyenaDNA` | `regulatory-variant-20261009-model-hyenadna` (`rule_1`, `None`) | Same as row 4. | No: unique canonical `HyenaDNA` model (`source_checked`). | Correct |
| 32 | `feng-dna-fm-20261013-config-gtex-grover` | `GROVER` | `lit-genomics-20261011-geneb-model-grover` (`rule_1`, `None`) | Same as row 5 (`GTEx` variant uses averaged phased alleles). | No: phased-allele averaging is a configuration property; parent model is still `GROVER` (`source_checked`). | Correct |
| 33 | `pfmbench-method-protgpt2` | `ProtGPT2` | `uc20260930-model-protgpt2` (`rule_1`, `None`) | Parent description focuses on ProteinGym zero-shot evaluation rather than function prediction (`pfmbench`). | No: `uc20260930-model-protgpt2` is the unique public `ProtGPT2` model (`source_checked`), and `Table 3` only names `ProtGPT2` (checkpoint rightly left `None`). | Correct |
| 34 | `feng-dna-fm-20261014-config-t3-yeast-h3k36me3-grover` | `GROVER` | `lit-genomics-20261011-geneb-model-grover` (`rule_1`, `None`) | Same as row 5. | No: unique public `GROVER` model (`source_checked`). | Correct |
| 35 | `feng-dna-fm-20261014-config-t3-g-subterraneus-4mc-hyenadna` | `HyenaDNA` | `regulatory-variant-20261009-model-hyenadna` (`rule_1`, `None`) | Same as row 4. | No: unique canonical `HyenaDNA` model (`source_checked`). | Correct |
| 36 | `pfmbench-method-prostt5` | `ProstT5` | `lit-interactions-20261011-ppiemb-model-prostt5` (`rule_1`, `None`) | Sibling pipelines `CATHe2 + ProstT5` and `GSMFormer-PPI + ProstT5` mention `ProstT5`. | No: both siblings are composite `pipeline` records (`needs_review`), whereas `lit-interactions-20261011-ppiemb-model-prostt5` is the unique `ProstT5` `model` record (`source_checked`). | Correct |
| 37 | `feng-dna-fm-20261014-config-t3-g-pickeringii-4mc-hyenadna` | `HyenaDNA` | `regulatory-variant-20261009-model-hyenadna` (`rule_1`, `None`) | Same as row 4. | No: unique canonical `HyenaDNA` model (`source_checked`). | Correct |
| 38 | `beacon-model-rna-msm` | `RNA-MSM` | `gfm2-20261011-you2026-model-rna-msm` (`rule_1`, `None`) | Many other RNA/MSA models share tokens (`RNA-FM`, `MSA Transformer`), and BEACON fine-tunes `RNA-MSM` downstream. | No: `gfm2-20261011-you2026-model-rna-msm` is the unique public `RNA-MSM` model (`source_checked`). | Correct |
| 39 | `feng-dna-fm-20261014-config-t3-yeast-h3k9ac-grover` | `GROVER` | `lit-genomics-20261011-geneb-model-grover` (`rule_1`, `None`) | Same as row 5. | No: unique public `GROVER` model (`source_checked`). | Correct |
| 40 | `proteingym-method-rita-xl` | `RITA XL` | `uc20260930-model-rita` (`rule_2`, `RITA_xl`) | `XL` could be a separate architecture or unlinked variant rather than a checkpoint on `uc20260930-model-rita`. | No: `uc20260930-model-rita` explicitly records `RITA_xl` in `attributes.checkpoints` and is the unique `RITA` model (`source_checked`). | Correct |

### Summary of opposite-hypothesis check

- Sample size: 40 `grounded` decisions drawn at random (`seed=20261203`; 0 from the two real papers, 40 from the 216 `grounded` store decisions).
- Errors observed in the 40-item sample: **0 / 40 (0.0%)**.
- Pre-sampling rule refinements made after inspecting full preliminary outputs:
  1. Restricted Rule 2 checkpoint extension so a shared base name matching two unlinked `model` records (for example `GENERator` across `lit-genomics-20261011-geneb-model-generator` and `gfm2-20261011-datta2026-model-generator-v2`) stays `undecided` instead of auto-grounding when only one record lists `checkpoints`.
  2. Restricted Rule 1 `checkpoint` population so bare model names (`GROVER`, `ProstT5`, `ProtGPT2`) do not infer an unstated Hugging Face organization slug unless the paper explicitly prints that checkpoint string.

## 4. Unified rule measurements (second pass)

After merging configuration grounding onto `kb/ground.py` (canonical `model`, `method`, `service`, and same-study/source-confirmed `pipeline` grounding; generic architecture names in `kb/curation/generic_architecture_names.txt`; re-implementation trailing marker preservation; collision-free fused numerals; tightened control roles; and tightened tail rules in `kb/grounding_rules.py`), decisions were re-evaluated read-only at `e8832746^` (the commit before bulk configuration linking) and on current `main`.

### Store counts comparison

| Split | Total unparented | `grounded` | `new_model` | `baseline_or_method` | `undecided` |
| --- | ---: | ---: | ---: | ---: | ---: |
| Previous run (`e8832746^`) | 2,597 | 216 | 2 | 45 | 2,334 |
| Merged rule (`e8832746^`) | 2,597 | 234 | 2 | 27 | 2,334 |
| Merged rule (`main`) | 2,410 | 128 | 2 | 26 | 2,254 |

Counts by rule:
- At `e8832746^`: `rule_1_exact_name_or_alias` 227, `rule_2_name_plus_size_or_checkpoint` 7, `non_model_baseline_or_method` 27, `paper_introduces_new_model` 2, `rule_4_ambiguous_or_variant_conflict` 60, `generic_architecture_undecided` 11, `reimplementation_marker_undecided` 6, `default_undecided` 2,257.
- On `main`: `rule_1_exact_name_or_alias` 123, `rule_2_name_plus_size_or_checkpoint` 5, `non_model_baseline_or_method` 26 (`null_control` 8, unroled baselines 18), `paper_introduces_new_model` 2, `rule_4_ambiguous_or_variant_conflict` 47, `generic_architecture_undecided` 10, `reimplementation_marker_undecided` 4, `default_undecided` 2,193. All 128 `grounded` decisions on `main` pass `kb/verify.py`'s grounding check (128/128).

Differing `grounded` `(reported_name, parent_id)` pairs on `e8832746^` compared with the previous run:
- Removed (`8` rows): `ResNet` to `discovery-model-tape-resnet` (2 rows: generic architecture blocked across studies), `CPA*` to `perturbation-ahlmann-20261011-model-cpa` (1 row: trailing asterisk marked as re-implemented), `GAT`, `GCN`, `Graphormer`, `MPNN` to `DeepProtein` models (4 rows: generic architectures), `LSTM` to `discovery-model-tape-lstm` (1 row: generic architecture).
- Added (`26` rows): `GENIE3` to `discovery-model-genie3` (3 rows, previously `baseline_or_method`), `Kraken2` to `catalog-model-kraken2` (3 rows), `Kraken 2` to `discovery-model-kraken-2` (2 rows), `Arriba` to `rna-fusion-20261009-method-arriba` (2 rows), `STAR-Fusion` to `rna-fusion-20261009-method-star-fusion` (2 rows), `AlphaFold3` to `discovery-model-alphafold-3` (1 row: collision-free fused numeral), `Helix-mRNA` to `mrnabench-variants-2025-method-helix-mrna` (1 row: same-study pipeline), `Centrifuger` (`rna-pathogen-20261011-method-centrifuger`), `EVmutation` (`uc20260930-method-evmutation`), `EvoDiff-MSA` (`editjumps-20261115-method-evodiff-msa`), `EvoFlows` (`editjumps-20261115-method-evoflows`), `GEMME` (`uc20260930-method-gemme`), `Lancet` (`somatic-20261009-method-lancet`), `MetaMaps` (`dna-pathogen-20261009-method-metamaps`), `PROVEAN` (`somatic-oncogenicity-20261009-method-provean`), `Site-Independent` (`uc20260930-method-site-independent`), `Sourmash` (`dna-pathogen-20261009-method-sourmash`), `evotuning` (`editjumps-20261115-method-evotuning`), and `supervised-cnn` (`mrnabench-method-supervised-cnn`) (1 row each).

### Re-evaluation of the 188 existing bulk configuration links

- Reproduced (`same_parent`): **107**
- Different parent (`different_parent`): **0**
- Classified `baseline_or_method`: **1** (`paper-model-536a4bbdbe5a079837` `Transformer (no pretraining)`, previously linked to `lit-protein-20261011-deepprotein-model-transformer`, is a no-pretraining ablation)
- Left `undecided`: **80**, grouped by reason:
  - Missing `NT-v2` alias on `catalog-model-nt-v2` (48 rows)
  - Modifier, adaptation, feature-encoding, or version tails (`ESM-1b (mean/mut mean/per AA)` 3, `GENA-LM (fine-tuned/probed/zero-shot/zero-shot embedding)` 4, `Mistral-DNA (fine-tuned/probed/zero-shot/zero-shot embedding)` 4, `XGBoost (log CP10k / log scran)` 2, `Ridge (one-hot / one-hot + likelihoods)` 2, `DeepSequence (ensemble)` 1, `EVE (ensemble)` 1, `MSA Transformer (ensemble)` 1, `FRASER (2021 article implementation)` 1, `FrameDiff(latest)` 1, `C2S (GPT-2 Large)` 1; 21 rows total)
  - Cross-study benchmark probe pipelines without same-study or source confirmation (`UTRBERT-3mer` through `6mer` 4, `HyenaDNA-Large-1M` 1, `Evo_1.5_8k_base` 1, `Evo_1_8k_base` 1; 7 rows total)
  - Re-implementation asterisk (`CPA*`, `CPA* (noAdv)` on PerturBench; 2 rows)
  - Generic architecture across studies (`bend-method-resnet` `ResNet` linked to `beacon-model-resnet`; 1 row)
  - Duplicate `UniRep` record (`proteingym-method-unirep` ambiguous between `uc20260930-model-unirep` and `discovery-model-tape-unirep` `reported_name`; 1 row)

### Missing aliases, checkpoints, and duplicate records by affected row count

- **`NT-v2` / `NTv2` alias and checkpoints on `catalog-model-nt-v2`**: fixes **87** already-parented failing-verification rows (`NT-v2` 57 including 48 from the bulk linking pass, plus `NTv2-250M` 6, `NTv2-50M` 6, `NTv2-500M` 5, and other `NTv2-*` size/species variants).
- **`Caduceus-Ph` alias or variant record**: would resolve **50** active unparented rows (`Caduceus-Ph` 49, `Caduceus-Ph Long Sequence Input*` 1) plus 1 `needs_review` row and 1 failing-verification link.
- **`ESM-2` checkpoints (`t6_8M`, `t12_35M`, `t30_150M`, `t33_650M`, `t36_3B`, `t48_15B`)**: `discovery-model-esm-2` has zero recorded checkpoints; adding official checkpoints addresses the 3 parented `paper-model-*` ESM2 size rows (`ESM2 8M`, `ESM2 35M`, `ESM2 150M`), `ESM2-150M ...` (1 unparented), 3 underscore-named ESM2 rows (`ESM2_AMP_CSE`, `ESM2_AMPS`, `ESM2_DPM`), and standard size-suffixed variants (`ESM-2 650M`, `ESM-2 3B`, `ESM-2 15B`).
- **Duplicate `DNABERT` records (`gfm2-20261011-you2026-model-dnabert` and `lit-genomics-20261011-gfmbench-model-dnabert`)**: unblocks **7** active unparented rows (`DNABERT` 2, `Dnabert` 1, `DNABERT (3-mer)` through `(6-mer)` 4; plus `Dnabert_6`). Other exact duplicate models on `main`: `AIDO.RNA` (2), `RiNALMo` (2), `BiRNA-BERT` (2), `DNABERT-S` (1), `SpliceBERT` (1).
- **Duplicate `UniRep` / `TAPE` records**: `discovery-model-tape-unirep` carrying `reported_name: "Unirep"` conflicts with `uc20260930-model-unirep` (blocking **1** row, `proteingym-method-unirep`); generic `TAPE` `reported_name` values (`LSTM`, `ResNet`, `Transformer`) match **3** active unparented rows across unrelated studies that properly remain `undecided`.
