# Two disagreements no longer reported, 2026-12-02

Prepared by agents. No human review is claimed.

Two real disagreements between studies stopped being reported after release `2026-11-27-3799097db830` without a `discrepancy_review` claim or `previous_ids` alias. Both remain unresolved leads and are recorded in `kb/curation/discrepancy_ids_not_reported.jsonl` until the disagreement finder defect that dropped them is fixed.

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

## What would bring them back

Comparing results per test rather than through a single configuration chosen for the whole study, and not reading context or sequence lengths as model sizes, restores the short-sequence comparisons in `doi:10.1038/s41467-025-65823-8`. Because a finding's key names the compared models (`systems`) rather than their configurations, fixing the finder will report both disagreements again under the same IDs (`discrepancy-525701324fd7ce39` and `discrepancy-25ab02fe01e2a455`), and the two lines in `kb/curation/discrepancy_ids_not_reported.jsonl` should then be deleted.
