// Build changes.jsonl for the genomic foundation-model linking batch (2026-12-08).
// Adds only links: configuration_of on unparented DNA/RNA configurations whose name states the
// parent model, and alias_of between duplicate model records of the same named model.
// No IDs, values, statuses, descriptions or source hashes are touched.
// Run: npx tsx data/omics/genomic-fm-linking-20261208/extract/build_changes.ts
import fs from "node:fs";
import path from "node:path";
import { readProvenance, recordFiles, recordSha256 } from "../../../../scripts/omics/records";
import { recordSchema } from "../../../../scripts/omics/schema";

const OUT = path.join("data/omics/genomic-fm-linking-20261208", "changes.jsonl");

const M = {
  caduceus: "regulatory-variant-20261009-model-caduceus",
  hyena: "regulatory-variant-20261009-model-hyenadna",
  dnabert2: "discovery-model-dnabert-2",
  dnabert1: "lit-genomics-20261011-gfmbench-model-dnabert",
  genalm: "regulatory-variant-20261009-model-gena-lm",
  generator: "lit-genomics-20261011-geneb-model-generator",
  genomeocean: "lit-genomics-20261011-geneb-model-genomeocean",
  omnidna: "lit-genomics-20261011-geneb-model-omni-dna",
  evo: "lit-genomics-20261011-geneb-model-evo",
  aidorna: "lit-rna-20261011-rnalm-zeroshot-model-aido-rna",
  birna: "lit-rna-20261011-rnalm-zeroshot-model-birna-bert",
  rinalmo: "lit-rna-20261011-rnalm-zeroshot-model-rinalmo",
  rnaernie: "gfm2-20261011-you2026-model-rnaernie",
  dnaberts: "gfm2-20261011-buzkova2026-model-dnabert-s",
  ernierna: "lit-rna-20261011-rnalm-zeroshot-model-ernie-rna",
  orthrus: "lit-rna-20261011-rnagym-model-orthrus",
  rnabert: "gfm2-20261011-you2026-model-rnabert",
  splicebert: "gfm2-20261011-you2026-model-splicebert",
  dragen: "cnv-20261009-method-dragen",
  delfi: "ctdnafrag-20261009-method-delfi",
  karius: "dna-pathogen-20261011-wolf2026-service-karius",
  phastcons: "somatic-oncogenicity-20261009-method-phastcons",
};

// Explicit configuration -> parent map (non-Feng, non-DART-Eval).
const explicit: Record<string, string> = {
  "bend-method-dnabert": M.dnabert1,
  "bend-method-gena-lm-bert": M.genalm,
  "bend-method-gena-lm-bigbird": M.genalm,
  "bend-method-hyenadna-large": M.hyena,
  "bend-method-hyenadna-tiny": M.hyena,
  "gue-method-dnabert-3-mer": M.dnabert1,
  "gue-method-dnabert-4-mer": M.dnabert1,
  "gue-method-dnabert-5-mer": M.dnabert1,
  "gue-method-dnabert-6-mer": M.dnabert1,
  "nabench-method-aido-rna": M.aidorna,
  "nabench-method-birna-bert": M.birna,
  "nabench-method-dnabert": M.dnabert1,
  "nabench-method-dnabert-6": M.dnabert1,
  "nabench-method-evo-1-5-8k-base": M.evo,
  "nabench-method-evo-1-8k": M.evo,
  "nabench-method-evo-1-8k-base": M.evo,
  "nabench-method-gena-lm-large": M.genalm,
  "nabench-method-generator-3b": M.generator,
  "nabench-method-hyenadna": M.hyena,
  "nabench-method-rinalmo-giga": M.rinalmo,
  "nabench-method-rnaernie": M.rnaernie,
  "mrnabench-method-aido-rna": M.aidorna,
  "mrnabench-method-dnabert-s": M.dnaberts,
  "mrnabench-method-ernie-rna": M.ernierna,
  "mrnabench-method-evo1": M.evo,
  "mrnabench-method-hyenadna": M.hyena,
  "mrnabench-method-orthrus": M.orthrus,
  "mrnabench-method-rinalmo": M.rinalmo,
  "mrnabench-method-rnabert": M.rnabert,
  "mrnabench-method-rnaernie": M.rnaernie,
  "mrnabench-method-splicebert": M.splicebert,
  "geneb-method-gena-lm-large-t2t": M.genalm,
  "geneb-method-generator-eukaryote-1-2b": M.generator,
  "geneb-method-generator-eukaryote-3b": M.generator,
  "geneb-method-genomeocean-4b": M.genomeocean,
  "geneb-method-genomeocean-500m": M.genomeocean,
  "geneb-method-omni-dna-1b": M.omnidna,
  "amp-config-dragen42-cnv-sv": M.dragen,
  "amp-config-dragen42-phase4-runtime": M.dragen,
  "amp-20261007-ctdna-fragmentomics-configuration": M.delfi,
  "amp-20261007-dna-pathogens-configuration": M.karius,
};

