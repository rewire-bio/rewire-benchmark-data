import { describe, it, expect } from "vitest";
import { recordSchema as websiteRecord, validateRecords } from "../scripts/omics/schema";
import { recordSchema as serviceRecord, validateSnapshot } from "../shared/omics/validation";
import { relationAllows, relations as catalogueRelations } from "../shared/omics/relations";
import { recordsById } from "./helpers/records";

const source = recordsById.get("rewire-dataset-proteingym-amfr-random-v13")!;
describe("website and API relationship contract", () => {
  it("lets a part belong to a whole of its own group only", () => {
    // rule R9: a subset to its dataset, a protocol to its benchmark, never across
    expect(relationAllows("part_of", "dataset_subset", "dataset")).toBe(true);
    expect(relationAllows("part_of", "dataset_subset", "dataset_subset")).toBe(true);
    expect(relationAllows("part_of", "protocol", "benchmark")).toBe(true);
    expect(relationAllows("part_of", "protocol", "dataset")).toBe(false);
    expect(relationAllows("part_of", "dataset", "benchmark")).toBe(false);
    expect(relationAllows("part_of", "model", "dataset")).toBe(false);
  });
  it("accepts the same relation vocabulary and rejects unknown relations", () => {
    for (const relation of [...catalogueRelations, "unknown_relation"]) {
      const record = { ...source, links: [{ relation, target_id: "other-dataset" }] };
      expect(websiteRecord.safeParse(record).success).toBe(serviceRecord.safeParse(record).success);
      expect(websiteRecord.safeParse(record).success).toBe(relation !== "unknown_relation");
    }
  });
  it("enforces the same endpoint and self-link constraints", () => {
    for (const [kind, targetKind, self] of [["dataset_subset", "dataset", false], ["method", "dataset", false], ["dataset", "method", false], ["dataset", "dataset", true]] as const) {
      const records = [{ ...source, source_ids: [], kind, id: "one", links: [{ relation: "same_data_as", target_id: self ? "one" : "two" }] }, { ...source, source_ids: [], kind: targetKind, id: "two", links: [] }];
      const snapshot = { schema_version: "1.1", release_id: "test", released_at: "2026-09-22T00:00:00Z", coverage: {}, records };
      const valid = kind === "dataset_subset";
      if (valid) { expect(() => validateRecords(records)).not.toThrow(); expect(() => validateSnapshot(snapshot)).not.toThrow(); }
      else { expect(() => validateRecords(records)).toThrow(/dataset reuse/); expect(() => validateSnapshot(snapshot)).toThrow(/dataset reuse/); }
    }
  });
});
