import fs from "node:fs";
import path from "node:path";
import { loadRecords, readProvenance, recordSha256 } from "../../../../scripts/omics/records";
import { recordSchema, type RecordEntry } from "../../../../scripts/omics/schema";

const ROOT = ".";
const BATCH_DIR = "data/omics/intake-hygiene-linking-20261203";
const REVIEW_PATH = "docs/reviews/2026-12-03-intake-provenance-linking-and-checks.md";

function normSys(name: string): string {
  return name
    .replace(/\s*\([^)]*\)\s*/g, " ")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9+]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

const GENERIC_ARCH = new Set([
  "transformer",
  "resnet",
  "lstm",
  "ridge",
  "gat",
  "mpnn",
  "mlp",
  "gcn",
  "xgboost",
  "cnn",
  "gnn",
  "rnn",
]);

function areaCompatible(a?: string[], b?: string[]): boolean {
  if (!a?.length || !b?.length) return true;
  const setA = new Set(a);
  if (b.some((x) => setA.has(x))) return true;
  const protein = new Set(["proteins-complexes", "protein-structure"]);
  if (a.some((x) => protein.has(x)) && b.some((x) => protein.has(x))) return true;
  const rna = new Set(["rna-transcriptomes", "dna-genomes"]);
  if (a.some((x) => rna.has(x)) && b.some((x) => rna.has(x))) return true;
  return false;
}

function addLinkIfMissing(rec: RecordEntry, relation: string, targetId: string): boolean {
  if (rec.links.some((l) => l.relation === relation && l.target_id === targetId)) return false;
  rec.links.push({ relation, target_id: targetId });
  return true;
}

function buildAuditChecklist(uc: RecordEntry): Record<string, unknown> {
  const id = uc.id;
  const areas = uc.facets.areas ?? [];
  const cp = (uc.attributes.collection_plan ?? {}) as Record<string, unknown>;
  const reqs = Array.isArray(cp.validation_requirements) ? cp.validation_requirements.map(String) : [];
  const excls = Array.isArray(uc.attributes.exclusions) ? uc.attributes.exclusions.map(String) : [];

  const splitRisks: string[] = [];
  const controlChecks: string[] = [
    "Keep null baselines (random, frequency-prior, or modality-blind) and oracle upper bounds tagged via configuration attributes.method_role rather than mixed into method leaderboards.",
  ];
  const metricTraps: string[] = [
    "Verify reported numeric values against table units (percent vs fraction), metric direction, CI bounds, and top-k monotonicity.",
  ];
  const provenanceChecks: string[] = [
    "Classify verbatim reprinted competitor/prior-paper tables as origin=paper_compilation with original_evaluation links; link companion code/repo/supplement sources via companion_of.",
  ];

  if (areas.includes("metabolomics") || id.includes("mass-spectrum")) {
    splitRisks.push(
      "Require MCES structural disjointness (analog_or_homology_disjoint, MCES > 2 or >= 10); reject NIST20 or random splits as leakage-free benchmarks.",
      "Never pool formula-supplied (candidate pool <= 256) with mass-only retrieval or formula-free de novo evaluations.",
    );
    controlChecks.push(
      "Verify spectrum-blind molecular-formula/PubChem controls, batch_size=1 vs batched inference invariance, and absence of reference-spectrum leakage.",
    );
    metricTraps.push(
      "Do not treat MCES edit distance (lower is better) as higher-is-better; verify candidate-list ordering and exact InChIKey-14 vs full-InChIKey denominators.",
    );
  } else if (areas.includes("proteins-complexes") || areas.includes("protein-structure")) {
    splitRisks.push(
      "Separate zero-shot family/assay holdouts from supervised random, modulo, and contiguous mutational splits; check homology/structural template overlap.",
    );
    controlChecks.push(
      "Separate MSA/structure-conditioned configurations from sequence-only models and flag oracle selection (e.g. DockQ/aeTM best-of-N) as oracle upper-bound controls.",
    );
    metricTraps.push(
      "Separate signed Spearman/Pearson correlations from unsigned |rho| summaries and per-assay macro-averages from pooled micro-averages.",
    );
  } else if (areas.includes("cells-tissues") || areas.includes("single-cell") || id.includes("perturbation") || id.includes("cell")) {
    splitRisks.push(
      "Enforce donor, study, unseen-perturbation, or unseen-cell-type holdouts (donor_or_cohort_holdout / scaffold_or_family_holdout); avoid cell-level random splits.",
    );
    controlChecks.push(
      "Include unperturbed mean/median shift, linear/additive, and PCA/scVI simple baselines alongside foundation models.",
    );
    metricTraps.push(
      "Do not allow batch-mixing metrics to substitute for biological signal retention, or DE-gene subset Pearson/RMSE to proxy proteome-wide perturbation fidelity.",
    );
  } else if (areas.includes("rna-transcriptomes")) {
    splitRisks.push(
      "Keep homology/RFAM/wildtype length holdouts separate from random splits; separate ncRNA DMS assays by RNA family.",
    );
    controlChecks.push(
      "Compare sequence-only RNA language models separately from MSA/thermodynamic-folding baselines and length/GC baselines.",
    );
    metricTraps.push(
      "Check signed vs absolute correlation and distinguish paired-base F1 from minimum free energy or structural distance.",
    );
  } else {
    // dna-genomes, microbes-communities, glycans, molecular-interactions, clinical workflows
    splitRisks.push(
      "Enforce gene, chromosome, locus, cohort, temporal, or taxonomic clade holdouts (scaffold_or_family_holdout / donor_or_cohort_holdout); avoid sibling/donor/epoch leakage.",
    );
    controlChecks.push(
      "Compare foundation models against domain-standard statistical, evolutionary-conservation, k-mer, or rule-based clinical comparators on identical matched variant/sample denominators.",
    );
    metricTraps.push(
      "Verify positive class prevalence, calibration prior assumptions, and subgroup stratification before comparing AUROC, AUPRC, likelihood ratios, or top-k recall.",
    );
  }

  for (const r of reqs.slice(0, 2)) splitRisks.push(r);
  for (const e of excls.slice(0, 2)) metricTraps.push(e);

  return {
    schema_version: "1.0",
    use_case_id: id,
    areas,
    split_and_leakage_risks: [...new Set(splitRisks)],
    comparator_and_shortcut_controls: [...new Set(controlChecks)],
    metric_and_aggregation_traps: [...new Set(metricTraps)],
    provenance_and_compilation_checks: provenanceChecks,
  };
}

