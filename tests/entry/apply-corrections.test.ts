import fs from "node:fs";
import path from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { applyCorrection, type Correction } from "../../scripts/omics/apply-corrections";
import { folderWith, runScript } from "../helpers/run-script";

/** The store is one temporary record file, and the provenance writer is stood in, so these tests
 * cover the correction rules and the command around them. */
const m = vi.hoisted(() => ({ files: [] as string[], recorded: [] as unknown[][] }));
vi.mock("../../scripts/omics/records", () => ({
  recordFiles: () => m.files,
  recordChanges: (...args: unknown[]) => void m.recorded.push(args),
}));

const script = path.resolve("scripts/omics/apply-corrections.ts");
const header = "record_id,field,old_value,new_value,evidence\n";
const row = (field: string, old_value: string, new_value: string, record_id = "result-a"): Correction => ({ record_id, field, old_value, new_value, evidence: "page 3" });
const record = () => ({
  id: "result-a",
  description: "Old words",
  facets: { modality: ["dna", "rna"] } as Record<string, string[]>,
  attributes: { metric: "auroc", unit: "fraction", review: { note: "first" }, tags: ["a"] } as Record<string, unknown>,
});

describe("applyCorrection", () => {
  it("replaces a description, and refuses a stale or empty one", () => {
    const target = record();
    applyCorrection(target, row("description", "Old words", "New words"));
    expect(target.description).toBe("New words");
    expect(() => applyCorrection(target, row("description", "Old words", "Newer"))).toThrow('result-a description: is "New words", the table expects "Old words"');
    expect(() => applyCorrection(target, row("description", "New words", " "))).toThrow("a description cannot be removed");
    expect(() => applyCorrection({ id: "result-a", facets: {}, attributes: {} }, row("description", "x", "y"))).toThrow('is "", the table expects "x"');
  });

  it("replaces, adds and removes a facet value", () => {
    const target = record();
    applyCorrection(target, row("facets.modality", "dna", "protein"));
    expect(target.facets.modality).toEqual(["protein", "rna"]);
    applyCorrection(target, row("facets.modality", "", "rna"));
    applyCorrection(target, row("facets.task", "", "variant-effect"));
    expect(target.facets).toEqual({ modality: ["protein", "rna"], task: ["variant-effect"] });
    applyCorrection(target, row("facets.task", "variant-effect", ""));
    expect(target.facets.task).toBeUndefined();
    expect(() => applyCorrection(target, row("facets.modality", "dna", "x"))).toThrow('has no value "dna"');
  });

  it("replaces, adds and removes an attribute, one level down as well", () => {
    const target = record();
    applyCorrection(target, row("attributes.metric", "auroc", "auprc"));
    applyCorrection(target, row("attributes.review.note", "first", "second"));
    applyCorrection(target, row("attributes.split", "", "test"));
    applyCorrection(target, row("attributes.unit", "fraction", ""));
    expect(target.attributes).toEqual({ metric: "auprc", review: { note: "second" }, split: "test", tags: ["a"] });
  });

  it("adds, replaces and removes a value of a list attribute", () => {
    const target = record();
    applyCorrection(target, row("attributes.tags[]", "", "b"));
    applyCorrection(target, row("attributes.printed_names[]", "", "MSP"));
    expect(target.attributes.tags).toEqual(["a", "b"]);
    expect(target.attributes.printed_names).toEqual(["MSP"]);
    applyCorrection(target, row("attributes.tags[]", "a", "c"));
    applyCorrection(target, row("attributes.printed_names[]", "MSP", ""));
    expect(target.attributes.tags).toEqual(["c", "b"]);
    expect(target.attributes.printed_names).toBeUndefined();
    expect(() => applyCorrection(target, row("attributes.tags[]", "", "b"))).toThrow('already has "b"');
    expect(() => applyCorrection(target, row("attributes.tags[]", "x", "y"))).toThrow('has no value "x"');
    expect(() => applyCorrection(target, row("attributes.tags[]", "", ""))).toThrow("names no value");
    expect(() => applyCorrection(target, row("attributes.metric[]", "", "b"))).toThrow("is not a list of texts");
    expect(() => applyCorrection(target, row("attributes.review[]", "", "b"))).toThrow("is not a list of texts");
  });

  it("refuses a field it cannot correct and a value that is not what the table expects", () => {
    const target = record();
    expect(() => applyCorrection(target, row("name", "a", "b"))).toThrow("result-a name: unsupported field");
    expect(() => applyCorrection(target, row("attributes", "a", "b"))).toThrow("unsupported field");
    expect(() => applyCorrection(target, row("attributes.a.b.c", "a", "b"))).toThrow("unsupported field");
    expect(() => applyCorrection(target, row("facets.a.b", "a", "b"))).toThrow("unsupported field");
    expect(() => applyCorrection(target, row("attributes.missing.note", "", "b"))).toThrow("has no missing object");
    expect(() => applyCorrection(target, row("attributes.tags.note", "", "b"))).toThrow("has no tags object");
    expect(() => applyCorrection(target, row("attributes.review", "", "b"))).toThrow("is not a scalar value");
    expect(() => applyCorrection(target, row("attributes.metric", "accuracy", "b"))).toThrow('is "auroc", the table expects "accuracy"');
  });
});

