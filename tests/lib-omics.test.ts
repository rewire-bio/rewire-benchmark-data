import { describe, expect, it } from "vitest";
import { compareResults, displayValue, originLabel, recordHref, recordRouteKinds, safeSourceUrl, type OmicsRecord } from "../lib/omics";

/** The display helpers the website shares, and the reasons compareResults gives that the
 * boundary tests in tests/omics-entity-boundaries.test.ts do not reach. */
const record = (id: string, kind: OmicsRecord["kind"], over: Partial<OmicsRecord> = {}): OmicsRecord => ({
  id,
  kind,
  name: id,
  description: "",
  status: "source_checked",
  facets: {},
  source_ids: [],
  links: [],
  attributes: {},
  ...over,
});

describe("record links", () => {
  it("builds a record's address from its kind and id", () => {
    expect(recordHref({ kind: "model", id: "model-one" })).toBe("/database/model/model-one/");
  });

  it("lists the kinds a record is reachable under: its own, then the legacy ones it names", () => {
    expect(recordRouteKinds(record("a", "configuration", { attributes: { legacy_kinds: ["model", "not-a-kind", "configuration", 7] } }))).toEqual(["configuration", "model"]);
    expect(recordRouteKinds(record("a", "configuration", { attributes: { legacy_kinds: "model" } }))).toEqual(["configuration"]);
    expect(recordRouteKinds(record("a", "configuration"))).toEqual(["configuration"]);
  });

  it("passes a web address through and nothing else", () => {
    expect(safeSourceUrl("https://example.org/a b")).toBe("https://example.org/a%20b");
    expect(safeSourceUrl("http://example.org")).toBe("http://example.org/");
    expect(safeSourceUrl("javascript:alert(1)")).toBeUndefined();
    expect(safeSourceUrl("not a url")).toBeUndefined();
    expect(safeSourceUrl(42)).toBeUndefined();
  });
});

describe("display values", () => {
  it("says so when a value is missing or empty", () => {
    for (const value of [null, undefined, ""]) expect(displayValue(value)).toBe("Not reported");
    expect(displayValue([])).toBe("None recorded");
    expect(displayValue({})).toBe("None recorded");
  });

  it("joins lists and objects, with underscores in keys read as spaces", () => {
    expect(displayValue(["a", 2, null])).toBe("a; 2; Not reported");
    expect(displayValue({ train_split: "chr1", folds: [1, 2] })).toBe("train split: chr1; folds: 1; 2");
    expect(displayValue(0)).toBe("0");
    expect(displayValue(false)).toBe("false");
  });

  it("tidies catalogue text unless the value is wanted verbatim", () => {
    expect(displayValue("{}")).toBe("None recorded");
    expect(displayValue("{}", true)).toBe("{}");
    expect(displayValue(["{}"], true)).toBe("{}");
    expect(displayValue({ conditions: "{}" }, true)).toBe("conditions: {}");
  });

  it("names where an evaluation came from", () => {
    expect(originLabel("author_reported")).toBe("Author-reported evaluation");
    expect(originLabel("benchmark_reported")).toBe("Benchmark-reported evaluation, scorer not stated");
    expect(originLabel("independent_paper")).toBe("Independent external evaluation");
    expect(originLabel("paper_compilation")).toBe("Result quoted from another source");
    expect(originLabel("rewire_run")).toBe("Rewire evaluation");
    expect(originLabel(undefined)).toBe("Evaluation origin not reported");
    expect(originLabel("toString")).toBe("Evaluation origin not reported");
  });
});