function buildCanonicalTasks(recordsById: Map<string, RecordEntry>): RecordEntry[] {
  const firstSourceOfPrefix = (pfx: string, fallback: string): string[] => {
    for (const r of recordsById.values()) {
      if (r.kind === "protocol" && r.id.startsWith(pfx) && r.source_ids.length) {
        return r.source_ids.slice(0, 2);
      }
    }
    return [fallback];
  };

  const rawTasks: Array<{
    id: string;
    name: string;
    description: string;
    areas: string[];
    contexts: string[];
    source_ids: string[];
    links?: { relation: string; target_id: string }[];
    taskAttr: string;
    scope_note: string;
  }> = [
    {
      id: "discovery-benchmark-massspecgym-formula-retrieval",
      name: "MassSpecGym Formula-known molecule retrieval",
      description: "Rank candidate molecular structures matching an exact known chemical formula (up to 256 isomers per query) from tandem mass spectra on MassSpecGym.",
      areas: ["metabolomics"],
      contexts: ["research"],
      source_ids: ["src-discovery-pluskal-lab-massspecgym", "part2-massspecgym-arxiv-v1"],
      links: [
        { relation: "part_of", target_id: "discovery-benchmark-massspecgym" },
        { relation: "parent", target_id: "discovery-benchmark-massspecgym-molecule-retrieval" },
      ],
      taskAttr: "Formula-known molecular structure retrieval from MS/MS",
      scope_note: "Sub-task of MassSpecGym molecule retrieval using formula-filtered candidates; must never be pooled with mass-only candidate retrieval.",
    },
    {
      id: "discovery-benchmark-massspecgym-mass-retrieval",
      name: "MassSpecGym Mass-based molecule retrieval",
      description: "Rank candidate molecular structures within a precursor-mass window (without ground-truth molecular formula filtering) from tandem mass spectra on MassSpecGym.",
      areas: ["metabolomics"],
      contexts: ["research"],
      source_ids: ["src-discovery-pluskal-lab-massspecgym", "part2-massspecgym-arxiv-v1"],
      links: [
        { relation: "part_of", target_id: "discovery-benchmark-massspecgym" },
        { relation: "parent", target_id: "discovery-benchmark-massspecgym-molecule-retrieval" },
      ],
      taskAttr: "Precursor-mass-based molecular structure retrieval from MS/MS",
      scope_note: "Sub-task of MassSpecGym molecule retrieval using precursor-mass candidate pools; must never be pooled with formula-known retrieval.",
    },
    {
      id: "intake-task-msms-fingerprint-prediction",
      name: "Molecular fingerprint prediction from tandem mass spectra",
      description: "Predict binary Morgan or structural fingerprints from MS/MS spectra, either standalone or as an intermediate retrieval/generation representation.",
      areas: ["metabolomics"],
      contexts: ["research"],
      source_ids: firstSourceOfPrefix("lit20261011-khoo2026-protocol", "part2-massspecgym-arxiv-v1"),
      links: [{ relation: "part_of", target_id: "discovery-benchmark-massspecgym" }],
      taskAttr: "MS/MS molecular fingerprint prediction",
      scope_note: "Keep random, scaffold, MCES, and reference-overlap controls separated.",
    },
    {
      id: "intake-task-somatic-small-variant-calling",
      name: "Somatic SNV and indel variant calling",
      description: "Detect somatic single-nucleotide variants and small insertions/deletions in matched or tumour-only DNA sequencing.",
      areas: ["dna-genomes"],
      contexts: ["clinical_research"],
      source_ids: firstSourceOfPrefix("somatic-20261009-protocol", "evidence-official-56e5abfb5f12f1cd3b20"),
      taskAttr: "Somatic small variant calling",
      scope_note: "Compare SNVs and indels, coverage depths, and WGS vs WES protocols separately.",
    },
    {
      id: "intake-task-somatic-cnv-calling",
      name: "Copy-number variant detection and breakpoint characterisation",
      description: "Call somatic or germline copy-number deletions and duplications across defined length strata.",
      areas: ["dna-genomes"],
      contexts: ["clinical_research"],
      source_ids: firstSourceOfPrefix("cnv-20261009-protocol", "evidence-official-56e5abfb5f12f1cd3b20"),
      taskAttr: "Copy-number variant calling",
      scope_note: "Length bins, WES/WGS modality, and tumour purity differ across protocols.",
    },
    {
      id: "intake-task-rna-fusion-detection",
      name: "RNA gene fusion detection and driver calling",
      description: "Identify gene fusion transcripts from short-read or long-read tumour RNA sequencing.",
      areas: ["rna-transcriptomes"],
      contexts: ["clinical_research"],
      source_ids: firstSourceOfPrefix("rna-fusion-20261009-protocol", "evidence-official-56e5abfb5f12f1cd3b20"),
      taskAttr: "RNA fusion detection",
      scope_note: "Separate total fusion recall/precision from driver-fusion recall and library protocols.",
    },
    {
      id: "intake-task-clinical-splicing-validation",
      name: "Clinical and experimental RNA splicing disruption detection",
      description: "Detect or prioritise aberrant splicing events and splice-altering variants against patient RNA-seq or minigene assays.",
      areas: ["dna-genomes"],
      contexts: ["clinical_research"],
      source_ids: firstSourceOfPrefix("splicing-follow-up-20261009-protocol", "evidence-official-56e5abfb5f12f1cd3b20"),
      taskAttr: "Splicing variant validation and detection",
      scope_note: "Separate computational splicing predictors from transcriptome-based outlier detectors.",
    },
    {
      id: "intake-task-regulatory-track-prediction",
      name: "Genomic regulatory track and contact-map prediction",
      description: "Predict genome-wide functional genomics tracks (CAGE, DNase, ATAC, ChIP-seq, RNA-seq, polyA, or chromatin contact maps) across held-out sequences.",
      areas: ["dna-genomes"],
      contexts: ["research"],
      source_ids: firstSourceOfPrefix("alphagenome-2026-t3-protocol", "evidence-official-56e5abfb5f12f1cd3b20"),
      taskAttr: "Regulatory track prediction",
      scope_note: "Bin resolution (32 bp vs 128 bp vs base) and held-out chromosome/peak definitions differ across protocols.",
    },
    {
      id: "intake-task-dna-sequence-classification",
      name: "Genomic sequence element classification",
      description: "Classify functional genomic sequence elements (coding regions, promoters, enhancers, TFBS, DNase sites, and 5mC methylation).",
      areas: ["dna-genomes"],
      contexts: ["research"],
      source_ids: firstSourceOfPrefix("feng-dna-fm-20261013-protocol", "evidence-expansion-dna-foundation-models-2025-5d8ca9bc"),
      taskAttr: "DNA sequence element classification",
      scope_note: "Context window lengths and chromosome/sequence splits vary by evaluation track.",
    },
    {
      id: "intake-task-ctdna-cancer-detection",
      name: "Plasma cell-free DNA cancer detection and tissue-of-origin",
      description: "Detect cancer signal and classify tumour tissue of origin from plasma cfDNA fragmentomics or methylation.",
      areas: ["dna-genomes"],
      contexts: ["clinical_research"],
      source_ids: firstSourceOfPrefix("ctdnalit-20261011-", "evidence-official-56e5abfb5f12f1cd3b20"),
      taskAttr: "cfDNA cancer detection",
      scope_note: "Keep internal cross-validation separate from external cohort validation and LoD dilution curves.",
    },
    {
      id: "intake-task-rare-disease-gene-ranking",
      name: "Rare-disease causal gene and case prioritisation",
      description: "Prioritise causal genes or causative variants across rare-disease clinical exomes and genomes.",
      areas: ["dna-genomes"],
      contexts: ["clinical_research"],
      source_ids: firstSourceOfPrefix("rare-ranking-20261009-protocol", "evidence-official-56e5abfb5f12f1cd3b20"),
      taskAttr: "Rare-disease causal gene ranking",
      scope_note: "Candidate set construction, trio vs singleton mode, and HPO availability vary by cohort.",
    },
    {
      id: "intake-task-de-novo-binder-design",
      name: "De novo protein binder design and affinity screening",
      description: "Design de novo protein or peptide binders against target proteins and assess experimental binding/expression rates.",
      areas: ["proteins-complexes", "protein-structure"],
      contexts: ["research"],
      source_ids: firstSourceOfPrefix("uc-binder-20261022-protocol", "evidence-alphafold-paper"),
      taskAttr: "De novo binder design",
      scope_note: "Assay readouts (BLI, yeast display, HTRF, SPR) and target difficulty are not directly interchangeable.",
    },
    {
      id: "intake-task-protein-stability-prediction",
      name: "Protein thermostability and mutational folding effect prediction",
      description: "Predict ΔΔG or experimental stability effects of amino acid substitutions across protein mutational scans.",
      areas: ["proteins-complexes"],
      contexts: ["research"],
      source_ids: firstSourceOfPrefix("protein-stability-20261009-protocol", "discovery-model-esm-1b"),
      taskAttr: "Protein stability prediction",
      scope_note: "Separate zero-shot ranking from supervised cross-protein holdout evaluations.",
    },
    {
      id: "intake-task-viral-pathogen-classification",
      name: "Pathogen and viral sequence detection and classification",
      description: "Detect and classify viral, bacterial, or microbial pathogen reads from metagenomic or clinical sequencing.",
      areas: ["microbes-communities", "dna-genomes"],
      contexts: ["clinical_research"],
      source_ids: firstSourceOfPrefix("gfm2-20261011-buzkova2026-protocol", "evidence-official-56e5abfb5f12f1cd3b20"),
      taskAttr: "Pathogen and microbial sequence classification",
      scope_note: "Database composition, read length, and taxonomic rank differ across protocols.",
    },
    {
      id: "intake-task-phenotypic-screen-hit-discovery",
      name: "Phenotypic perturbation screen hit discovery and gene ranking",
      description: "Rank candidate genes or design sequential perturbation rounds to discover active screen hits.",
      areas: ["cells-tissues"],
      contexts: ["research"],
      source_ids: firstSourceOfPrefix("tgtval-20261009-protocol", "evidence-official-56e5abfb5f12f1cd3b20"),
      taskAttr: "Phenotypic hit discovery",
      scope_note: "Compare within matched query budgets and initial screen round assumptions.",
    },
  ];

  // Fallback check: verify every source_id actually exists in store!
  const validIds = new Set(recordsById.keys());
  return rawTasks.map((t) => {
    const validSources = t.source_ids.filter((s) => validIds.has(s));
    if (!validSources.length) {
      throw new Error(`No valid source_ids found for new task ${t.id}`);
    }
    return recordSchema.parse({
      id: t.id,
      kind: "task",
      name: t.name,
      description: t.description,
      status: "source_checked",
      facets: { areas: t.areas, contexts: t.contexts },
      source_ids: validSources,
      links: t.links ?? [],
      attributes: {
        task: t.taskAttr,
        scope_note: t.scope_note,
      },
    });
  });
}