// Duplicate model records of the same named model: alias -> canonical.
const aliases: Record<string, string> = {
  "gfm2-20261011-you2026-model-dnabert": M.dnabert1,
  "lit-genomics-20261011-geneb-model-dnabert-s": M.dnaberts,
  "gfm2-20261011-datta2026-model-omni-dna": M.omnidna,
  "lit-genomics-20261011-geneb-model-splicebert": M.splicebert,
  "lit-microbial-20261011-virobench-model-aido-rna": M.aidorna,
  "lit-microbial-20261011-virobench-model-birna-bert": M.birna,
  "lit-microbial-20261011-virobench-model-mp-rna": "lit-rna-20261011-rnalm-zeroshot-model-mp-rna",
  "lit-microbial-20261011-virobench-model-rinalmo": M.rinalmo,
  "gfm2-20261011-datta2026-model-generator-v2": M.generator,
  "lit-genomics-20261011-traitgym-method-phastcons": M.phastcons,
};

// Split-study source records from the same underlying work without shared DOI or companion_of.
const companions: Record<string, string> = {
  "rewire-local-20261121-evo2ops-source-current-predictors": "rewire-local-20261121-evo2ops-source-results",
  "evidence-expansion-p2-evidence-discovery-final-geneb-47975089c0ca": "lit-genomics-20261011-geneb-source-leaderboard",
  "benchmark-pages-20261127-batch1-geneb-leaderboard-source-paper": "lit-genomics-20261011-geneb-source-leaderboard",
  "benchmark-pages-20261127-batch1-genbench-source-paper": "lit-genomics-20261011-genbench-source-liu2024",
};

function nameParent(id: string, name: string): string | undefined {
  if (!id.startsWith("feng-dna-fm-") && !id.startsWith("dart-eval-method-")) return undefined;
  if (name.startsWith("Caduceus")) return M.caduceus;
  if (name.startsWith("DNABERT-2")) return M.dnabert2;
  if (name.startsWith("HyenaDNA")) return M.hyena;
  return undefined;
}

const PARENT_RELATIONS = new Set(["configuration_of", "variant_of", "family"]);
const records = new Map<string, any>();
for (const file of recordFiles()) {
  for (const line of fs.readFileSync(file, "utf8").split("\n")) {
    if (!line.trim()) continue;
    const r = JSON.parse(line);
    records.set(r.id, r);
  }
}
const provenance = readProvenance();

const out: string[] = [];
const report: string[] = [];
const touched = new Set<string>();
function emit(id: string, relation: string, target: string) {
  const stored = records.get(id);
  if (!stored) throw new Error(`missing record ${id}`);
  if (!records.has(target)) throw new Error(`missing target ${target} for ${id}`);
  if (touched.has(id)) throw new Error(`${id} touched twice`);
  const links: any[] = stored.links ?? [];
  if (relation === "configuration_of" && links.some((l) => PARENT_RELATIONS.has(l.relation)))
    throw new Error(`${id} already has a parent link`);
  if (relation === "alias_of" && links.some((l) => l.relation === "alias_of"))
    throw new Error(`${id} already has an alias_of link`);
  if (relation === "alias_of" && (records.get(target).links ?? []).some((l: any) => l.relation === "alias_of"))
    throw new Error(`alias target ${target} is itself an alias`);
  if (relation === "companion_of" && links.some((l) => l.relation === "companion_of" && l.target_id === target))
    return;
  const next = recordSchema.parse({ ...stored, links: [...links, { relation, target_id: target }] });
  const row = provenance.get(id);
  if (!row) throw new Error(`no provenance for ${id}`);
  out.push(JSON.stringify({ id, base_sha256: row.sha256, sha256: recordSha256(next), record: next }));
  touched.add(id);
  report.push(`${relation}\t${id}\t${target}`);
}

for (const [id, r] of [...records.entries()].sort(([a], [b]) => (a < b ? -1 : 1))) {
  if (r.kind !== "configuration") continue;
  if ((r.links ?? []).some((l: any) => PARENT_RELATIONS.has(l.relation))) continue;
  const parent = explicit[id] ?? nameParent(id, r.name);
  if (parent) emit(id, "configuration_of", parent);
}
for (const id of Object.keys(explicit)) if (!touched.has(id)) throw new Error(`explicit ${id} not emitted`);
for (const [id, target] of Object.entries(aliases)) emit(id, "alias_of", target);
for (const [id, target] of Object.entries(companions)) emit(id, "companion_of", target);

fs.writeFileSync(OUT, out.join("\n") + "\n");
fs.writeFileSync(path.join("data/omics/genomic-fm-linking-20261208", "link-report.tsv"), "relation\tid\ttarget\n" + report.join("\n") + "\n");
console.log(`Wrote ${out.length} changes to ${OUT}`);
