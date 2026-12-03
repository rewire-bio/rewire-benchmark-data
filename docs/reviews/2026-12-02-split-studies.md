Prepared by agents. No human review is claimed.

# Split-study source pairs joined into single studies, 2026-12-02

The `split-studies` audit (`kb/audits/split_studies.py`) flagged 13 pairs of source records that come from the same work without sharing a `doi` attribute or a `companion_of` link. Because `kb/migrate.py`, `kb/board.py`, and `kb/discrepancies.py` group studies by `attributes.doi` and `companion_of`, those pairs were counted as separate studies.

Every source record and its archived or fetched full text was inspected before deciding. Public archive objects were downloaded from the `archive/objects-*` release mirrors; restricted (`t4-private`) objects and the Figshare v3 API record were fetched sequentially from their public addresses without a spoofed user agent, and every retrieved byte stream matched the SHA-256 recorded in `data/entities/sources.jsonl` or `data/archive/objects/*.jsonl`.

All 13 pairs are genuine single-work splits (9 underlying study groups across 11 modified source records).

## Summary of source changes

| Group | Edited record | Change | Findings resolved |
| --- | --- | --- | --- |
| Feng et al. 2025 (DNA FMs) | `evidence-expansion-dna-foundation-models-2025-5d8ca9bc` | Set `attributes.doi` to `10.1038/s41467-025-65823-8` | `split-studies-c355d03192ae528b` |
| AlphaGenome (Nature 2026) | `evidence-official-56e5abfb5f12f1cd3b20` | Set `attributes.doi` to `10.1038/s41586-025-10014-0` | `split-studies-e14d2fde1431e5fa`, `split-studies-6a4df30bed483b26` |
| Evo 2 (Nature 2026) | `evidence-official-8717ffb993cc8f7eddec` | Set `attributes.doi` to `10.1038/s41586-026-10176-5` | `split-studies-31cf0fd852cd1660`, `split-studies-890a724e2ab0e74a` |
| GlycanGT (Bioinformatics 2026) | `evidence-official-87c70bddba97a72a5e5d` | Set `attributes.doi` to `10.1093/bioinformatics/btag147` | `split-studies-29ee8d080c71360c` |
| FoldBench (Nat. Commun. 2025) | `ucc-research-source-foldbench-paper` | Set `attributes.doi` to `10.1038/s41467-025-67127-3` | `split-studies-0b8b643f7c0f137a` |
| scTab (Nat. Commun. 2024) | `ucc-research-source-sctab-paper` | Set `attributes.doi` to `10.1038/s41467-024-51059-5` | `split-studies-de41c100ef7f4cef` |
| PerturBench (arXiv 2408.10609) | `evidence-expansion-perturbench-5c480456` | Add `companion_of` link to `lit-cells-networks-20261011-perturbench-v4-source-wu2025` | `split-studies-e875857bde49c679` |
| CAFA3 Figshare archive (8135393 v3) | `acquired-source-7470044466b466152cf1`, `acquired-source-8594fdd08941d9338591`, `acquired-source-8729ad22565c7a738b41` | Set `attributes.doi` to `10.6084/m9.figshare.8135393.v3` on all three sheets | `split-studies-eda4f0a9ea8acb30`, `split-studies-10bbd35666828d6a`, `split-studies-e14e0d56ecef7f0d` |
| DART-Eval (NeurIPS 2024 / arXiv) | `evidence-expansion-p2-evidence-discovery-final-dart-4194b137ba55` | Add `companion_of` link to `dart-eval-regulatory-2024` | `split-studies-889613e34a67ac3c` |

## Per-finding evidence and second check

### 1. `split-studies-c355d03192ae528b`: Feng et al. 2025 paper XML and Supplementary Data 1-6

- **Records:**
  - `evidence-expansion-dna-foundation-models-2025-5d8ca9bc`: Europe PMC JATS XML for `PMC12663285` (`https://www.ebi.ac.uk/europepmc/webservices/rest/PMC12663285/fullTextXML`, SHA-256 `5d8ca9bcf88cc1b38ad667906a2e4699b1aefa6d31c6f49259784930353f3202`), no `doi`.
  - `feng-dna-fm-20261013-source-supplementary-data`: Springer Nature workbook `41467_2025_65823_MOESM3_ESM.xlsm` (SHA-256 `4804c801e0e054eca5f776617c18a6a0cb31d6ce3d2a7a52f70e4dda5b3abd7a`), `doi: "10.1038/s41467-025-65823-8"`.