function classifyProtocolLinks(
  p: RecordEntry,
  existingTargets: Set<string>,
  assessedUcs: Map<string, string[]>,
): Array<{ relation: "part_of" | "evaluates_task"; target_id: string }> {
  const id = p.id;
  const txt = `${id} ${p.name} ${p.description}`.toLowerCase();
  const out: Array<{ relation: "part_of" | "evaluates_task"; target_id: string }> = [];

  // 1. MassSpecGym / MSAlign / Khoo 2026 refinement (even if already has part_of msalign or discovery-benchmark-massspecgym)
  if (id.startsWith("msalign-2026-table3-task-massspecgym-") || id.startsWith("uc20260930-msalign-v2-protocol-massspecgym-")) {
    out.push({ relation: "part_of", target_id: "discovery-benchmark-massspecgym" });
    if (id.includes("formula-supplied") || id.includes("formula-oracle")) {
      out.push({ relation: "evaluates_task", target_id: "discovery-benchmark-massspecgym-formula-retrieval" });
    } else if (id.includes("no-formula") || id.includes("formula-free")) {
      out.push({ relation: "evaluates_task", target_id: "discovery-benchmark-massspecgym-mass-retrieval" });
    } else {
      out.push({ relation: "evaluates_task", target_id: "discovery-benchmark-massspecgym-molecule-retrieval" });
    }
    return out.filter((x) => existingTargets.has(x.target_id));
  }
  if (id.startsWith("lit20261011-khoo2026-protocol-massspecgym")) {
    out.push({ relation: "part_of", target_id: "discovery-benchmark-massspecgym" });
    out.push({ relation: "evaluates_task", target_id: "intake-task-msms-fingerprint-prediction" });
    return out.filter((x) => existingTargets.has(x.target_id));
  }
  if (id.startsWith("lit20261011-khoo2026-protocol-nplib1")) {
    out.push({ relation: "evaluates_task", target_id: "intake-task-msms-fingerprint-prediction" });
    return out.filter((x) => existingTargets.has(x.target_id));
  }
  if (
    id.startsWith("msgwild-v2-20261202-") ||
    id.startsWith("lit-otheromics-20261011-msgwild-protocol-") ||
    id === "paper-protocol-1e7bb17e6ce294d906" ||
    id === "paper-protocol-a18b4bc79049513fb7"
  ) {
    if (id.includes("formula-retrieval") || id.includes("t1-formula-hit-rate") || id === "paper-protocol-1e7bb17e6ce294d906") {
      out.push({ relation: "evaluates_task", target_id: "discovery-benchmark-massspecgym-formula-retrieval" });
    } else if (id.includes("mass-retrieval") || id === "paper-protocol-a18b4bc79049513fb7") {
      out.push({ relation: "evaluates_task", target_id: "discovery-benchmark-massspecgym-mass-retrieval" });
    }
    return out.filter((x) => existingTargets.has(x.target_id));
  }

  // Only add task links below if the protocol has NO existing part_of/parent/evaluates_task
  const hasAny = p.links.some((l) => l.relation === "part_of" || l.relation === "parent" || l.relation === "evaluates_task");
  if (hasAny) return [];

  // 2. Existing explicit benchmarks/tasks match
  if (id.startsWith("model-coverage-esmfold2")) out.push({ relation: "part_of", target_id: "model-coverage-esmfold2-runs-n-poses" }, { relation: "evaluates_task", target_id: "catalog-task-ligand-pose" });
  else if (id.startsWith("model-coverage-genie3")) out.push({ relation: "part_of", target_id: "model-coverage-genie3-short-monomers" }, { relation: "evaluates_task", target_id: "catalog-task-protein-design" });
  else if (id.startsWith("model-coverage-rhofold")) out.push({ relation: "part_of", target_id: "model-coverage-rhofold-casp15-natural" }, { relation: "evaluates_task", target_id: "catalog-task-rna-tertiary-structure" });
  else if (id.startsWith("model-coverage-scfoundation")) out.push({ relation: "part_of", target_id: "model-coverage-scfoundation-cell-annotation" }, { relation: "evaluates_task", target_id: "reported-task-660753ec94e631" });
  else if (id.startsWith("model-coverage-gears") || id.startsWith("perturbation-ahlmann-") || id.startsWith("perturbation-response-") || id.startsWith("perteval-scfm-")) {
    out.push({ relation: "evaluates_task", target_id: "catalog-task-cell-perturbation" });
  } else if (id.startsWith("cnv-20261009-protocol-")) {
    if (id.includes("seqc2") || id.includes("hcc1395")) out.push({ relation: "part_of", target_id: "cnv-20261009-benchmark-seqc2-hcc1395-somatic-cnv" });
    out.push({ relation: "evaluates_task", target_id: "intake-task-somatic-cnv-calling" });
  } else if (id.startsWith("somatic-20261009-protocol-")) {
    if (id.includes("seqc2")) out.push({ relation: "part_of", target_id: "cnv-20261009-benchmark-seqc2-hcc1395-somatic-cnv" });
    out.push({ relation: "evaluates_task", target_id: "intake-task-somatic-small-variant-calling" });
  } else if (id.startsWith("rna-fusion-")) {
    out.push({ relation: "evaluates_task", target_id: "intake-task-rna-fusion-detection" });
  } else if (id.startsWith("rna-splicing-") || id.startsWith("splicing-follow-up-")) {
    out.push({ relation: "evaluates_task", target_id: "intake-task-clinical-splicing-validation" });
  } else if (id.startsWith("alphagenome-2026-")) {
    if (txt.includes("splice")) out.push({ relation: "evaluates_task", target_id: "catalog-task-rna-splice-sites" });
    else if (txt.includes("enhancer")) out.push({ relation: "evaluates_task", target_id: "catalog-task-enhancer-effects" });
    else if (txt.includes("eqtl") || txt.includes("contact map")) out.push({ relation: "evaluates_task", target_id: "catalog-task-long-range-regulation" });
    else if (txt.includes("clinvar") || txt.includes("pathogenic")) out.push({ relation: "evaluates_task", target_id: "discrepancy-v4-20261023-task-clinical-missense-pathogenicity" });
    else out.push({ relation: "evaluates_task", target_id: "intake-task-regulatory-track-prediction" });
  } else if (id.startsWith("enformer-cage-")) {
    out.push({ relation: "evaluates_task", target_id: "intake-task-regulatory-track-prediction" });
  } else if (id.startsWith("feng-dna-fm-") || id.startsWith("amp-feng-")) {
    if (txt.includes("5mc")) out.push({ relation: "evaluates_task", target_id: "reported-task-988ff78f86471e" });
    else if (txt.includes("enhancer")) out.push({ relation: "evaluates_task", target_id: "catalog-task-enhancer-effects" });
    else out.push({ relation: "evaluates_task", target_id: "intake-task-dna-sequence-classification" });
  } else if (id.startsWith("ag-atlas-20261019-protocol-")) {
    if (id.includes("trait")) out.push({ relation: "part_of", target_id: "lit-genomics-20261011-traitgym-benchmark-traitgym" });
    else if (id.includes("clinvar")) out.push({ relation: "evaluates_task", target_id: "discrepancy-v4-20261023-task-clinical-missense-pathogenicity" });
    else out.push({ relation: "evaluates_task", target_id: "intake-task-regulatory-track-prediction" });
  } else if (id.startsWith("gfm-guide-20261014-protocol-evee-") || id.startsWith("lu-hetero-") || id.startsWith("phylogpn-") || id.startsWith("brca-20261009-protocol-")) {
    out.push({ relation: "evaluates_task", target_id: "discrepancy-v4-20261023-task-clinical-missense-pathogenicity" });
  } else if (id.startsWith("ctdnalit-") || id.startsWith("ctdnafrag-") || id.startsWith("ctdnameth-") || id.startsWith("ctdnajam-") || id === "amp-20261007-ctdna-fragmentomics-protocol") {
    out.push({ relation: "evaluates_task", target_id: "intake-task-ctdna-cancer-detection" });
  } else if (id.startsWith("rare-ranking-20261009-protocol-") || id.startsWith("reanalysis-kaschta-")) {
    out.push({ relation: "evaluates_task", target_id: "intake-task-rare-disease-gene-ranking" });
  } else if (id.startsWith("uc-binder-20261022-protocol-")) {
    out.push({ relation: "evaluates_task", target_id: "intake-task-de-novo-binder-design" });
  } else if (id.startsWith("protein-stability-20261009-protocol-")) {
    out.push({ relation: "evaluates_task", target_id: "intake-task-protein-stability-prediction" });
  } else if (id.startsWith("structural-20261009-protocol-")) {
    out.push({ relation: "evaluates_task", target_id: "catalog-task-complex-structure" });
  } else if (id.startsWith("gfm2-20261011-") || id.startsWith("dna-pathogen-") || id.startsWith("rna-pathogen-") || id === "amp-20261007-dna-pathogens-protocol" || id === "amp-20261007-rna-pathogens-protocol") {
    out.push({ relation: "evaluates_task", target_id: "intake-task-viral-pathogen-classification" });
  } else if (id.startsWith("pheno-20261022-") || id.startsWith("tgtval-20261009-") || id.startsWith("ucpheno-20261022-") || id === "ucc-research-protocol-project-score-prioritization") {
    out.push({ relation: "evaluates_task", target_id: "intake-task-phenotypic-screen-hit-discovery" });
  } else if (id.startsWith("regulatory-variant-20261009-protocol-")) {
    out.push({ relation: "evaluates_task", target_id: "catalog-task-enhancer-effects" });
  } else if (id.startsWith("cell-type-20261009-protocol-") || id.startsWith("ucc-research-protocol-abdelaal-")) {
    out.push({ relation: "evaluates_task", target_id: "reported-task-660753ec94e631" });
  } else if (id === "ucc-research-protocol-sctab-donor-bootstrap") {
    out.push({ relation: "part_of", target_id: "ucc-research-benchmark-sctab" }, { relation: "evaluates_task", target_id: "catalog-task-cell-reference-mapping" });
  } else if (assessedUcs.has(id)) {
    const ucs = assessedUcs.get(id)!;
    if (ucs.includes("use-case-somatic-small-variant-oncogenicity") || ucs.includes("use-case-egfr-nsclc-actionability-resistance-evidence")) {
      out.push({ relation: "evaluates_task", target_id: "intake-task-somatic-small-variant-calling" });
    } else if (ucs.includes("use-case-patient-rna-splicing-validation") || ucs.includes("use-case-splicing-follow-up")) {
      out.push({ relation: "evaluates_task", target_id: "catalog-task-rna-splice-sites" });
    } else if (ucs.includes("use-case-brca1-brca2-germline-interpretation") || ucs.includes("use-case-missense-pp3-bp4-calibrated-evidence")) {
      out.push({ relation: "evaluates_task", target_id: "discrepancy-v4-20261023-task-clinical-missense-pathogenicity" });
    }
  }
  return out.filter((x) => existingTargets.has(x.target_id));
}

