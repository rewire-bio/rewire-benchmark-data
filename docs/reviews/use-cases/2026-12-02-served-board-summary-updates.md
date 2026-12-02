Prepared by agents. No human review is claimed.

# Served-board summary updates, 2026-12-02

Updated the four published summary claims whose board counts or ranked models changed when `kb/board.py` switched to the release-served judgements and evaluations (`public/omics/boards/2026-12-01-a45ef1095d9b.json`), and checked all other summary claims in the store against the same served boards file.

## Claims updated

### 1. `use-case-summary-regulatory-variant-gene-follow-up`

- **Before:** "Across all eight distinct studies on the cross-study comparison board (nine study entries on the board because Feng et al. 2025 is split across two records; 71 comparison groups total), 13 models are ordered: CADD (positions 1 to 2) and AlphaGenome (1 to 2) tie ahead of phyloP (3 to 7), GPN-MSA (3 to 8), Evo 2 (3 to 8), Sei (3 to 8), and Enformer (3 to 7), while ENCODE-rE2G and ABC remain unranked because their element-gene benchmarks are not connected to the variant-effect comparison group (alongside 29 single-study methods and 8 non-model records)."
- **After:** "Across the 8 studies and 47 comparisons on the cross-study comparison board, 10 models are ordered: CADD (position 1) leads ahead of Enformer (positions 2 to 4), phyloP (2 to 6), Sei (2 to 6), GPN-MSA (3 to 6), and Evo 2 (3 to 6), while AlphaGenome appears in only one study on the board and is not ranked (alongside 30 other single-study methods and 8 non-model entries), and ENCODE-rE2G and ABC remain unranked because their element-gene benchmarks are not connected to the variant-effect comparisons."
- **Served board figures (`regulatory-variant-gene-follow-up`):**
  - `counts.studies`: 8
  - `counts.groups`: 47
  - `counts.ranked`: 10
  - Top rows (`positions`, `strength`): `CADD` (`[1, 1]`, 0.943), `phyloP` (`[2, 6]`, 0.753), `Enformer` (`[2, 4]`, 0.732), `GPN-MSA` (`[3, 6]`, 0.713), `Evo 2` (`[3, 6]`, 0.636), `Sei` (`[2, 6]`, 0.513)
  - `not_ranked`: `AlphaGenome` (`one study`), `counts.one_study`: 31 (AlphaGenome plus 30 other single-study methods), `counts.not_a_model`: 8, `counts.not_connected`: 2 (`Activity-by-Contact (ABC)`, `ENCODE-rE2G`)

### 2. `use-case-summary-rare-disease-candidate-ranking`