describe("compareResults", () => {
  const comparison = { protocol_id: "p", dataset_version: "1", split: "test", population: "all", inputs: ["dna"], adaptation: "none", metric_implementation: "sklearn", aggregation: "mean", budget: { gpu_hours: "1" } };
  const dataset = record("dataset-one", "dataset");
  const evaluation = (id: string, over: Partial<OmicsRecord> = {}) =>
    record(id, "evaluation", { links: [{ relation: "data", target_id: "dataset-one" }], attributes: { origin: "author_reported", comparison }, ...over });
  const result = (id: string, evaluationId: string, over: Partial<OmicsRecord> = {}) =>
    record(id, "result", { links: [{ relation: "evaluation", target_id: evaluationId }], attributes: { metric: "auroc", unit: "fraction", metric_direction: "higher" }, ...over });
  const compare = (results: OmicsRecord[], others: OmicsRecord[]) => compareResults(results, [...results, ...others]);

  it("accepts two results reported the same way on the same data", () => {
    expect(compare([result("r1", "e1"), result("r2", "e2")], [evaluation("e1"), evaluation("e2"), dataset])).toEqual({ compatible: true, reasons: [] });
  });

  it("does not compare two results on one whole resource whose version and split nobody printed", () => {
    const whole = { ...dataset, attributes: { whole_resource: true, printed_names: ["One"] } };
    const bare = (id: string) => evaluation(id, { attributes: { origin: "author_reported", comparison: { ...comparison, dataset_version: null, split: null } } });
    const got = compare([result("r1", "e1"), result("r2", "e2")], [bare("e1"), bare("e2"), whole]);
    expect(got.compatible).toBe(false);
    expect(got.reasons).toEqual(["dataset version is not fully reported.", "split is not fully reported."]);
  });

  it("asks for two results, and refuses the same one twice", () => {
    expect(compare([result("r1", "e1")], [evaluation("e1"), dataset]).reasons).toEqual(["Choose at least two results."]);
    const same = result("r1", "e1");
    expect(compareResults([same, same], [same, evaluation("e1"), dataset]).reasons).toEqual(["The same result cannot supply independent evidence twice."]);
  });

  it("refuses results that are not current, and ones whose evaluation is missing", () => {
    const reasons = compare([result("r1", "e1", { status: "draft" }), result("r2", "gone")], [evaluation("e1"), dataset]).reasons;
    expect(reasons).toContain("Only current, source-checked or reproduced results can be compared.");
    expect(reasons).toContain("An evaluation record is missing.");
    expect(reasons).toContain("Dataset identity is not fully linked.");
    expect(compare([record("r1", "model"), result("r2", "e2")], [evaluation("e2"), dataset]).reasons).toContain("Only current, source-checked or reproduced results can be compared.");
  });

  it("refuses a disputed evaluation, a disputed dataset and a quoted result", () => {
    expect(compare([result("r1", "e1"), result("r2", "e2")], [evaluation("e1", { status: "disputed" }), evaluation("e2"), dataset]).reasons).toEqual(["An evaluation is disputed, superseded or excluded."]);
    expect(compare([result("r1", "e1"), result("r2", "e2")], [evaluation("e1"), evaluation("e2"), { ...dataset, status: "disputed" }]).reasons).toEqual(["A linked assessment or dataset is disputed, superseded or excluded."]);
    const quoted = evaluation("e1", { attributes: { origin: "paper_compilation", comparison } });
    expect(compare([result("r1", "e1"), result("r2", "e2")], [quoted, evaluation("e2"), dataset]).reasons).toEqual(["A quoted result is not independent evidence; consult its original evaluation."]);
    const copied = evaluation("e1", { links: [{ relation: "data", target_id: "dataset-one" }, { relation: "original_evaluation", target_id: "e0" }] });
    expect(compare([result("r1", "e1"), result("r2", "e2")], [copied, evaluation("e2"), dataset]).reasons).toEqual(["A quoted result is not independent evidence; consult its original evaluation."]);
  });

  it("refuses different datasets, and a data link that is not to a dataset", () => {
    const other = evaluation("e2", { links: [{ relation: "data", target_id: "dataset-two" }] });
    expect(compare([result("r1", "e1"), result("r2", "e2")], [evaluation("e1"), other, dataset, record("dataset-two", "dataset")]).reasons).toEqual(["Evaluations use different datasets."]);
    const wrong = evaluation("e2", { links: [{ relation: "data", target_id: "model-one" }] });
    expect(compare([result("r1", "e1"), result("r2", "e2")], [evaluation("e1"), wrong, dataset, record("model-one", "model")]).reasons).toEqual(["Dataset identity is not fully linked."]);
    const unlinked = evaluation("e2", { links: [{ relation: "data", target_id: "nowhere" }] });
    expect(compare([result("r1", "e1"), result("r2", "e2")], [evaluation("e1"), unlinked, dataset]).reasons).toEqual(["Dataset identity is not fully linked."]);
  });

  it("names each result field and comparison field that is missing or differs", () => {
    const unreported = ["unknown", " Not Reported ", "", null, [], ["a", "unreported"], {}, { a: "unavailable" }];
    for (const value of unreported)
      expect(compare([result("r1", "e1", { attributes: { metric: value, unit: "fraction", metric_direction: "higher" } }), result("r2", "e2")], [evaluation("e1"), evaluation("e2"), dataset]).reasons).toEqual(["Result metric is not fully reported."]);
    expect(compare([result("r1", "e1", { attributes: { metric: "auroc", unit: "fraction", metric_direction: "lower" } }), result("r2", "e2")], [evaluation("e1"), evaluation("e2"), dataset]).reasons).toEqual(["Results use different metric direction values."]);
    const numbered = (unit: unknown) => result("r1", "e1", { attributes: { metric: "auroc", unit, metric_direction: "higher" } });
    expect(compare([numbered(1), { ...numbered(1), id: "r2" }], [evaluation("e1"), dataset]).compatible).toBe(true);
    expect(compare([numbered({ scale: "fraction" }), { ...numbered({ scale: "fraction" }), id: "r2" }], [evaluation("e1"), dataset]).compatible).toBe(true);
    const differs = evaluation("e2", { attributes: { origin: "author_reported", comparison: { ...comparison, split: "validation", budget: { gpu_hours: "2" }, inputs: ["rna"] } } });
    expect(compare([result("r1", "e1"), result("r2", "e2")], [evaluation("e1"), differs, dataset]).reasons).toEqual(["split differs between evaluations.", "inputs differs between evaluations.", "budget differs between evaluations."]);
    const bare = evaluation("e2", { attributes: { origin: "author_reported" } });
    expect(compare([result("r1", "e1"), result("r2", "e2")], [evaluation("e1"), bare, dataset]).reasons).toContain("dataset version is not fully reported.");
  });
});
