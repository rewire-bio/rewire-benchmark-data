Prepared by Claude agents. No human review is claimed.

# Intake hygiene, provenance, canonical linking, split-isolation tiers, and deterministic checks (2026-12-03)

This change remediates four intake and graph-hygiene gaps identified in cross-study discrepancy analysis and extends the deterministic check pack with three new checks (`C14`, `C15`, `C16`).

## Scope of changes

1. **Vocabulary and schema (`data/vocab/split-isolation.ttl`, `shared/omics/attribute-registry.ts`)**
   - Added the `split-isolation` SKOS scheme (`unfiltered`, `random_split`, `exact_deduplicated`, `analog_or_homology_disjoint`, `scaffold_or_family_holdout`, `donor_or_cohort_holdout`).
   - Registered `split_isolation` (`concept:split-isolation`) on `dataset`, `dataset_subset`, `evaluation`, and `protocol`, and `audit_checklist` (`json`) on `benchmark` and `use_case`, regenerating `data/ontology/rb-attributes.ttl`, `data/ontology/attribute-shapes.ttl`, and `data/ontology/context.jsonld`.

2. **Provenance and control markings**
   - Reclassified verbatim copied evaluations wrongly labelled `author_reported` in Bergquist et al. 2025 (`MutPred2`, `REVEL`, `VEST4` SVI intervals copied from Pejaver et al. 2022) and MassSpecGym in the Wild v2 (`FRIGID` Table 1 rows copied from FRIGID v3) as `origin = "paper_compilation"` with `original_evaluation` links.
   - Marked 19 active oracle upper-bound, null, and leaked/buggy ablation configurations with `attributes.method_role` so control baselines are separated cleanly from genuine model comparisons.

3. **Canonical dataset, task, and configuration linking**
   - Added 15 canonical task records in `data/omics/intake-hygiene-linking-20261203/batch.jsonl` (including MassSpecGym sub-tasks `discovery-benchmark-massspecgym-formula-retrieval` and `discovery-benchmark-massspecgym-mass-retrieval`).
   - Linked duplicate paper-scoped datasets via `same_data_as` within exact split/candidate-pool equivalence classes (MassSpecGym MCES formula-retrieval, mass-retrieval, and de-novo bonus; MSAlign formula-split & Spectraverse; TraitGym; PerturBench; ProteinGym DMS substitutions; BRCA1 Findlay SGE; RNAGym ncRNA).
   - Linked unlinked protocols via `evaluates_task` / `part_of` (ratcheting down `data/ontology/task-link-baseline.json`) and linked unambiguous orphan configurations via `configuration_of`.

4. **`split_isolation` backfill & `use_case.audit_checklist`**
   - Backfilled `split_isolation` across MassSpecGym/MS-MS and documented Tier 1 benchmark datasets/protocols/evaluations.
   - Populated structured domain-specific `audit_checklist` JSON on all 39 `use_case` records and added `C14` (`ci_and_topk_sanity`), `C15` (`undeclared_compilation`), and `C16` (`unmarked_control_winner`) to `scripts/omics/checks/`.

## Independent second-agent verification

An independent `research` verifier agent (`df5c2382-1682-4d91-869b-68c9011867f8`, separate from extraction and remediation generation) audited the changes across three passes:

1. **Pass 1 (`n = 30` stratified remediation edits + `n = 20` sampled check findings):**
   - Remediation sample: `18` accurate, `7` minor caveats, `5` erroneous assignments (all traced to two systematic rules: `feng-dna-fm-*-nt-v2` configs linking to the mRNABench `nt-v2` pipeline rather than `catalog-model-nt-v2`, and `ag-atlas-20261019-*traitgym*` positional deduplication tagged `analog_or_homology_disjoint` instead of `exact_deduplicated`, plus `Srivatsan20` covariate transfer tagged `scaffold_or_family_holdout` instead of `donor_or_cohort_holdout`).
   - Check sample: `10` true positives, `2` benign variation, `8` false positives (exposing a union-find reset bug in `C15`, missing `metric_qualifier`/`scoring_conditions` stratification in `C14` top-k grouping, missing subgroup/adaptation separation in cross-study drift, and 6 misattributed `FRIGID v3` `MIST+MolForge` rows copied by Wild v2 Table 5).
2. **Pass 2 (post-fix verification):**
   - Verified `nt_v2`, `split_isolation`, `C14` (`topk-monotonicity: 0`), `C15` (`0`), and `C16` (`0`), while catching the reversed `FRIGID v3` vs Wild v2 Table 5 compilation direction (`MIST + MolForge` `3.29%` originating in `FRIGID v3` and compiled in Wild v2) and excluding `method_role`-tagged controls from cross-study drift comparisons.
3. **Pass 3 (final verdict: `pass`):**
   - Verified the corrected `Wild v2` -> `FRIGID v3` compilation links and audited `n = 10` newly unlocked cross-study drifts with `0 / 10` false positives (`3` direct cross-study drifts on `FLARE` and `JESTR`, `7` benign upstream checkpoint/encoder variations).

### Store metrics before vs. after

- Total records: `97,600` -> `97,615` (`+15` canonical `task` records in `data/omics/intake-hygiene-linking-20261203/batch.jsonl`)
- Unlinked protocols (`task-link-baseline.json`): `425` -> `71` (`437` -> `72` without task/benchmark closure in SQLite)
- Protocols with `evaluates_task`: `283` -> `663`
- Linked configurations: `3,073` (`54.05%`) -> `3,261` (`57.35%`)
- `paper_compilation` evaluations: `507` -> `528` (`+21`)
- `split_isolation` coverage: `0` -> `3,177` evaluations (`101` datasets/subsets)
- `use_case.audit_checklist` coverage: `0 / 39` -> `39 / 39`
- Multi-study canonical dataset-metric-system cells: `52` -> `120` (`+130.8%`)
- Multi-study canonical task/benchmark-metric-system cells: `109` -> `258` (`+136.7%`)
- `kb/discrepancies.py` (`test:kg`, 126 tests): `163` live ordering reversals, `1` gap outlier (`154` before -> `162` after), all `labelled-findings.json` assertions passing
- Deterministic checks baseline (`checks-baseline.json`, `total = 1245`): `C14: 200` (`point-outside-ci: 7`, `topk-monotonicity: 0`, `domain-bounds: 193`), `C15: 0`, `C16: 0` (blocking in `selective` mode).

