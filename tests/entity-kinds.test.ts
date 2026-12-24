import { describe, expect, it } from "vitest";
import { entityKindLabel, entityKinds, isBenchmarkSubject, isDatasetSubject, isModelSubject, recordRouteKinds, validateDatasetReuseLink } from "../shared/omics/entity-kinds";

describe("entity kinds", () => {
  it("has a label for every kind, and gives an unknown kind back as written", () => {
    for (const kind of entityKinds) expect(entityKindLabel(kind), kind).not.toBe(kind);
    expect(entityKindLabel("service")).toBe("Hosted service");
    expect(entityKindLabel("claim")).toBe("Evidence claim");
    expect(entityKindLabel("leaderboard")).toBe("leaderboard");
  });

  it("sorts kinds into what is evaluated, what it is assessed on and the data used", () => {
    expect([isModelSubject("configuration"), isModelSubject("dataset")]).toEqual([true, false]);
    expect([isBenchmarkSubject("protocol"), isBenchmarkSubject("model")]).toEqual([true, false]);
    expect([isDatasetSubject("dataset_subset"), isDatasetSubject("task")]).toEqual([true, false]);
  });

  it("routes a record under its kind and any earlier kind it was published as", () => {
    expect(recordRouteKinds({ kind: "method", attributes: {} })).toEqual(["method"]);
    expect(recordRouteKinds({ kind: "method", attributes: { legacy_kinds: ["model", "method", "leaderboard", 7] } })).toEqual(["method", "model"]);
    expect(recordRouteKinds({ kind: "task", attributes: { legacy_kinds: "benchmark" } })).toEqual(["task"]);
  });

  it("allows a data reuse link only between two different data records", () => {
    const dataset = { id: "dataset-a", kind: "dataset" };
    const subset = { id: "subset-a", kind: "dataset_subset" };
    const reuse = { relation: "same_data_as" };
    expect(() => validateDatasetReuseLink(dataset, reuse, subset)).not.toThrow();
    expect(() => validateDatasetReuseLink(dataset, { relation: "uses_data" }, { id: "model-a", kind: "model" })).not.toThrow();
    expect(() => validateDatasetReuseLink(dataset, reuse, dataset)).toThrow("Invalid dataset reuse relationship on dataset-a");
    expect(() => validateDatasetReuseLink(dataset, reuse, { id: "model-a", kind: "model" })).toThrow("Invalid dataset reuse relationship");
    expect(() => validateDatasetReuseLink({ id: "model-a", kind: "model" }, reuse, dataset)).toThrow("Invalid dataset reuse relationship on model-a");
  });
});