function classifySplitIsolation(rec: RecordEntry): string | undefined {
  const id = rec.id;
  const txt = `${id} ${rec.name} ${rec.description}`.toLowerCase();

  // Exclude already reviewed Proteingym/RNAGym/mRNABench fixtures? No, attribute is split_isolation only, safe everywhere
  // MassSpecGym & MS/MS
  if (id.includes("khoo2026")) {
    if (id.endsWith("-a3") || id.includes("a3-")) return "unfiltered";
    if (id.includes("-random") || id.includes("random-")) return "random_split";
    if (id.includes("-scaffold") || id.includes("scaffold-")) return "scaffold_or_family_holdout";
  }
  if (id.includes("msalign")) {
    if (id.includes("mces")) return "analog_or_homology_disjoint";
    if (id.includes("formula-split") || id.includes("massspecgym-formula")) return "scaffold_or_family_holdout";
    if (id.includes("spectraverse")) return "random_split";
    if (id.includes("nplib1")) return "scaffold_or_family_holdout";
  }
  if (
    id.startsWith("msgwild-v2-20261202-") ||
    id.startsWith("lit-otheromics-20261011-msgwild-") ||
    id.startsWith("paper-dataset-3f9a5b") ||
    id.startsWith("paper-dataset-43f783") ||
    id.startsWith("paper-dataset-537c7d") ||
    id.startsWith("paper-dataset-712fb4") ||
    id.startsWith("paper-dataset-c25f9f") ||
    id.startsWith("paper-dataset-e3dee7") ||
    id.startsWith("paper-protocol-1e7bb1") ||
    id.startsWith("paper-protocol-5d42ac") ||
    id.startsWith("paper-protocol-5d8ed2") ||
    id.startsWith("paper-protocol-8c192f") ||
    id.startsWith("paper-protocol-9e2c05") ||
    id.startsWith("paper-protocol-a18b4b") ||
    id.startsWith("lit20261011-zhong2026-")
  ) {
    if (txt.includes("leaked") || txt.includes("target leaked") || txt.includes("train+val+test")) return "unfiltered";
    return "analog_or_homology_disjoint";
  }

  // TraitGym
  if (id.startsWith("ag-atlas-20261019-") && id.includes("traitgym")) return "exact_deduplicated";
  if (id.includes("traitgym")) return "scaffold_or_family_holdout";
  // PerturBench
  if (id.includes("perturbench")) {
    if (id.includes("srivatsan20") || txt.includes("covariate-transfer") || txt.includes("cell lines")) return "donor_or_cohort_holdout";
    return "scaffold_or_family_holdout";
  }
  // ClinGen
  if (id.includes("clingen") && txt.includes("post-2025")) return "donor_or_cohort_holdout";
  if (id.includes("clingen") && txt.includes("post-2023")) return "donor_or_cohort_holdout";
  // ProteinGym supervised splits
  if (id.includes("proteingym")) {
    if (txt.includes("-rand") || txt.includes("random split")) return "random_split";
    if (txt.includes("modulo") || txt.includes("contiguous")) return "scaffold_or_family_holdout";
    if (txt.includes("zero-shot")) return "analog_or_homology_disjoint";
  }
  // MFASS / BRCA1 SGE zero-shot
  if (id.includes("mfass") || id.includes("brca1-sge") || id.includes("findlay2018")) {
    return "analog_or_homology_disjoint";
  }
  // RNAGym
  if (id.includes("rnagym")) return "analog_or_homology_disjoint";
  // Explicit split clues on protocols/datasets
  if (rec.kind === "dataset" || rec.kind === "dataset_subset" || rec.kind === "protocol") {
    if (txt.includes("donor-held-out") || txt.includes("held-out cohort") || txt.includes("independent validation cohort") || txt.includes("external validation") || txt.includes("inter-dataset")) {
      return "donor_or_cohort_holdout";
    }
    if (txt.includes("scaffold split") || txt.includes("family holdout") || txt.includes("unseen-species") || txt.includes("held-out clade")) {
      return "scaffold_or_family_holdout";
    }
    if (txt.includes("random split") || txt.includes("5-fold cv") || txt.includes("10-fold cross-validation") || txt.includes("resubstitution")) {
      return id.includes("resubstitution") ? "unfiltered" : "random_split";
    }
  }
  return undefined;
}