- **Archived-text evidence:** The archived XML `5d8ca9bc...` prints `<article-id pub-id-type="doi">10.1038/s41467-025-65823-8</article-id>`, `<article-id pub-id-type="pmcid">PMC12663285</article-id>`, title "Benchmarking DNA foundation models for genomic and genetic tasks", authors Haonan Feng, Lang Wu, Bingxin Zhao, Chad Huff, Jianjun Zhang, journal *Nature Communications*, and lists `<supplementary-material>` "Supplementary Data 1-6". The `.xlsm` workbook `4804c801...` contains the 7 sheets (`5mC`, `6mA`, TFBS, Enhancer, etc.) corresponding to those supplementary tables.
- **Decision:** Same work. Filled `attributes.doi = "10.1038/s41467-025-65823-8"` on `evidence-expansion-dna-foundation-models-2025-5d8ca9bc`.
- **Opposite-hypothesis check:** The strongest reason they might differ is that the workbook's Springer URL does not appear inside the XML bytes, and `evidence-expansion-dna-foundation-models-2025-5d8ca9bc` cites its own extracted main-text tables while `feng-dna-fm-20261013-source-supplementary-data` cites the workbook. That does not hold because `PMC12663285` explicitly prints DOI `10.1038/s41467-025-65823-8` in `<article-id>` and lists Supplementary Data 1-6, and the superseded record `dna-foundation-models-2025` for the exact same `PMC12663285` XML SHA-256 already held `doi: "10.1038/s41467-025-65823-8"`.

### 2. `split-studies-e14d2fde1431e5fa`: AlphaGenome XML and Supplementary Methods PDF

- **Records:**
  - `evidence-official-56e5abfb5f12f1cd3b20`: Europe PMC JATS XML for `PMC12851941` (record SHA-256 `d159b791fc6cb7b679c151727b7b05a6e5b6388b08a89b675014983d85b6df36`; archived and live EPMC XML SHA-256 `50d10530afd474d85702813bc9c9e5431406515e44f3425d64603fdb647fee13`), no `doi`.
  - `source-alphagenome-nature2026-supplementary-methods`: Publisher PDF `41586_2025_10014_MOESM1_ESM.pdf` (fetched SHA-256 `86b2e6a07543e3c201e2e157a3e9c6eb5235ff13eb8a5224f6fcb6fe1808d4c0`, matching record), `doi: "10.1038/s41586-025-10014-0"`.