describe("npm run records:correct", () => {
  const result = (id: string, metric: string, qualifier?: string) => ({ id, facets: {}, attributes: { metric, unit: "fraction", ...(qualifier ? { metric_qualifier: qualifier } : {}) } });
  const panel = { id: "use-case", facets: {}, attributes: { comparison_panels: [{ id: "main", result_ids: ["result-a", "result-b"], metric: "auroc", unit: "fraction", metric_qualifier: "macro" }] } };
  const lines = (records: object[]) => records.map((item) => JSON.stringify(item) + "\n").join("");
  let cwd: string;
  const store = (name: string) => fs.readFileSync(path.join(cwd, name), "utf8").trim().split("\n").map((line) => JSON.parse(line));

  beforeEach(() => {
    cwd = folderWith({
      "results.jsonl": lines([result("result-a", "auroc", "macro"), result("result-b", "auroc", "macro")]),
      "use-cases.jsonl": lines([panel]),
      "other.jsonl": lines([{ id: "model-a", facets: {}, attributes: { comparison_panels: "none" } }]),
      "review.md": "Reviewed.\n",
    });
    m.files = ["results.jsonl", "use-cases.jsonl", "other.jsonl"].map((name) => path.join(cwd, name));
    m.recorded = [];
  });
  const correct = (table: string) => {
    fs.writeFileSync(path.join(cwd, "table.csv"), header + table);
    return runScript(script, { cwd, args: ["table.csv", "review.md"] });
  };

  it("applies the table, keeps a curated panel in step and records what changed", async () => {
    const untouched = fs.statSync(path.join(cwd, "other.jsonl")).mtimeMs;
    const run = await correct("result-a,attributes.metric,auroc,auprc,page 3\nresult-b,attributes.metric,auroc,auprc,page 3\nresult-a,attributes.metric_qualifier,macro,,page 3\nresult-b,attributes.metric_qualifier,macro,,page 3\n");
    expect(run.out).toBe("Applied 4 corrections to 3 records.");
    expect(store("results.jsonl").map((item) => item.attributes)).toEqual([{ metric: "auprc", unit: "fraction" }, { metric: "auprc", unit: "fraction" }]);
    expect(store("use-cases.jsonl")[0].attributes.comparison_panels[0]).toEqual({ id: "main", result_ids: ["result-a", "result-b"], metric: "auprc", unit: "fraction" });
    expect(fs.statSync(path.join(cwd, "other.jsonl")).mtimeMs).toBe(untouched);
    expect(m.recorded).toEqual([[["result-a", "result-b", "use-case"], "table.csv", "review.md"]]);
  });

  it("leaves a panel alone when its results still agree with it", async () => {
    const run = await correct("result-a,attributes.split,,test,page 3\n");
    expect(run.out).toBe("Applied 1 corrections to 1 records.");
    expect(store("use-cases.jsonl")[0]).toEqual(panel);
    expect(m.recorded).toEqual([[["result-a"], "table.csv", "review.md"]]);
  });

  it("writes nothing when a row is refused", async () => {
    const before = fs.readFileSync(path.join(cwd, "results.jsonl"), "utf8");
    expect(String((await correct("result-a,attributes.metric,auroc,auprc,page 3\n")).error)).toContain("use-case: panel main would mix metrics, units or qualifiers");
    expect(String((await correct("result-z,attributes.metric,auroc,auprc,page 3\n")).error)).toContain("Unknown record result-z");
    expect(String((await correct("result-a,attributes.metric,auroc,auprc, \n")).error)).toContain("result-a attributes.metric: no evidence");
    expect(String((await correct("result-a,attributes.metric,accuracy,auprc,page 3\n")).error)).toContain('the table expects "accuracy"');
    expect(fs.readFileSync(path.join(cwd, "results.jsonl"), "utf8")).toBe(before);
    expect(m.recorded).toEqual([]);
  });

  it("refuses a panel that names a result the store does not hold", async () => {
    fs.writeFileSync(path.join(cwd, "use-cases.jsonl"), lines([{ ...panel, attributes: { comparison_panels: [{ id: "main", result_ids: ["result-gone"] }] } }]));
    expect(String((await correct("result-a,attributes.split,,test,page 3\n")).error)).toContain("use-case: panel main would mix metrics, units or qualifiers");
  });

  it("prints its usage without a table and a review that exist", async () => {
    for (const args of [[], ["table.csv"], ["missing.csv", "review.md"], ["review.md", "missing.md"]]) {
      const run = await runScript(script, { cwd, args });
      expect(run.err).toBe("Usage: npm run records:correct -- <table.csv> <review.md>  (both must exist)");
      expect(run.code).toBe(1);
    }
  });
});