const SAME_DATA_CLUSTERS: Array<{ canonical: string; members: string[] }> = [
  {
    canonical: "msgwild-v2-20261202-wildv2-data-formula-retrieval",
    members: [
      "lit-otheromics-20261011-msgwild-data-formula-retrieval",
      "msgwild-v2-20261202-flare-data-formula-retrieval",
      "msgwild-v2-20261202-jestr-data-formula-retrieval",
      "msgwild-v2-20261202-mvp-data-formula-retrieval",
      "msalign-2026-table3-dataset-massspecgym-mces-split-formula-supplied-candidate-pool",
      "uc20260930-msalign-v2-data-massspecgym-mces-formula-oracle",
      "paper-dataset-e3dee7ae24615eecfb",
    ],
  },
  {
    canonical: "msgwild-v2-20261202-wildv2-data-mass-retrieval",
    members: [
      "lit-otheromics-20261011-msgwild-data-mass-retrieval",
      "msgwild-v2-20261202-flare-data-mass-retrieval",
      "msgwild-v2-20261202-jestr-data-mass-retrieval",
      "msgwild-v2-20261202-mvp-data-mass-retrieval",
      "msalign-2026-table3-dataset-massspecgym-mces-split-no-formula-candidate-pool",
      "uc20260930-msalign-v2-data-massspecgym-mces-formula-free",
      "paper-dataset-43f783b5d7a7151aa9",
    ],
  },
  {
    canonical: "msgwild-v2-20261202-wildv2-data-denovo-bonus",
    members: [
      "lit-otheromics-20261011-msgwild-data-denovo-bonus",
      "msgwild-v2-20261202-diffms-data-denovo-bonus",
      "msgwild-v2-20261202-foam-data-denovo-bonus",
      "msgwild-v2-20261202-frigidv3-data-denovo-bonus",
      "msgwild-v2-20261202-madgen-data-denovo-bonus",
      "msgwild-v2-20261202-msbart-data-denovo-bonus",
      "paper-dataset-3f9a5b3d0316153887",
    ],
  },
  {
    canonical: "msalign-2026-table3-dataset-massspecgym-formula-split-formula-supplied-candidate-pool",
    members: ["uc20260930-msalign-v2-data-massspecgym-formula-formula-oracle"],
  },
  {
    canonical: "msalign-2026-table3-dataset-massspecgym-formula-split-no-formula-candidate-pool",
    members: ["uc20260930-msalign-v2-data-massspecgym-formula-formula-free"],
  },
  {
    canonical: "msalign-2026-table3-dataset-spectraverse-formula-supplied-candidate-pool",
    members: ["uc20260930-msalign-v2-data-spectraverse-formula-oracle"],
  },
  {
    canonical: "msalign-2026-table3-dataset-spectraverse-no-formula-candidate-pool",
    members: ["uc20260930-msalign-v2-data-spectraverse-formula-free"],
  },
  {
    canonical: "lit-genomics-20261011-traitgym-data-complex-traits-matched-9",
    members: ["lit-genomics-20261011-gfmbench-data-traitgym-complex"],
  },
  {
    canonical: "lit-genomics-20261011-traitgym-data-mendelian-traits-matched-9",
    members: ["lit-genomics-20261011-gfmbench-data-traitgym-mendelian"],
  },
  {
    canonical: "perturbench-dataset-norman19",
    members: ["lit-cells-networks-20261011-perturbench-v4-data-norman19"],
  },
  {
    canonical: "perturbench-dataset-srivatsan20",
    members: ["lit-cells-networks-20261011-perturbench-v4-data-srivatsan20"],
  },
  {
    canonical: "proteingym-dataset-proteingym-substitution-dms-assays",
    members: [
      "vep-lit-20261014-data-proteingym-dms-substitutions-144fe22",
      "pfmbench-dataset-proteingym",
      "reported-dataset-9c186c8f4ed3f4",
    ],
  },
  {
    canonical: "gfm-guides-20261014-evo2-brixi2026-data-brca1-sge-findlay2018",
    members: ["brca-20261009-data-ramadane2025-brca1-mave"],
  },
  {
    canonical: "lit-rna-20261011-rnagym-data-ncrna-31",
    members: ["lit-rna-20261011-rnalm-zeroshot-data-rnagym-ncrna31"],
  },
];

