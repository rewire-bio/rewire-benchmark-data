import { describe, expect, it } from "vitest";
import { loadRecords } from "../scripts/omics/records";
import { publicRecords } from "../scripts/omics/schema";
import { buildUseCaseArtifact, claimPins, deriveUseCaseInputs, mappingEvidenceHash, parseUseCaseInputs, type UseCaseInputs } from "../shared/omics/use-cases";
import type { CatalogueRecord } from "../shared/omics/catalogue-query";

/** Use case inputs at their edges: a judgement that replaces an earlier one, and a protocol
 * anchor that names the methods it was measured with. */
const review = { method: "automated_source_review" as const, actor: "Test fixture", reviewed_at: "2026-09-25T00:00:00Z", note: "Synthetic evidence; no scientific claim." };
const active = (id: string, extra: object = {}) => ({
  id, use_case_id: "test-case", lifecycle: "active", revision: 2, reason: "Initial review", protocol_id: "test-protocol",
  evaluation_ids: [], endpoint: "Test endpoint", relevance: "proxy", rationale: "Synthetic scope", constraints: [], limitations: ["No measurements"],
  citations: [{ source_id: "test-source", locator: "Scope" }], review, evidence_sha256: "0".repeat(64), ...extra,
});
const superseded = (id: string, extra: object = {}) => ({
  id, use_case_id: "test-case", lifecycle: "superseded", revision: 1, reason: "Replaced", prior_release_id: "2026-09-01-000000000000",
  evaluation_ids: [], constraints: [], limitations: [], citations: [], ...extra,
});
const inputsWith = (mappings: object[]) => ({
  schema_version: "1.0",
  use_cases: [
    { id: "test-case", slug: "test-case", title: "Fixture", question: "Which evidence exists?", area: "test", contexts: ["research"], search_terms: [],
      intended_users: ["Test"], decision: "Inspect evidence", inputs: ["Public fixture"], output: "Scope", setting: "Synthetic", exclusions: [],
      clinical_scope: "No clinical evidence", evidence_gaps: ["No measurements"], citations: [{ source_id: "test-source", locator: "Scope" }], review, planned_work: [] },
    { id: "other-case", slug: "other-case", title: "Other", question: "Which other evidence exists?", area: "test", contexts: ["research"], search_terms: [],
      intended_users: ["Test"], decision: "Inspect evidence", inputs: ["Public fixture"], output: "Scope", setting: "Synthetic", exclusions: [],
      clinical_scope: "No clinical evidence", evidence_gaps: ["No measurements"], citations: [{ source_id: "test-source", locator: "Scope" }], review, planned_work: [] },
  ],
  mappings,
});

describe("a judgement that replaces an earlier one", () => {
  const refused = "Supersession requires a prior superseded revision of the same use case";

  it("names a superseded, earlier revision for the same use case", () => {
    expect(parseUseCaseInputs(inputsWith([superseded("old"), active("new", { supersedes_id: "old" })])).mappings).toHaveLength(2);
  });

  it("cannot name itself, a judgement that is not there, one still in force, another use case's or a later revision", () => {
    expect(() => parseUseCaseInputs(inputsWith([active("new", { supersedes_id: "new" })]))).toThrow("A mapping cannot supersede itself");
    expect(() => parseUseCaseInputs(inputsWith([active("new", { supersedes_id: "nowhere" })]))).toThrow(refused);
    expect(() => parseUseCaseInputs(inputsWith([active("old", { revision: 1 }), active("new", { supersedes_id: "old" })]))).toThrow(refused);
    expect(() => parseUseCaseInputs(inputsWith([superseded("old", { use_case_id: "other-case" }), active("new", { supersedes_id: "old" })]))).toThrow(refused);
    expect(() => parseUseCaseInputs(inputsWith([superseded("old", { revision: 2 }), active("new", { supersedes_id: "old" })]))).toThrow(refused);
  });
});

describe("a protocol anchor that names its methods", () => {
  const store = loadRecords() as unknown as CatalogueRecord[];
  const anchorId = "anchor-mrnabench-designed-mrl-v1-conventional-baseline";
  const mappingId = "use-case-mapping-utr-translation-baselines-designed-v1";
  const methodId = "somatic-20261009-method-mutect2";
  const naming = (methodIds: string[], records = store) =>
    records.map((r) => (r.id === anchorId ? { ...r, attributes: { ...r.attributes, method_ids: methodIds } } : r));
  const snapshotOf = (records: CatalogueRecord[]) =>
    ({ schema_version: "1.1", release_id: "2099-01-01-test", released_at: "2099-01-01T00:00:00Z", records: publicRecords(records as never), coverage: {} }) as never;
  const derived = (records: CatalogueRecord[]) => deriveUseCaseInputs({ records, published: publicRecords(records as never) as unknown as CatalogueRecord[] });
  const anchorOf = (inputs: UseCaseInputs) => inputs.mappings.find((m) => m.id === mappingId)!.conventional_baseline;

  it("is published with methods the store holds, and withheld when one is missing", () => {
    expect(anchorOf(derived(naming([methodId])))?.method_ids).toEqual([methodId]);
    expect(anchorOf(derived(naming([methodId, "no-such-method"])))).toBeUndefined();
  });

  it("is checked again when the release is built", () => {
    const records = naming([methodId]);
    const inputs = derived(records);
    const built = buildUseCaseArtifact(snapshotOf(records), inputs);
    expect(built.mappings.find((m) => m.id === mappingId)!.lifecycle).toBe("active");

    const renamed = structuredClone(inputs);
    anchorOf(renamed)!.method_ids = ["no-such-method"];
    expect(() => buildUseCaseArtifact(snapshotOf(records), renamed)).toThrow("Missing/wrong-kind public method record: no-such-method");

    const unchecked = records.map((r) => (r.id === methodId ? { ...r, status: "needs_review" } : r)) as CatalogueRecord[];
    // The review is recorded again over the changed store, so the judgement stays in force and
    // its anchor is held to the rules of an active one.
    const reviewedAgain = structuredClone(inputs);
    const judgement = reviewedAgain.mappings.find((m) => m.id === mappingId)!;
    judgement.evidence_sha256 = mappingEvidenceHash(snapshotOf(unchecked), reviewedAgain.use_cases.find((u) => u.id === judgement.use_case_id)!, judgement);
    expect(() => buildUseCaseArtifact(snapshotOf(unchecked), reviewedAgain)).toThrow(`Protocol anchor method is disputed or unchecked: ${methodId}`);
  });

  it("has pins only as a claim about a protocol", () => {
    const claim = store.find((r) => r.id === anchorId)!;
    const moved = { ...claim, links: claim.links.map((l) => (l.relation === "subject" ? { ...l, target_id: "use-case-cnv-detection-characterisation" } : l)) };
    expect(claimPins(new Map(store.map((r) => [r.id, r])), moved)).toBeUndefined();
  });
});
