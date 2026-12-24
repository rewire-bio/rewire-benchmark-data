import { describe, expect, it } from "vitest";
import type { CatalogueRecord, CatalogueSnapshot } from "../shared/omics/catalogue-query";
import { buildUseCaseArtifact, createUseCaseQuery, mappingEvidenceHash, useCaseDeclaration, type Mapping, type UseCase, type UseCaseInputs } from "../shared/omics/use-cases";

/** A use case is linked from the model a tested configuration belongs to, when that relationship
 * is itself reviewed evidence. Records written here. */
const review = { method: "automated_source_review" as const, actor: "Automated test fixture", reviewed_at: "2026-09-25T12:00:00Z", note: "Synthetic fixture, not scientific review" };
const record = (id: string, kind: CatalogueRecord["kind"], extra: Partial<CatalogueRecord> = {}): CatalogueRecord => ({
  id, kind, name: id, description: "Written in the test", status: "source_checked", facets: { areas: ["genomics"] },
  source_ids: kind === "source" ? [] : ["source"], links: [], attributes: {}, ...extra,
});
const claim = (id: string, subject: string, relation: string, target: string) => record(id, "claim", {
  links: [{ relation: "subject", target_id: subject }], attributes: { field: `links:${relation}:${target}`, value: target, source_locator: "Synthetic relationship" },
});

function linksFrom(parents: CatalogueRecord[], claims: CatalogueRecord[]) {
  const records: CatalogueRecord[] = [
    record("source", "source", { attributes: { url: "https://example.org/fixture", sha256: "a".repeat(64) } }),
    record("suite", "benchmark"),
    record("protocol", "protocol", { links: [{ relation: "part_of", target_id: "suite" }] }),
    claim("suite-link", "protocol", "part_of", "suite"),
    record("config", "configuration", { links: parents.map((parent) => ({ relation: "variant_of", target_id: parent.id })) }),
    record("evaluation", "evaluation", { links: [{ relation: "configuration", target_id: "config" }, { relation: "protocol", target_id: "protocol" }], attributes: { origin: "rewire_run" } }),
    record("result", "result", { links: [{ relation: "evaluation", target_id: "evaluation" }], attributes: { metric: "Spearman", numeric_value: "0.5", uncertainty: null, source_locator: "/metric" } }),
    ...parents,
    ...claims,
  ];
  const entry: UseCase = {
    id: "case", slug: "case", title: "Use case", question: "Which model?", area: "genomics", contexts: ["research"], search_terms: [],
    intended_users: ["Researcher"], decision: "Choose a method", inputs: ["Inputs"], output: "Output", setting: "Setting", exclusions: [],
    clinical_scope: "Research only", evidence_gaps: [], citations: [{ source_id: "source", locator: "Scope" }], review, planned_work: [],
  };
  const mapping: Mapping = {
    id: "mapping", use_case_id: "case", lifecycle: "active", revision: 1, reason: "Source review", protocol_id: "protocol",
    evaluation_ids: ["evaluation"], endpoint: "Endpoint", relevance: "proxy", rationale: "Rationale", constraints: [], limitations: [],
    citations: [{ source_id: "source", locator: "/metric" }], review,
  };
  const snapshot: CatalogueSnapshot = { schema_version: "1.1", release_id: "2026-09-25-333333333333", released_at: "2026-09-25T12:00:00Z", coverage: {}, records };
  mapping.evidence_sha256 = mappingEvidenceHash(snapshot, entry, mapping);
  const inputs: UseCaseInputs = { schema_version: "1.0", use_cases: [entry], mappings: [mapping] };
  const query = createUseCaseQuery(snapshot, buildUseCaseArtifact(snapshot, inputs), useCaseDeclaration(inputs));
  return (id: string) => query.links({ id }).items.length;
}

describe("use case links from a configuration's parent", () => {
  it("reach a current model whose relationship is reviewed, and no other parent", () => {
    const parents = [
      record("model", "model"),
      record("unreviewed-model", "model"),
      record("withdrawn-model", "model", { status: "superseded" }),
      record("dataset", "dataset"),
    ];
    const links = linksFrom(parents, [
      claim("model-link", "config", "variant_of", "model"),
      claim("withdrawn-link", "config", "variant_of", "withdrawn-model"),
      claim("dataset-link", "config", "variant_of", "dataset"),
    ]);
    expect(links("config")).toBe(1);
    expect(links("model")).toBe(1);
    expect(links("unreviewed-model")).toBe(0);
    expect(links("withdrawn-model")).toBe(0);
    expect(links("dataset")).toBe(0);
  });
});