const CONTROL_ROLES: Record<string, string> = {
  "lit-otheromics-20261011-msgwild-config-chemberta-smiles-classifier-spectrum-free-original-candidate-canonicalization": "leaked or buggy ablation control",
  "lit-otheromics-20261011-msgwild-config-chemformer-two-stage-retrieval-original-candidate-canonicalization": "leaked or buggy ablation control",
  "lit-otheromics-20261011-msgwild-config-dreams-spectral-encoder-aligned-to-frozen-chemberta-original-candidate-canonicalization": "leaked or buggy ablation control",
  "lit-otheromics-20261011-msgwild-config-mist-plus-molforge-reimplemented-by-the-authors-batched-inference-bug-batch-size-24": "leaked or buggy ablation control",
  "lit-otheromics-20261011-msgwild-config-mist-retrieval-with-the-ground-truth-formula": "oracle upper-bound control",
  "lit-otheromics-20261011-msgwild-config-pubchem-default-ranking-spectrum-blind": "null control",
  "lit-otheromics-20261011-msgwild-config-random-ranking": "null control",
  "lit-otheromics-20261011-msgwild-config-random-ranking-among-candidates-filtered-by-the-ground-truth-formula": "null control",
  "lit-otheromics-20261011-msgwild-config-ranking-by-number-of-chiral-atoms-spectrum-blind": "null control",
  "msgwild-v2-20261202-madgen-config-madgen-oracle-ground-truth-scaffold": "oracle upper-bound control",
  "msgwild-v2-20261202-wildv2-config-frigid-arxiv-v2-leaked-augmentation-wild-v2": "leaked or buggy ablation control",
  "msgwild-v2-20261202-wildv2-config-mist-retrieval-with-ground-truth-formula-on-mass-pool-wild-v2": "oracle upper-bound control",
  "msgwild-v2-20261202-wildv2-config-mist-vdiffms-plus-molforge-inflated-batch-size-24-wild-v2": "leaked or buggy ablation control",
  "msgwild-v2-20261202-wildv2-config-random-ranking-wild-v2": "null control",
  "msgwild-v2-20261202-wildv2-config-random-ranking-with-ground-truth-formula-wild-v2": "null control",
  "msgwild-v2-20261202-wildv2-config-t1-setting-1": "leaked or buggy ablation control",
  "msgwild-v2-20261202-wildv2-config-t1-setting-2": "leaked or buggy ablation control",
  "msgwild-v2-20261202-wildv2-config-t1-setting-3": "leaked or buggy ablation control",
  "structural-20261009-config-fromm2026-af3-aeitm-oracle": "oracle upper-bound control",
  "structural-20261009-config-fromm2026-af3-aerankconf-oracle": "oracle upper-bound control",
  "structural-20261009-config-fromm2026-af3-aetm-oracle": "oracle upper-bound control",
  "structural-20261009-config-fromm2026-af3-dockq-oracle": "oracle upper-bound control",
  "tgtval-20261009-config-debrouwer2026-oracle-knn": "oracle upper-bound control",
};

