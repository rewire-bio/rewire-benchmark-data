import { mappingEvidenceHash } from "../../shared/omics/use-cases";

/** One source, protocol, configuration, evaluation and result, a use case and a mapping of it. */
export function fixture() {
    const snapshot = {
      schema_version: "1.1" as const,
      release_id: "2026-10-05-aaaaaaaaaaaa",
      released_at: "2026-10-05T00:00:00Z",
      coverage: {},
      records: [
        { id: "src-1", kind: "source", name: "Source", description: "d", status: "source_checked",
          facets: {}, source_ids: [], links: [], attributes: { url: "https://example.org", version: "1", retrieved_at: "2026-10-01T00:00:00Z" } },
        { id: "protocol-1", kind: "protocol", name: "Protocol", description: "d", status: "source_checked",
          facets: {}, source_ids: ["src-1"], links: [], attributes: { version: "1", task: "t", scope_note: "n", missing_metadata: [] } },
        { id: "config-1", kind: "configuration", name: "Config", description: "d", status: "source_checked",
          facets: {}, source_ids: ["src-1"], links: [], attributes: { version: "1", reported_name: "Config", missing_metadata: [] } },
        { id: "eval-1", kind: "evaluation", name: "Evaluation", description: "d", status: "source_checked",
          facets: {}, source_ids: ["src-1"], links: [{ relation: "protocol", target_id: "protocol-1" }, { relation: "configuration", target_id: "config-1" }],
          attributes: { origin: "author_reported", protocol: "protocol-1", version: "1", comparison: {}, missing_metadata: [] } },
        { id: "result-1", kind: "result", name: "Result", description: "d", status: "source_checked",
          facets: {}, source_ids: ["src-1"], links: [{ relation: "evaluation", target_id: "eval-1" }],
          attributes: {
            printed_value: "not reported", numeric_value: null, metric: "m", metric_direction: "unknown",
            unit: null, uncertainty: null, source_locator: "p1",
            review: { method: "automated_source_review", reviewer: "test", reviewed_at: "2026-10-01T00:00:00Z", notes: "n" },
            missing_metadata: [],
          } },
      ],
    } as any;
    const useCase = {
      id: "uc-1", slug: "uc-1", title: "Case", question: "Q?", area: "area",
      contexts: ["research"], search_terms: [], intended_users: ["u"], decision: "d",
      inputs: ["i"], output: "o", setting: "s", exclusions: [],
      clinical_scope: "c", evidence_gaps: [],
      citations: [{ source_id: "src-1", locator: "p1" }],
      review: { method: "automated_source_review", actor: "test", reviewed_at: "2026-10-01T00:00:00Z", note: "n" },
      planned_work: [],
    };
    const draftMapping = {
      id: "map-1", use_case_id: "uc-1", lifecycle: "active" as const, revision: 1, reason: "r",
      protocol_id: "protocol-1", evaluation_ids: ["eval-1"], endpoint: "e", relevance: "direct" as const,
      rationale: "r", constraints: [], limitations: [],
      citations: [{ source_id: "src-1", locator: "p1" }],
      review: { method: "automated_source_review" as const, actor: "test", reviewed_at: "2026-10-01T00:00:00Z", note: "n" },
    };
    return { snapshot, useCase, draftMapping };
}
/** Use-case inputs with each mapping bound to the evidence it rests on in `snapshot`. */
export function reviewedInputs(snapshot: any, use_cases: any[], mappings: any[]) {
  return { schema_version: "1.0" as const, use_cases, mappings: mappings.map((mapping) => ({
    ...mapping, evidence_sha256: mappingEvidenceHash(snapshot, use_cases.find((u) => u.id === mapping.use_case_id), mapping),
  })) };
}