- **Archived-text evidence:** Both the archived `50d10530...` XML and a fresh fetch of `PMC12851941/fullTextXML` carry `<article-id pub-id-type="doi">10.1038/s41586-025-10014-0</article-id>`, title "Advancing regulatory variant effect prediction with AlphaGenome", and `<supplementary-material>` "Supplementary Information". Page 1 of `41586_2025_10014_MOESM1_ESM.pdf` prints `https://doi.org/10.1038/s41586-025-10014-0` and page 2 lists the same title and authors (Ziga Avsec, Natasha Latysheva, Jun Cheng et al., Google DeepMind).
- **Decision:** Same work. Filled `attributes.doi = "10.1038/s41586-025-10014-0"` on `evidence-official-56e5abfb5f12f1cd3b20`.
- **Opposite-hypothesis check:** The strongest reason they might differ is that the earlier retrieval SHA-256 (`d159b791...`) on `evidence-official-56e5abfb5f12f1cd3b20` differs from the archived `50d10530...` snapshot. That does not hold because both snapshots come from `PMC12851941/fullTextXML` (verified in the archive object's `source_ids` list and live EPMC), which is the PMC deposit of `doi:10.1038/s41586-025-10014-0`.

### 3. `split-studies-6a4df30bed483b26`: AlphaGenome XML and Supplementary Tables XLSX

- **Records:**
  - `evidence-official-56e5abfb5f12f1cd3b20`: `PMC12851941` XML (above), no `doi`.
  - `source-alphagenome-nature2026-tables`: Publisher workbook `41586_2025_10014_MOESM3_ESM.xlsx` (archived SHA-256 `833cb78b6ae6fe39415cfff296ac00c48d800326139f13eb307531a1cc133154`), `doi: "10.1038/s41586-025-10014-0"`.
- **Archived-text evidence:** `PMC12851941` prints DOI `10.1038/s41586-025-10014-0` and lists "Supplementary Tables: This file contains Supplementary Tables 1-11". The archived `833cb78b...` workbook's index sheet lists `Suppl. Table 1: Track metadata (summary)` through `Suppl. Table 11` for AlphaGenome.
- **Decision:** Same work. Joined via `attributes.doi = "10.1038/s41586-025-10014-0"` on `evidence-official-56e5abfb5f12f1cd3b20`.
- **Opposite-hypothesis check:** The strongest reason they might differ is that the `.xlsx` workbook itself does not embed a DOI string in its first sheet cells. That does not hold because its canonical URL embeds `art%3A10.1038%2Fs41586-025-10014-0/MediaObjects/41586_2025_10014_MOESM3_ESM.xlsx` and its contents (`Suppl. Table 1` to `11`, AlphaGenome track and variant performance) match the supplementary tables declared in `PMC12851941`.

### 4. `split-studies-31cf0fd852cd1660`: Evo 2 XML and Supplementary Data 1 XLSX

- **Records:**
  - `evidence-official-8717ffb993cc8f7eddec`: Europe PMC JATS XML for `PMC13128491` (archived SHA-256 `d043dbda49e023ef6b70e36e7ca7832bda6b7af6c5934368e8778a7f23cda8bd`), no `doi`.
  - `gfm-guides-20261014-evo2-brixi2026-source-supplementary-data-1`: Publisher workbook `41586_2026_10176_MOESM3_ESM.xlsx` (archived SHA-256 `159f321775d634d9ed53b7a81c5cc1b5ef3d407880997e0f8c69bb8315a20a51`), `doi: "10.1038/s41586-026-10176-5"`.
- **Archived-text evidence:** The archived XML `d043dbda...` prints `<article-id pub-id-type="doi">10.1038/s41586-026-10176-5</article-id>`, `<article-id pub-id-type="pmcid">PMC13128491</article-id>`, title "Genome modelling and design across all domains of life with Evo 2", authors Garyk Brixi, Matthew G. Durrant, Jerome Ku, Mohsen Naghipourfar, Michael Poli et al., and lists `Supplementary Data 1: Human variant effect prediction results. Scores and metadata for human variant effect prediction analysis, related to Fig. 3`. The archived workbook `159f3217...` holds those ClinVar, SpliceVarDB, and BRCA1 variant effect columns (`Model`, `Data`, `Genomic_Feature`, `Variant_Type`, `N_variants_total`, `AUROC`, `AUPRC`).
- **Decision:** Same work. Filled `attributes.doi = "10.1038/s41586-026-10176-5"` on `evidence-official-8717ffb993cc8f7eddec`.
- **Opposite-hypothesis check:** The strongest reason they might differ is that the workbook's `limitations` note discrepancies between some Supplementary Data 1 counts and Fig. 3 legends. Those are internal consistency concerns within the published Evo 2 paper and its own Supplementary Data 1 file, not evidence of two separate studies; the Springer MediaObject URL and `PMC13128491` both name `10.1038/s41586-026-10176-5`.

### 5. `split-studies-890a724e2ab0e74a`: Evo 2 XML and Supplementary Information PDF

- **Records:**
  - `evidence-official-8717ffb993cc8f7eddec`: `PMC13128491` XML (above), no `doi`.
  - `gfm-guides-20261014-evo2-brixi2026-source-supplementary-information`: Publisher PDF `41586_2026_10176_MOESM1_ESM.pdf` (archived SHA-256 `fe2a99108a4ce5c0f4ef1595605eaec709fa86204410d5b66c1384327eb7b925`), `doi: "10.1038/s41586-026-10176-5"`.
- **Archived-text evidence:** Page 1 of `41586_2026_10176_MOESM1_ESM.pdf` prints `https://doi.org/10.1038/s41586-026-10176-5` and title "Genome modelling and design across all domains of life with Evo 2", and page 2 lists Garyk Brixi, Matthew G. Durrant, Jerome Ku, Mohsen Naghipourfar, Michael Poli et al., matching `PMC13128491`.
- **Decision:** Same work. Joined via `attributes.doi = "10.1038/s41586-026-10176-5"` on `evidence-official-8717ffb993cc8f7eddec`.
- **Opposite-hypothesis check:** The strongest reason they might differ is that the PDF uses US spelling ("Genome modeling") on page 2 whereas the Nature cover page and XML use UK spelling ("Genome modelling"). That is normal publisher copyediting between the unedited author supplement and the typeset Nature XML; both explicitly bear DOI `10.1038/s41586-026-10176-5` and identical author lists.

### 6. `split-studies-29ee8d080c71360c`: GlycanGT XML and Supplementary Archive (Table S4)

- **Records:**
  - `evidence-official-87c70bddba97a72a5e5d`: Europe PMC JATS XML for `PMC13105845` (archived SHA-256 `53e89a636c868c0329ee7eb6ae92f1028ec891940bc61730a148981b647fbbe5`), no `doi`.
  - `model-coverage-glycangt-table-s4-20260923-source`: Europe PMC supplementary archive `PMC13105845/supplementaryFiles` (archived zip SHA-256 `979fff9f504a22500254dc3ded061b843f171774b55d53a86992e2ee8fe14b53`; record records `Table_S4.xlsx` member hash in `version`), `doi: "10.1093/bioinformatics/btag147"`.
- **Archived-text evidence:** The archived XML `53e89a63...` prints `<article-id pub-id-type="doi">10.1093/bioinformatics/btag147</article-id>`, `<article-id pub-id-type="pmcid">PMC13105845</article-id>`, title "GlycanGT: a pretrained graph transformer framework for glycan graph representation and generative learning", journal *Bioinformatics*, and `<supplementary-material>` `btag147_Supplementary_Data`. Inside `979fff9f...`, `btag147_supplementary_data.zip` contains `Table_S1.xlsx` through `Table_S7.xlsx` and `GlycanGT_supplementary_revised_final_clean.docx`, whose title matches word for word (Akihiro Kitani, Zhang Bingyuan, Koichi Himori, Yusuke Matsui).
- **Decision:** Same work. Filled `attributes.doi = "10.1093/bioinformatics/btag147"` on `evidence-official-87c70bddba97a72a5e5d`.
- **Opposite-hypothesis check:** The strongest reason they might differ is that `model-coverage-glycangt-table-s4-20260923-source` holds `artifact_sha256` `27748c6c...` from a 2026-09-23 fetch of `PMC13105845/supplementaryFiles` whereas the archive object holds `979fff9f...` (because EPMC dynamically packages zip containers). Both come from `PMC13105845/supplementaryFiles` for `btag147`, and `PMC13105845` prints `10.1093/bioinformatics/btag147`.

### 7. `split-studies-0b8b643f7c0f137a`: FoldBench XML and Supplementary Information PDF

- **Records:**
  - `ucc-research-source-foldbench-paper`: Europe PMC JATS XML for `PMC12800276` (archived SHA-256 `3104bc7a0c5dd138421edfae72008fe1369b18192702fb7474a2517aece31928`), `version: "10.1038/s41467-025-67127-3"`, no `doi`.
  - `ucc-research-source-foldbench-supp`: Publisher PDF `41467_2025_67127_MOESM1_ESM.pdf` (fetched SHA-256 `c699bd6b7ef8277ce4f89d12ff2365cd7a199dbc7eb4b674aeba4e62da92d5bb`, exact match, 13,436,095 bytes), `doi: "10.1038/s41467-025-67127-3"`.
- **Archived-text evidence:** The archived XML `3104bc7a...` prints `<article-id pub-id-type="doi">10.1038/s41467-025-67127-3</article-id>`, title "Benchmarking all-atom biomolecular structure prediction with FoldBench", authors starting with Sheng Xu, and `<supplementary-material id="MOESM1">` literally names `xlink:href="41467_2025_67127_MOESM1_ESM.pdf"` with size `13436095`. Page 1 of the PDF prints "Supplementary Information For Benchmarking all-atom biomolecular structure prediction with FoldBench" and "Sheng Xu et al.".
- **Decision:** Same work. Filled `attributes.doi = "10.1038/s41467-025-67127-3"` on `ucc-research-source-foldbench-paper`.
- **Opposite-hypothesis check:** The strongest reason they might differ is that the PDF text also contains a cited reference DOI (`10.1038/s41467-025-59940-7`) rather than printing its own article DOI on page 1. That is a bibliographic citation inside the supplement's reference list; the supplement's exact filename and byte size (`41467_2025_67127_MOESM1_ESM.pdf`, `13436095` bytes) are declared inside `PMC12800276` XML (`10.1038/s41467-025-67127-3`).

### 8. `split-studies-de41c100ef7f4cef`: scTab XML and Supplementary Information PDF

- **Records:**
  - `ucc-research-source-sctab-paper`: Europe PMC JATS XML for `PMC11298532` (archived SHA-256 `e61b11cd873f3d13e891e9c33bac0847070826200f8fbe0b3969d994f1c52290`), no `doi`.
  - `ucc-research-source-sctab-supp`: Publisher PDF `41467_2024_51059_MOESM1_ESM.pdf` (fetched SHA-256 `392c5da175e1a225faee9c2e15eaf71f12e0e44762d39b0d694cd8a5255986ae`, exact match, 3,135,287 bytes), `doi: "10.1038/s41467-024-51059-5"`.
- **Archived-text evidence:** The archived XML `e61b11cd...` prints `<article-id pub-id-type="doi">10.1038/s41467-024-51059-5</article-id>`, title "scTab: Scaling cross-tissue single-cell annotation models", authors starting with Felix Fischer, and `<supplementary-material id="MOESM1">` names `xlink:href="41467_2024_51059_MOESM1_ESM.pdf"` with size `3135287`. The PDF text begins with "Supp. Figure 1: Comparison of scTab performance versus single-cell foundation models (scGPT and UCE)".
- **Decision:** Same work. Filled `attributes.doi = "10.1038/s41467-024-51059-5"` on `ucc-research-source-sctab-paper`.
- **Opposite-hypothesis check:** The strongest reason they might differ is that the PDF prints no DOI string anywhere in its extracted text layer. That does not hold because `PMC11298532` XML explicitly declares `41467_2024_51059_MOESM1_ESM.pdf` (`3135287` bytes) as `MOESM1` of `10.1038/s41467-024-51059-5`, matching the fetched bytes exactly.

### 9. `split-studies-e875857bde49c679`: PerturBench arXiv v1 and v4

- **Records:**
  - `evidence-expansion-perturbench-5c480456`: arXiv HTML `https://arxiv.org/html/2408.10609v1` (record SHA-256 `5c480456...`; archived and live HTML SHA-256 `b66b2fad680db99d3bcc0d949c942eefacfb436c87ec4416b07cbe7617a89195`), 76 results, no `doi`.
  - `lit-cells-networks-20261011-perturbench-v4-source-wu2025`: arXiv HTML `https://arxiv.org/html/2408.10609v4` (record SHA-256 `b73f2644...`; archived and live HTML SHA-256 `3ba87841ad89394d58238e13b77998cf08023f0bd3961c9c8990b1358dd11242`), 340 results, `doi: "10.48550/arXiv.2408.10609"`.
- **Archived-text evidence:** Both fetched HTML files carry identical title "PerturBench: Benchmarking Machine Learning Models for Cellular Perturbation Analysis", the same lead authors (Yan Wu, Esther Wershof, Sebastian M Schmon, Altos Labs), and arXiv ID `2408.10609` (abstract pages `2408.10609v1` and `2408.10609v4` both carry `10.48550/arXiv.2408.10609`, though the HTML body of v1 does not print the DOI string). The `version-cell-drift` audit reports 84 numerical differences between v1 and v4 (for example, SAMS-VAE* on `srivatsan20` cosine logFC shifts from `0.13` in v1 to `0.44` in v4).
- **Decision:** Same work (two versions of one arXiv preprint whose numbers differ). Added a `companion_of` link from `evidence-expansion-perturbench-5c480456` (v1, secondary) to `lit-cells-networks-20261011-perturbench-v4-source-wu2025` (v4, NeurIPS 2025 Datasets and Benchmarks Track version, primary). Both source records remain distinct and all results remain untouched.
- **Opposite-hypothesis check:** The strongest reason to keep them separate is that v1 and v4 report materially different numbers on the same tasks (84 `version-cell-drift` findings). However, a later revision of the same preprint by the same authors under the same arXiv ID is one study, not an independent second study; counting v1 and v4 as two studies would treat one team's preprint revision as independent replication. Keeping them as separate sources joined by `companion_of` preserves version provenance while counting them as one study.

### 10, 11, 12. `split-studies-eda4f0a9ea8acb30`, `split-studies-10bbd35666828d6a`, `split-studies-e14e0d56ecef7f0d`: CAFA3 Figshare 8135393 v3 CSV members

- **Records:**
  - `acquired-source-7470044466b466152cf1`: `supplementary_data/cafa3/sheets/mfo_all_type1_mode1_all_fmax_sheet.csv` (SHA-256 `a3de18ef5c0aafecc1a2ca27c7c1d8e82b7332bbb9594e389fbd972cc5100b68`).
  - `acquired-source-8594fdd08941d9338591`: `supplementary_data/cafa3/sheets/cco_all_type1_mode1_all_fmax_sheet.csv` (SHA-256 `8682458e98787f4bcd7c0f46d3bc3002a808d0f395ec1d50f15f06bb5f1a5243`).
  - `acquired-source-8729ad22565c7a738b41`: `supplementary_data/cafa3/sheets/bpo_all_type1_mode1_all_fmax_sheet.csv` (SHA-256 `8587fd5675e79b8450f0ab21f13a02459cdf5ff7d338a59a7be641d2ebfeb626`).
- **Archived-text evidence:** Fetching `https://ndownloader.figshare.com/files/17519846` returns `supplementary_data.tar.gz` (SHA-256 `2d10fa7cc7d0e3cc559406f5eb53b195d24c389fc52fc0db0403f33ba23ff108`, matching `archive_sha256` on all three records), and extracting the three named CSV paths matches all three member SHA-256 digests byte for byte. Inside the same tarball, `supplementary_data/00README.txt` states: `This supplementary data accompanies the results of the CAFA3 and CAFApi experiments as described in "The CAFA challenge reports improved protein function prediction and new functional annotations for hundreds of genes through experimental screens" (Submitted 2019)` and defines `MFO`, `BPO`, and `CCO`. The Figshare v2 API metadata for article `8135393` version `3` (`https://api.figshare.com/v2/articles/8135393/versions/3`) records `"doi": "10.6084/m9.figshare.8135393.v3"` for `supplementary_data.tar.gz` (file `17519846`), and the published CAFA3 paper (`PMC6864930`, DOI `10.1186/s13059-019-1835-8`) cites `10.6084/m9.figshare.8135393.v3` as reference 63.
- **Decision:** Same work (three ontology sheets inside one Figshare archive). Following the existing store practice for multi-file repository archives (matching trRosettaRNA's Zenodo version DOI on its three archive members), set `attributes.doi = "10.6084/m9.figshare.8135393.v3"` on all three `acquired-source-*` records.
- **Opposite-hypothesis check:** The strongest reason they might differ is that the three CSVs hold results for three different Gene Ontology aspects (Molecular Function, Cellular Component, Biological Process) with separate member hashes, and `00README.txt` inside the tarball does not print the Figshare DOI string. That does not hold because all three CSVs are extracted from the identical `supplementary_data.tar.gz` archive (`2d10fa7c...`) produced by one CAFA3 evaluation run in Zhou et al. 2019, and `10.6084/m9.figshare.8135393.v3` is the exact versioned DOI minted for Figshare `8135393 v3` (`file 17519846`).

### 13. `split-studies-889613e34a67ac3c`: DART-Eval NeurIPS 2024 PDF and arXiv v1 HTML

- **Records:**
  - `dart-eval-regulatory-2024`: NeurIPS 2024 Datasets and Benchmarks Track PDF (`https://proceedings.neurips.cc/paper_files/paper/2024/file/71998bfc3217ffe1cca1ee084dfadadd-Paper-Datasets_and_Benchmarks_Track.pdf`, SHA-256 `e5aee5b1f7cc6fd961b1d2a131d02cf243b79e091d5e418fbabee7fde9b39b22`), `doi: "10.52202/079017-1981"`, `publication_status: "peer_reviewed"`, 1 result (`b2-dart-eval-regulatory-2024`, DNABERT-2 zero-shot accuracy `0.876`).
  - `evidence-expansion-p2-evidence-discovery-final-dart-4194b137ba55`: arXiv HTML `https://arxiv.org/html/2412.05430v1` (record SHA-256 `4194b137ba55c9a2c269d119a9afec6ae1bb0feaf17d91433ae483c41221a56b`; fetched SHA-256 `9749e720a73540f1f69e7ae8096eecad771d38f621ff29a01e14f0caa890e9b9`), 316 results, no `doi`.
- **Archived-text evidence:** Both the NeurIPS PDF text layer and the arXiv HTML carry the identical title "DART-Eval: A Comprehensive DNA Language Model Evaluation Benchmark on Regulatory DNA", the identical 6 authors (Aman Patel, Arpita Singhal, Austin Wang, Anusri Pampari, Maya Kasowski, Anshul Kundaje, Stanford University), and the identical value `0.876` for DNABERT-2. The arXiv abstract page `https://arxiv.org/abs/2412.05430v1` explicitly states `Comments: NeurIPS Datasets and Benchmarks 2024`. Neither text prints a DOI inside its body.
- **Decision:** Same work (published NeurIPS 2024 paper and its arXiv v1 preprint). Added a `companion_of` link from `evidence-expansion-p2-evidence-discovery-final-dart-4194b137ba55` (preprint, secondary) to `dart-eval-regulatory-2024` (peer-reviewed NeurIPS proceedings paper, primary).
- **Opposite-hypothesis check:** The strongest reason they might differ is that the NeurIPS proceedings PDF has DOI `10.52202/079017-1981` while the arXiv preprint has arXiv ID `2412.05430v1` (`10.48550/arXiv.2412.05430`) and carries 316 extracted results compared to 1 on the NeurIPS record. That does not hold because arXiv `2412.05430v1` is explicitly the authors' preprint deposit of the NeurIPS 2024 paper with identical authors, text, and benchmark tables.

## Verification

### Audits (`kb/audit.py`)

- Before: `split-studies` reported 13 findings (2 inflated discrepancies, 15 inflated board rows).
- After: `split-studies` reports 0 findings (`fixed=13`). `kb/audits/baseline.json` was updated via `python3 kb/audit.py --write-baseline` to clear those 13 baseline entries. All other checked audits are unchanged (`new=0, fixed=0`).

### Discrepancies (`kb/discrepancies.py` and `kb/check_discrepancy_ids.py`)

Before and after counts: 163 discrepancies total (155 live, 8 resolved) before and after. Exactly four discrepancies changed:

1. **`discrepancy-d257a361d785af4c` (removed) and `discrepancy-42011857514a9733` (restored):**
   - *Before:* `evidence-expansion-dna-foundation-models-2025-5d8ca9bc` (7 Caduceus wins, 1 GROVER win, 1 tie; verdict Caduceus) and `doi:10.1038/s41467-025-65823-8` (15 Caduceus wins, 0 GROVER wins, 0 ties; verdict Caduceus) were counted as two separate consensus studies against `repository:https://github.com/darlednik/geneb` (39 GROVER wins, 1 Caduceus win), creating ordering reversal `discrepancy-d257a361d785af4c`.
   - *After:* Merging the two records into `doi:10.1038/s41467-025-65823-8` (22 Caduceus wins, 1 GROVER win, 1 tie; verdict Caduceus) leaves only two studies taking a side on GROVER and Caduceus (`doi:10.1038/s41467-025-65823-8` and `repository:https://github.com/darlednik/geneb`). The three-study ordering reversal `discrepancy-d257a361d785af4c` disappears and the pair becomes the two-study conflict `discrepancy-42011857514a9733`.
   - `kb/curation/discrepancy_ids_not_reported.jsonl` was updated to remove the stale `discrepancy-42011857514a9733` line and add `discrepancy-d257a361d785af4c` (`after: "2026-12-02-2fda23cae813"`). `python3 kb/check_discrepancy_ids.py --previous latest --current kb/build/discrepancies.json` passed with 0 unexplained disappearances.

2. **`discrepancy-a91a1f5428c97f66` (DNABERT-2 and Caduceus, changed):**
   - *Before:* `doi:10.1038/s41467-025-65823-8` (11 Caduceus wins, 3 DNABERT-2 wins, 1 tie; verdict Caduceus) and `source:evidence-expansion-dna-foundation-models-2025-5d8ca9bc` (3 Caduceus wins, 4 DNABERT-2 wins, 2 ties; verdict `split`) were counted separately, giving 3 of 3 consensus studies (20 of 24 comparisons) supporting Caduceus against GenBench.
   - *After:* Combined under `doi:10.1038/s41467-025-65823-8`, the study has 14 Caduceus wins, 7 DNABERT-2 wins, and 3 ties (14 of 21 untied = 66.7%, below the 75% threshold, so verdict is `split`). The consensus drops from 3 of 3 studies (20 of 24 comparisons) to 2 of 2 studies (`doi:10.1093/bioinformatics/btag427` and `doi:10.3390/genes16101223`; 9 of 10 comparisons). The finding keeps ID `discrepancy-a91a1f5428c97f66` (`ordering-reversal`, `severity: "low"`).

3. **`discrepancy-31564883eee95750` (DNABERT-2 and Nucleotide Transformer, study key updated):**
   - Linking `evidence-expansion-p2-evidence-discovery-final-dart-4194b137ba55` as `companion_of` `dart-eval-regulatory-2024` re-keys that consensus entry from `source:evidence-expansion-p2-evidence-discovery-final-dart-4194b137ba55` to `doi:10.52202/079017-1981`. Its counts (1 DNABERT-2 win, 0 NT wins, verdict `None`), the finding's numbers, and ID `discrepancy-31564883eee95750` are unchanged.

### Boards (`kb/board.py`) and summary claims

On unserved `kb/board.py` (without `--use-cases`, which includes unreviewed evaluations):

- **`rare-disease-candidate-ranking`:** Studies drop from 12 to 11; ranked models drop from 45 to 44 (`lit-genomics-20261011-geneb-model-grover` moves from ranked positions 35 to 44 to `not_ranked` because its only two studies were the split Feng et al. 2025 sources); `one_study` rises from 82 to 83; study entries merge under `doi:10.1038/s41467-025-65823-8` on 6 ranked models (`DNABERT-2`, `Nucleotide Transformer`, `Caduceus`, `Enformer`, `HyenaDNA`, `Sei`), shifting Bradley-Terry strengths/intervals slightly across the 44 ranked rows.
- **`regulatory-variant-gene-follow-up`:** Studies drop from 9 to 8; ranked models drop from 13 to 11 (`catalog-model-alphagenome` moves from ranked positions 1 to 2 to `not_ranked`, and `lit-genomics-20261011-geneb-model-grover` moves from ranked position 13 to `not_ranked`, because both only had comparisons in the split Feng et al. 2025 sources); `one_study` rises from 29 to 31; study entries merge under `doi:10.1038/s41467-025-65823-8` on 6 ranked models (`DNABERT-2`, `Nucleotide Transformer`, `Caduceus`, `Enformer`, `HyenaDNA`, `Sei`).
- **`splicing-follow-up`:** Study key label updates from `evidence-expansion-dna-foundation-models-2025-5d8ca9bc` to `doi:10.1038/s41467-025-65823-8` on 3 ranked rows (`DNABERT-2`, `Nucleotide Transformer`, `HyenaDNA`) and 2 `not_ranked` rows (`GROVER`, `Caduceus`); counts and positions are unchanged.
- **`plant-promoter-reporters`:** Study key label updates from `evidence-expansion-dna-foundation-models-2025-5d8ca9bc` to `doi:10.1038/s41467-025-65823-8` on 5 `not_ranked` rows.
- **`glycan-property-prediction`:** Study key label updates from `doi:10.1093/bioinformatics/btag147 + evidence-official-87c70bddba97a72a5e5d` to `doi:10.1093/bioinformatics/btag147` on 5 `not_ranked` rows.

On served boards (`kb/board.py --use-cases` against `serving/2026-12-02-2fda23cae813`'s `use-cases.json`): no board counts (`studies`, `groups`, `models`, `ranked`, `one_study`, `not_a_model`, `not_connected`), positions, strengths, or intervals change. Only the study key label changes from `evidence-expansion-dna-foundation-models-2025-5d8ca9bc` to `doi:10.1038/s41467-025-65823-8` on 15 rows (`rare-disease-candidate-ranking` 6 rows, `regulatory-variant-gene-follow-up` 6 rows, `splicing-follow-up` 3 rows). The published written summary claims (`use-case-summary-rare-disease-candidate-ranking` quoting 11 studies, 120 comparisons, 44 ordered models, 83 single-study methods; `use-case-summary-regulatory-variant-gene-follow-up` quoting 8 studies, 47 comparisons, 10 ordered models, AlphaGenome unranked in one study; `use-case-summary-splicing-follow-up` quoting 10 studies, 74 comparisons, 10 ordered models, 30 single-study methods; and `use-case-summary-plant-promoter-reporters` quoting no board counts) already match the served boards and require no rewrite.

### Record and provenance updates

Because `node_modules` is absent on this machine and `npm ci` was not run, `data/entities/sources.jsonl` and the 7 affected shards in `data/provenance/records/` were updated with Node's built-in `JSON.stringify` and `node:crypto` SHA-256 matching `scripts/omics/records.ts` (`recordChanges`), and validated via `python3 kb/migrate.py --check`, `python3 -m unittest discover -s kb/tests`, and CI's `npm run records -- check` and SHACL shape validation.

## Second pass and corrections, 2026-12-03

An independent post-merge review of pull request 535 confirmed the PMC DOI fills, the PerturBench and DART-Eval `companion_of` links, and the removal of the stale `discrepancy-42011857514a9733` ledger line, and identified the follow-up items resolved here:

1. **CAFA3 supplementary sheets joined to the CAFA3 paper (`data/entities/sources.jsonl`).**
   - *Change:* On `acquired-source-7470044466b466152cf1` (MFO), `acquired-source-8594fdd08941d9338591` (CCO), and `acquired-source-8729ad22565c7a738b41` (BPO), moved the Figshare deposit DOI `10.6084/m9.figshare.8135393.v3` to `attributes.archive_doi` and set `attributes.doi` to the CAFA3 article DOI `10.1186/s13059-019-1835-8` (`evidence-expansion-p2-evidence-discovery-final-cafa3-3802f37548d7`) via `npm run records -- change` in CI.
   - *Reason:* Store practice (`docs/reviews/2026-11-27-source-dois.md`, FramePool, and `uc-clinical-20260930-source-civic-supp`) is that supplementary files carry their article's DOI while any deposit DOI stays in `archive_doi`. Unlike `companion_of` on a deposit DOI, this also keeps `study_key` in `kb/identity.py` identical across the sheets and the paper (`doi:10.1186/s13059-019-1835-8`) and keeps the Figshare deposit DOI recoverable in a typed DOI attribute.
   - *Impact:* Because `evidence-expansion-p2-evidence-discovery-final-cafa3-3802f37548d7` has no results, no board rows (`kb/board.py`) or discrepancy findings (`kb/discrepancies.py`) change.

2. **`discrepancy-d257a361d785af4c` settled as a `false-positive` review claim (`data/omics/discrepancy-review-20261203-feng/`).**
   - *Change:* Added `discrepancy-review-20261203-feng-grover-caduceus` (`field: "discrepancy_review"`, `value: "false-positive"`, `action: "investigated"`, linked to the 166 findings' results) via `npm run records -- add` in CI, matching the BEELINE precedent (`data/omics/discrepancy-review-20261127-beeline/`), and deleted the `discrepancy-d257a361d785af4c` line (which had cited the wrong tracking issue) from `kb/curation/discrepancy_ids_not_reported.jsonl`.
   - *Reason:* `discrepancy-d257a361d785af4c` was a false positive caused by counting Feng et al. 2025 as two consensus studies, not a real disagreement dropped by a finder rule change. Settling it as `false-positive` keeps `discrepancy-d257a361d785af4c` in `discrepancies.json` as a resolved finding (`resolved: true`) with its explanation, and `python3 kb/check_discrepancy_ids.py` passes with 0 unexplained disappearances.

3. **Study grouping tests strengthened (`kb/tests/test_studies.py`).**
   - *Change:* Updated `kb/tests/test_studies.py` to check expected study IDs, full expected membership (including paper records such as `evidence-expansion-p2-evidence-discovery-final-cafa3-3802f37548d7`), and that no source outside each group shares the study, across both `kb/migrate.py` (`source_study`) and `kb/discrepancies.py` (`Index.study` and `Index.study_keys`).

4. **PerturBench `version-cell-drift` count clarification.**
   - In section 9 above, the 84 accepted findings in `kb/audits/baseline.json` are the entire `version-cell-drift` baseline (54 MSAlign findings and 30 PerturBench findings). All 76 active PerturBench v1 results match a v4 cell: 30 differ in value and 46 match within tolerance. Neither `kb/board.py` nor `kb/discrepancies.py` suppresses an earlier version's results yet; v1 currently adds 0 board comparisons only because its `task` assessments lack use-case mappings, and 0 finder comparisons because its configurations lack `configuration_of` links.