const COMPILATIONS: Array<{ id: string; origEval: string }> = [
  { id: "vep-uc-20261014-eval-bergquist2025-intervals-mutpred2", origEval: "vep-uc-20261014-eval-pejaver2022-intervals-mutpred2" },
  { id: "vep-uc-20261014-eval-bergquist2025-intervals-revel", origEval: "vep-uc-20261014-eval-pejaver2022-intervals-revel" },
  { id: "vep-uc-20261014-eval-bergquist2025-intervals-vest4", origEval: "vep-uc-20261014-eval-pejaver2022-intervals-vest4" },
  { id: "msgwild-v2-20261202-wildv2-eval-frigid-base-with-mist-4m-aug-wild-v2-denovo-bonus-top-1-accuracy", origEval: "msgwild-v2-20261202-frigidv3-eval-frigid-base-with-mist-4m-aug-frigid-v3-denovo-top-1-accuracy" },
  { id: "msgwild-v2-20261202-wildv2-eval-frigid-base-with-mist-4m-aug-wild-v2-denovo-bonus-top-1-mces", origEval: "msgwild-v2-20261202-frigidv3-eval-frigid-base-with-mist-4m-aug-frigid-v3-denovo-top-1-mces" },
  { id: "msgwild-v2-20261202-wildv2-eval-frigid-base-with-mist-4m-aug-wild-v2-denovo-bonus-top-1-tanimoto", origEval: "msgwild-v2-20261202-frigidv3-eval-frigid-base-with-mist-4m-aug-frigid-v3-denovo-top-1-tanimoto" },
  { id: "msgwild-v2-20261202-wildv2-eval-frigid-base-with-mist-4m-aug-wild-v2-denovo-bonus-top-10-accuracy", origEval: "msgwild-v2-20261202-frigidv3-eval-frigid-base-with-mist-4m-aug-frigid-v3-denovo-top-10-accuracy" },
  { id: "msgwild-v2-20261202-wildv2-eval-frigid-base-with-mist-4m-aug-wild-v2-denovo-bonus-top-10-mces", origEval: "msgwild-v2-20261202-frigidv3-eval-frigid-base-with-mist-4m-aug-frigid-v3-denovo-top-10-mces" },
  { id: "msgwild-v2-20261202-wildv2-eval-frigid-base-with-mist-4m-aug-wild-v2-denovo-bonus-top-10-tanimoto", origEval: "msgwild-v2-20261202-frigidv3-eval-frigid-base-with-mist-4m-aug-frigid-v3-denovo-top-10-tanimoto" },
  { id: "msgwild-v2-20261202-wildv2-eval-frigid-with-mist-4m-aug-wild-v2-denovo-bonus-top-1-accuracy", origEval: "msgwild-v2-20261202-frigidv3-eval-frigid-with-mist-4m-aug-frigid-v3-denovo-top-1-accuracy" },
  { id: "msgwild-v2-20261202-wildv2-eval-frigid-with-mist-4m-aug-wild-v2-denovo-bonus-top-1-mces", origEval: "msgwild-v2-20261202-frigidv3-eval-frigid-with-mist-4m-aug-frigid-v3-denovo-top-1-mces" },
  { id: "msgwild-v2-20261202-wildv2-eval-frigid-with-mist-4m-aug-wild-v2-denovo-bonus-top-1-tanimoto", origEval: "msgwild-v2-20261202-frigidv3-eval-frigid-with-mist-4m-aug-frigid-v3-denovo-top-1-tanimoto" },
  { id: "msgwild-v2-20261202-wildv2-eval-frigid-with-mist-4m-aug-wild-v2-denovo-bonus-top-10-accuracy", origEval: "msgwild-v2-20261202-frigidv3-eval-frigid-with-mist-4m-aug-frigid-v3-denovo-top-10-accuracy" },
  { id: "msgwild-v2-20261202-wildv2-eval-frigid-with-mist-4m-aug-wild-v2-denovo-bonus-top-10-mces", origEval: "msgwild-v2-20261202-frigidv3-eval-frigid-with-mist-4m-aug-frigid-v3-denovo-top-10-mces" },
  { id: "msgwild-v2-20261202-wildv2-eval-frigid-with-mist-4m-aug-wild-v2-denovo-bonus-top-10-tanimoto", origEval: "msgwild-v2-20261202-frigidv3-eval-frigid-with-mist-4m-aug-frigid-v3-denovo-top-10-tanimoto" },
  { id: "msgwild-v2-20261202-wildv2-eval-mist-4m-aug-plus-molforge-corrected-wild-v2-denovo-bonus-top-1-accuracy", origEval: "msgwild-v2-20261202-frigidv3-eval-mist-4m-aug-plus-molforge-frigid-v3-reimplementation-denovo-top-1-accuracy" },
  { id: "msgwild-v2-20261202-wildv2-eval-mist-4m-aug-plus-molforge-corrected-wild-v2-denovo-bonus-top-1-mces", origEval: "msgwild-v2-20261202-frigidv3-eval-mist-4m-aug-plus-molforge-frigid-v3-reimplementation-denovo-top-1-mces" },
  { id: "msgwild-v2-20261202-wildv2-eval-mist-4m-aug-plus-molforge-corrected-wild-v2-denovo-bonus-top-1-tanimoto", origEval: "msgwild-v2-20261202-frigidv3-eval-mist-4m-aug-plus-molforge-frigid-v3-reimplementation-denovo-top-1-tanimoto" },
  { id: "msgwild-v2-20261202-wildv2-eval-mist-4m-aug-plus-molforge-corrected-wild-v2-denovo-bonus-top-10-accuracy", origEval: "msgwild-v2-20261202-frigidv3-eval-mist-4m-aug-plus-molforge-frigid-v3-reimplementation-denovo-top-10-accuracy" },
  { id: "msgwild-v2-20261202-wildv2-eval-mist-4m-aug-plus-molforge-corrected-wild-v2-denovo-bonus-top-10-mces", origEval: "msgwild-v2-20261202-frigidv3-eval-mist-4m-aug-plus-molforge-frigid-v3-reimplementation-denovo-top-10-mces" },
  { id: "msgwild-v2-20261202-wildv2-eval-mist-4m-aug-plus-molforge-corrected-wild-v2-denovo-bonus-top-10-tanimoto", origEval: "msgwild-v2-20261202-frigidv3-eval-mist-4m-aug-plus-molforge-frigid-v3-reimplementation-denovo-top-10-tanimoto" },
];

const RESTORE_INDEPENDENT_PREFIX = "msgwild-v2-20261202-frigidv3-eval-mist-4m-aug-plus-molforge-frigid-v3-reimplementation-denovo-";

const phase = process.argv[2];
const records = loadRecords(ROOT);
const byId = new Map(records.map((r) => [r.id, r]));
const provenance = readProvenance(ROOT);

fs.mkdirSync(path.join(BATCH_DIR, "extract"), { recursive: true });