- **Before:** "Across the eleven distinct studies (twelve study entries on the board because Feng et al. 2025 appears across two records) and 126 comparison groups on the cross-study comparison board, including ProteinGym, AlphaGenome Atlas, TraitGym, PhyloGPN, Livesey and Marsh 2025, Lu et al., TALOS, and Rewire's Evo 2 local runs, 45 variant-effect models are ordered (led with overlapping intervals by GEMME at positions 1 to 5, TranceptEVE at 1 to 4, AlphaGenome Variant Impact at 3 to 24, VARITY at 3 to 14, and AlphaMissense at 1 to 20), whereas the gene-ranking tools AMELIE, LIRICAL, PhenIX, and Exomiser are unranked on the board because they are not compared against the variant-effect comparison group (alongside 82 single-study methods and 22 non-model records)."
- **After:** "Across the 11 studies and 120 comparisons on the cross-study comparison board, including ProteinGym, AlphaGenome Atlas, TraitGym, PhyloGPN, Livesey and Marsh 2025, Lu et al., and Rewire's Evo 2 local runs, 44 variant-effect models are ordered (led with overlapping intervals by GEMME at positions 1 to 5, TranceptEVE at 1 to 4, AlphaGenome Variant Impact at 3 to 24, VARITY at 3 to 14, and AlphaMissense at 1 to 20), whereas the gene-ranking tools AMELIE, LIRICAL, PhenIX, and Exomiser are unranked on the board because they are not compared against the variant-effect comparisons (alongside 83 single-study methods and 22 non-model entries)."
- **Served board figures (`rare-disease-candidate-ranking`):**
  - `counts.studies`: 11 (ProteinGym, AlphaGenome Atlas, TraitGym, PhyloGPN, Livesey and Marsh 2025, Lu et al., Feng et al. 2025, Yuan et al. 2022, Yuan et al. 2024, Kafkas et al. 2025, and Rewire's Evo 2 local runs)
  - `counts.groups`: 120
  - `counts.ranked`: 44
  - Top rows (`positions`, `strength`): `GEMME` (`[1, 5]`, 0.991), `TranceptEVE` (`[1, 4]`, 0.99), `AlphaGenome Variant Impact (AVI)` (`[3, 24]`, 0.98), `VARITY` (`[3, 14]`, 0.976), `AlphaMissense` (`[1, 20]`, 0.974)
  - `counts.one_study`: 83
  - `counts.not_a_model`: 22
  - `counts.not_connected`: 4 (`AMELIE`, `Exomiser`, `LIRICAL`, `PhenIX`)

### 3. `use-case-summary-splicing-follow-up`

- **Before:** "Additional linked evidence comes from Feng et al. (2025), Nucleotide Transformer, You et al. (2026), Evo 2, the AlphaGenome Atlas, and Rewire's MFASS matched and v2 benchmarks; across all 11 studies and 77 comparison groups on the cross-study comparison board, 10 models are ordered (led with overlapping intervals by Pangolin at positions 1 to 3, AlphaGenome at 1 to 7, and SpliceAI at 2 to 5; 31 single-study methods and 1 non-model record remain unranked)."
- **After:** "Additional linked evidence comes from Feng et al. (2025), Nucleotide Transformer, You et al. (2026), Evo 2, the AlphaGenome Atlas, and Rewire's MFASS matched and v2 benchmarks; across 10 studies and 74 comparisons on the cross-study comparison board, 10 models are ordered (led with overlapping intervals by Pangolin at positions 1 to 5, AlphaGenome at 1 to 8, and SpliceAI at 1 to 5; 30 single-study methods remain unranked)."
- **Served board figures (`splicing-follow-up`):**
  - `counts.studies`: 10
  - `counts.groups`: 74
  - `counts.ranked`: 10
  - Top rows (`positions`, `strength`): `Pangolin` (`[1, 5]`, 0.846), `AlphaGenome` (`[1, 8]`, 0.837), `SpliceAI` (`[1, 5]`, 0.826)
  - `counts.one_study`: 30
  - `counts.not_a_model`: 0

### 4. `use-case-summary-missense-pp3-bp4-calibrated-evidence`

- **Before:** "All genome-wide calibrations are sensitive to ClinVar ascertainment, allele-frequency distributions, and training-set overlap, while additional proxy discrimination studies (ProteinGym, Livesey and Marsh 2025, Brandes et al. 2023, Evo 2, GPN-MSA, AlphaGenome Atlas, GUANinE, and Lu et al.) contribute relative variant ranking across 10 studies and 227 comparison groups on the board (47 models ordered with overlapping top intervals for AlphaMissense [1 to 4], GEMME [2 to 8], TranceptEVE [1 to 6], VARITY [3 to 11], and MetaRNN [1 to 7]; 73 single-study models unranked)."
- **After:** "All genome-wide calibrations are sensitive to ClinVar ascertainment, allele-frequency distributions, and training-set overlap, while additional proxy discrimination studies (ProteinGym, Livesey and Marsh 2025, Brandes et al. 2023, Evo 2, GPN-MSA, AlphaGenome Atlas, GUANinE, and Lu et al.) contribute relative variant ranking across 10 studies and 212 comparisons on the board (47 models ordered with overlapping top intervals for AlphaMissense [1 to 4], GEMME [2 to 8], TranceptEVE [1 to 6], VARITY [3 to 11], and MetaRNN [1 to 7]; 69 single-study models unranked)."
- **Served board figures (`missense-pp3-bp4-calibrated-evidence`):**
  - `counts.studies`: 10
  - `counts.groups`: 212
  - `counts.ranked`: 47
  - Top rows (`positions`, `strength`): `AlphaMissense` (`[1, 4]`, 0.999), `GEMME` (`[2, 8]`, 0.997), `TranceptEVE` (`[1, 6]`, 0.997), `VARITY` (`[3, 11]`, 0.991), `MetaRNN` (`[1, 7]`, 0.989)
  - `counts.one_study`: 69

## Other summary claims checked

Checked all 32 summary claims in `data/evidence/claims/*.jsonl` (24 published, 8 unpublished). Only four other summary claims quote board counts or positions, and all four match the served boards file without change:

- `use-case-summary-genomic-sequence-element-annotation`: 4 studies, 105 comparison groups, 44 total models, 6 ordered (`Enformer` 1 to 4, `GENA-LM` 1 to 3, `Nucleotide Transformer` 1 to 3, `Caduceus` 4 to 5, `DNABERT-2` 3 to 5, `HyenaDNA` 6), 23 single-study methods, 15 non-model baselines. Matches served board.
- `use-case-summary-rna-structure-prediction`: 2 studies, 42 comparison groups, 2 ordered (`AlphaFold 3` 1 to 2, `RhoFold+` 1 to 2), 8 single-study methods unranked. Matches served board.
- `use-case-summary-patient-rna-splicing-validation`: 6 studies, 95 comparison groups, 3 ordered (`AlphaGenome` 1 to 2, `SpliceAI` 1 to 2, `Pangolin` 3), 18 single-study methods, 1 unconnected comparator (`FRASER`). Matches served board.
- `use-case-summary-brca1-brca2-germline-interpretation`: 8 studies, 48 comparison groups, 44 ordered (`MetaRNN` 1 to 3, `AlphaMissense` 1 to 2, `GEMME` 2 to 6, `EVE` 4 to 7, `VEST4` 3 to 5), 63 single-study methods, 15 non-model records. Matches served board.

The remaining 24 summary claims (16 published, 8 unpublished) do not quote cross-study comparison board figures.
