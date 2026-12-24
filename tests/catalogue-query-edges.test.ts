import { describe, expect, it } from "vitest";
import { compareResults, createCatalogueQuery, paginate, resultPage, type CatalogueRecord, type ResultRow } from "../shared/omics/catalogue-query";

/** The catalogue query on rows and records written here: a cursor that cannot be read, result
 * rows missing their evaluation, attribute values that are lists or objects, and a link whose
 * target the release does not carry. */
const record = (id: string, kind: string, extra: Partial<CatalogueRecord> = {}): CatalogueRecord =>
  ({
    id, kind, name: id, description: "Written in the test", status: "source_checked", facets: {}, source_ids: [], links: [], attributes: {}, ...extra,
  }) as CatalogueRecord;
const row = (id: string, attributes: Record<string, unknown>, extra: Partial<ResultRow> = {}): ResultRow =>
  ({
    result: record(id, "result", { attributes: { numeric_value: "0.5", unit: "fraction", metric_direction: "higher", ...attributes } }),
    evaluation: record(`evaluation-of-${id}`, "evaluation"),
    models: [], benchmarks: [], methods: [], configurations: [], pipelines: [], services: [], tasks: [], protocols: [], evaluators: [],
    datasets: [record("dataset-a", "dataset")], dataset_subsets: [], sources: [], origin: "paper", review_status: "reviewed",
    ...extra,
  }) as ResultRow;
const comparing = (rows: ResultRow[]) => compareResults("release", rows.map((r) => r.result.id), (id) => rows.find((r) => r.result.id === id), new Set()).reasons;

describe("a page cursor", () => {
  it("is refused when it cannot be read", () => {
    expect(() => paginate("release", ["a", "b"], { cursor: "%7Bnot json" }, "key", (item) => item)).toThrow("Invalid catalogue cursor");
    expect(() => paginate("release", ["a", "b"], { cursor: "%E0%A4%A" }, "key", (item) => item)).toThrow("Invalid catalogue cursor");
  });
});

describe("a results page", () => {
  it("lists no configuration for a row without an evaluation", () => {
    const page = resultPage("release", [row("r1", { metric: "accuracy" }, { evaluation: null }), row("r2", { metric: "accuracy" })], {} as never);
    expect(page.facets.configurations).toEqual([{ id: expect.any(String), name: "evaluation-of-r2" }]);
  });
});

describe("comparing results", () => {
  it("reads a list or an object as reported only when every part of it is", () => {
    const notReported = "metric is not fully reported.";
    expect(comparing([row("r1", { metric: ["accuracy", "top-1"] }), row("r2", { metric: ["accuracy", "top-1"] })])).not.toContain(notReported);
    expect(comparing([row("r1", { metric: [] }), row("r2", { metric: ["accuracy"] })])).toContain(notReported);
    expect(comparing([row("r1", { metric: ["accuracy", "unknown"] }), row("r2", { metric: ["accuracy"] })])).toContain(notReported);
    expect(comparing([row("r1", { metric: { name: "accuracy", k: 1 } }), row("r2", { metric: { name: "accuracy", k: 1 } })])).not.toContain(notReported);
    expect(comparing([row("r1", { metric: {} }), row("r2", { metric: { name: "accuracy" } })])).toContain(notReported);
    expect(comparing([row("r1", { metric: { name: " " } }), row("r2", { metric: { name: "accuracy" } })])).toContain(notReported);
    expect(comparing([row("r1", { metric: 5 }), row("r2", { metric: 5 })])).not.toContain(notReported);
  });

  it("refuses a result that has not been checked against its source", () => {
    const unchecked = row("r1", { metric: "accuracy" });
    unchecked.result.status = "needs_review" as never;
    expect(comparing([unchecked, row("r2", { metric: "accuracy" })])).toContain("Only current, source-checked or reproduced results can be compared.");
  });
});

describe("a record's links", () => {
  it("leave out a target the release does not carry", () => {
    const source = record("source-a", "source", { attributes: { url: "https://example.org/a", retrieved_at: "2026-09-25T00:00:00Z", version: "1" } });
    const protocol = record("protocol-a", "protocol", {
      source_ids: ["source-a"],
      links: [{ relation: "data", target_id: "dataset-gone" }, { relation: "source", target_id: "source-a" }] as never,
    });
    const query = createCatalogueQuery({ schema_version: "1.1", release_id: "2026-09-25-000000000000", released_at: "2026-09-25T00:00:00Z", coverage: {}, records: [source, protocol] });
    expect(query.get({ id: "protocol-a" })!.direct.map((link) => link.record.id)).toEqual(["source-a"]);
  });
});