if (phase === "add") {
  const newTasks = buildCanonicalTasks(byId);
  const outPath = path.join(BATCH_DIR, "batch.jsonl");
  fs.writeFileSync(outPath, newTasks.map((t) => JSON.stringify(t)).join("\n") + "\n");
  console.log(`Wrote ${newTasks.length} canonical task records to ${outPath}`);
} else if (phase === "changes") {
  const validTargets = new Set(byId.keys());
  const assessedUcs = new Map<string, string[]>();
  for (const r of records) {
    if (r.kind === "use_case") {
      for (const l of r.links) {
        if (l.relation === "assessed_by") {
          const list = assessedUcs.get(l.target_id) ?? [];
          list.push(r.id);
          assessedUcs.set(l.target_id, list);
        }
      }
    }
  }

  // Index canonical systems by normalized base name for orphan configuration linking
  const canonByNorm = new Map<string, RecordEntry[]>();
  for (const r of records) {
    if (["model", "method", "pipeline", "service"].includes(r.kind) && !["excluded", "disputed", "superseded"].includes(r.status)) {
      const k = normSys(r.name);
      if (k) {
        const arr = canonByNorm.get(k) ?? [];
        arr.push(r);
        canonByNorm.set(k, arr);
      }
    }
  }

  const changedIds = new Set<string>();
  const working = new Map<string, RecordEntry>();
  const getClone = (id: string): RecordEntry => {
    let w = working.get(id);
    if (!w) {
      w = structuredClone(byId.get(id)!);
      working.set(id, w);
    }
    return w;
  };

  const counts = {
    paper_compilation: 0,
    control_roles: 0,
    same_data_as: 0,
    protocol_links: 0,
    orphan_configs: 0,
    split_isolation: 0,
    audit_checklist: 0,
  };

  // 1. Provenance paper_compilation + original_evaluation (and restore any misdirected target)
  for (const r of records) {
    if (r.kind === "evaluation" && r.id.startsWith(RESTORE_INDEPENDENT_PREFIX)) {
      if (r.attributes.origin !== "independent_paper" || r.links.some((l) => l.relation === "original_evaluation")) {
        const rec = getClone(r.id);
        rec.attributes.origin = "independent_paper";
        rec.links = rec.links.filter((l) => l.relation !== "original_evaluation");
        changedIds.add(r.id);
      }
    }
  }
  for (const { id, origEval } of COMPILATIONS) {
    if (!validTargets.has(id) || !validTargets.has(origEval)) continue;
    const rec = getClone(id);
    let mod = false;
    if (rec.attributes.origin !== "paper_compilation") {
      rec.attributes.origin = "paper_compilation";
      mod = true;
    }
    if (addLinkIfMissing(rec, "original_evaluation", origEval)) mod = true;
    if (mod) {
      changedIds.add(id);
      counts.paper_compilation += 1;
    }
  }

  // 2. Control/ablation method_role markings
  for (const [cid, role] of Object.entries(CONTROL_ROLES)) {
    if (!validTargets.has(cid)) continue;
    const rec = getClone(cid);
    if (rec.attributes.method_role !== role) {
      rec.attributes.method_role = role;
      changedIds.add(cid);
      counts.control_roles += 1;
    }
  }

  // 3. Canonical same_data_as clusters
  for (const { canonical, members } of SAME_DATA_CLUSTERS) {
    if (!validTargets.has(canonical)) continue;
    for (const m of members) {
      if (!validTargets.has(m)) continue;
      const rec = getClone(m);
      if (addLinkIfMissing(rec, "same_data_as", canonical)) {
        changedIds.add(m);
        counts.same_data_as += 1;
      }
    }
  }

  // 4. Protocol evaluates_task / part_of links
  for (const r of records) {
    if (r.kind !== "protocol") continue;
    const additions = classifyProtocolLinks(r, validTargets, assessedUcs);
    if (!additions.length) continue;
    const rec = getClone(r.id);
    let mod = false;
    for (const { relation, target_id } of additions) {
      if (addLinkIfMissing(rec, relation, target_id)) {
        mod = true;
        counts.protocol_links += 1;
      }
    }
    if (mod) changedIds.add(r.id);
  }

  // 5. Orphan configuration linking (`configuration_of`) + repair feng-dna-fm NT-v2 -> catalog-model-nt-v2
  for (const r of records) {
    if (r.kind !== "configuration" || ["excluded", "disputed", "superseded"].includes(r.status)) continue;
    if (r.id.startsWith("feng-dna-fm-") && r.id.endsWith("-nt-v2") && validTargets.has("catalog-model-nt-v2")) {
      const hasWrong = r.links.some((l) => l.relation === "configuration_of" && l.target_id === "mimic-2026-mrnabench-method-nt-v2");
      const hasRight = r.links.some((l) => l.relation === "configuration_of" && l.target_id === "catalog-model-nt-v2");
      if (hasWrong || !hasRight) {
        const rec = getClone(r.id);
        rec.links = rec.links.filter((l) => !(l.relation === "configuration_of" && l.target_id === "mimic-2026-mrnabench-method-nt-v2"));
        addLinkIfMissing(rec, "configuration_of", "catalog-model-nt-v2");
        changedIds.add(r.id);
        counts.orphan_configs += 1;
      }
      continue;
    }
    if (r.links.some((l) => ["configuration_of", "family", "uses_model", "alias_of"].includes(l.relation))) continue;
    const k = normSys(r.name);
    const cands = canonByNorm.get(k) ?? [];
    if (cands.length !== 1) continue;
    const target = cands[0];
    if (GENERIC_ARCH.has(k) && !areaCompatible(r.facets.areas, target.facets.areas)) continue;
    if (!areaCompatible(r.facets.areas, target.facets.areas)) continue;
    const rec = getClone(r.id);
    if (addLinkIfMissing(rec, "configuration_of", target.id)) {
      changedIds.add(r.id);
      counts.orphan_configs += 1;
    }
  }

  // 6. split_isolation backfill on datasets, dataset_subsets, protocols, evaluations
  const dataSplitMap = new Map<string, string>();
  const protSplitMap = new Map<string, string>();
  for (const r of records) {
    if (r.kind === "dataset" || r.kind === "dataset_subset" || r.kind === "protocol") {
      const sp = classifySplitIsolation(r);
      if (sp) {
        if (r.kind === "protocol") protSplitMap.set(r.id, sp);
        else dataSplitMap.set(r.id, sp);
        const rec = getClone(r.id);
        if (rec.attributes.split_isolation !== sp) {
          rec.attributes.split_isolation = sp;
          changedIds.add(r.id);
          counts.split_isolation += 1;
        }
      }
    }
  }
  for (const r of records) {
    if (r.kind !== "evaluation") continue;
    const direct = classifySplitIsolation(r);
    const dataLink = r.links.find((l) => l.relation === "data")?.target_id;
    const protLink = r.links.find((l) => l.relation === "assessment")?.target_id;
    const sp = direct ?? (dataLink ? dataSplitMap.get(dataLink) : undefined) ?? (protLink ? protSplitMap.get(protLink) : undefined);
    if (sp) {
      const rec = getClone(r.id);
      if (rec.attributes.split_isolation !== sp) {
        rec.attributes.split_isolation = sp;
        changedIds.add(r.id);
        counts.split_isolation += 1;
      }
    }
  }

  // 7. use_case.audit_checklist across all 39 use cases
  for (const r of records) {
    if (r.kind !== "use_case") continue;
    const rec = getClone(r.id);
    rec.attributes.audit_checklist = buildAuditChecklist(r);
    changedIds.add(r.id);
    counts.audit_checklist += 1;
  }

  // Serialize exact changes.jsonl with base_sha256 & sha256 from recordSchema.parse
  const changeLines: string[] = [];
  for (const id of [...changedIds].sort()) {
    const prov = provenance.get(id);
    if (!prov) throw new Error(`Missing provenance for ${id}`);
    const parsed = recordSchema.parse(working.get(id)!);
    const sha256 = recordSha256(parsed);
    if (sha256 === prov.sha256) continue;
    changeLines.push(JSON.stringify({ id, base_sha256: prov.sha256, sha256, record: parsed }));
  }

  const outPath = path.join(BATCH_DIR, "changes.jsonl");
  fs.writeFileSync(outPath, changeLines.join("\n") + "\n");
  fs.writeFileSync(path.join(BATCH_DIR, "extract/summary.json"), JSON.stringify({ total_changes: changeLines.length, counts }, null, 2) + "\n");
  console.log(JSON.stringify({ total_changes: changeLines.length, counts }, null, 2));
} else {
  console.error("Usage: tsx build_remediation.ts add | changes");
  process.exit(1);
}
