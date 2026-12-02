# Two disagreements no longer reported, 2026-12-02

Prepared by agents. No human review is claimed.

## Correction, 2026-12-02

The original account below was wrong on two points: neither finding represents an active inter-study disagreement under per-test configuration selection, and fixing the finder does not restore either ID.

In `doi:10.1038/s41467-025-65823-8`, each model was tested across five short-sequence tasks (three cell types or strata each, 15 comparisons in all). Under the old whole-study selection rule, only the three eQTL comparisons were kept before commit `8e69bc8`, giving HyenaDNA a 3-of-3 (for DNABERT-2) or 2-of-2 (for GROVER) verdict on that one task. Once per-test selection compares all five short-sequence tasks of that study, `doi:10.1038/s41467-025-65823-8` is split on both pairs:

- `discrepancy-525701324fd7ce39` (DNABERT-2 and HyenaDNA): HyenaDNA wins 10, DNABERT-2 wins 4, and 1 is a tie across the 15 comparisons (10 of 14 untied = 71.4%, below the 75% verdict threshold). Because `doi:10.1038/s41467-025-65823-8` is split, it is no longer an ordering-reversal outlier.
- `discrepancy-25ab02fe01e2a455` (GROVER and HyenaDNA): HyenaDNA wins 8, GROVER wins 6, and 1 is a tie across the 15 comparisons (8 of 14 untied = 57.1%, below the 75% verdict threshold). Only `repository:https://github.com/darlednik/geneb` (36 GROVER wins, 5 HyenaDNA wins, 1 tie, and 3 comparisons that depend on which HyenaDNA variant is picked) still gives a verdict on the pair, so there is no two-study conflict.

Both IDs therefore remain absent and stay in `kb/curation/discrepancy_ids_not_reported.jsonl` with updated reasons describing this split across the five tasks.

---

Two real disagreements between studies stopped being reported after release `2026-11-27-3799097db830` without a `discrepancy_review` claim or `previous_ids` alias. Both remain unresolved leads and are recorded in `kb/curation/discrepancy_ids_not_reported.jsonl` until the disagreement finder defect that dropped them is fixed. **(Wrong as explained in the 2026-12-02 correction above: both findings rested on one task of five in `doi:10.1038/s41467-025-65823-8`, and under per-test selection the study is split on both pairs.)**

## What was reported

Through `2026-11-27-3799097db830`, the finder reported:

- `discrepancy-525701324fd7ce39`: an ordering reversal between `discovery-model-dnabert-2` and `regulatory-variant-20261009-model-hyenadna`, with `doi:10.1038/s41467-025-65823-8` as the outlier study.
- `discrepancy-25ab02fe01e2a455`: a two-study conflict between `lit-genomics-20261011-geneb-model-grover` and `regulatory-variant-20261009-model-hyenadna`, comparing `doi:10.1038/s41467-025-65823-8` with `repository:https://github.com/darlednik/geneb`.

In `doi:10.1038/s41467-025-65823-8`, both findings rested on the three short-sequence eQTL discrimination AUC results for `amp-feng-20261007-config-qtl-eqtl-hyenadna` (`feng-dna-fm-20261014-result-sd4-qtl-eqtl-hyenadna-group-1-auc`, `group-2-auc` and `group-3-auc`) on `amp-feng-20261007-dataset-qtl-eqtl-short`, compared against `amp-feng-20261007-config-qtl-eqtl-dnabert-2` (3 untied comparisons) and `amp-feng-20261007-config-qtl-eqtl-grover` (2 untied comparisons and 1 tie).

## What changed

Commit `8e69bc8` (first served in `2026-11-29-5266022de366`, and first absent from a published knowledge-graph bundle in `2026-11-29-6b6ce29c073f`) added `configuration_of` links to 43 previously unlinked `amp-feng-20261007-config-*` records in `data/entities/configurations.jsonl`. Five of those were long-sequence HyenaDNA configurations in `doi:10.1038/s41467-025-65823-8` (`amp-feng-20261007-config-qtl-eqtl-hyenadna-450k-long-sequence` and four QTL and variant siblings) linked to `regulatory-variant-20261009-model-hyenadna`.

The two findings that appeared in `2026-11-29-5266022de366` (`discrepancy-42011857514a9733` on GROVER and Caduceus, and `discrepancy-e8f77dd036355fd3` on NT-v2 and Caduceus) are separate disagreements rather than re-keyed versions of the two HyenaDNA findings: they came from linking 12 previously unlinked Caduceus-Ph configurations (`amp-feng-20261007-config-qtl-eqtl-caduceus-ph` and siblings) to `regulatory-variant-20261009-model-caduceus`.

## Why the finder dropped them

`kb/discrepancies.py` and `scripts/kg/contradictions.py` select a single configuration per study and model across the entire study, ordered by result count, then parsed model size, then IRI.

Before commit `8e69bc8`, only the short-sequence HyenaDNA configurations in `doi:10.1038/s41467-025-65823-8` were linked to `regulatory-variant-20261009-model-hyenadna`, so `amp-feng-20261007-config-qtl-eqtl-hyenadna` (3 results on `amp-feng-20261007-dataset-qtl-eqtl-short`) was chosen. Once the long-sequence configurations were linked, `amp-feng-20261007-config-qtl-eqtl-hyenadna-450k-long-sequence` also had 3 results and won the tie-break because the size parser matched `450K` in `HyenaDNA-450K, long sequence` (a context length, not a parameter count) as `450000.0`, while `HyenaDNA (eQTL discrimination)` has no size token. That moved the study's chosen HyenaDNA configuration onto `amp-feng-20261007-dataset-qtl-eqtl-long`, where neither `discovery-model-dnabert-2` nor `lit-genomics-20261011-geneb-model-grover` has results, dropping the study's comparison count for both pairs to zero.

## What would bring them back (corrected 2026-12-02)

**(Original claim, wrong):** Comparing results per test rather than through a single configuration chosen for the whole study, and not reading context or sequence lengths as model sizes, restores the short-sequence comparisons in `doi:10.1038/s41467-025-65823-8`. Because a finding's key names the compared models (`systems`) rather than their configurations, fixing the finder will report both disagreements again under the same IDs (`discrepancy-525701324fd7ce39` and `discrepancy-25ab02fe01e2a455`), and the two lines in `kb/curation/discrepancy_ids_not_reported.jsonl` should then be deleted.

**(Correction):** Comparing results per test and fixing the size parser does restore all 15 short-sequence comparisons across the five tasks of `doi:10.1038/s41467-025-65823-8`, rather than dropping them onto the long-sequence eQTL task. However, restoring all five tasks makes the study split on both pairs (HyenaDNA 10, DNABERT-2 4, ties 1; HyenaDNA 8, GROVER 6, ties 1), so neither discrepancy fires. For either ID to be reported again, new evidence in `doi:10.1038/s41467-025-65823-8` (or another study on the pair) would have to move a decided study past the 75% verdict threshold; until then, both entries stay in `kb/curation/discrepancy_ids_not_reported.jsonl`.
