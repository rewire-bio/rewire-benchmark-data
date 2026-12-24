import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import { layerOf, readGrid } from "../shared/archive/layers/index";
import { buildDecider } from "../shared/omics/extract/decide";
import { gridCandidates } from "../shared/omics/extract/grid-pass";
import { sheetCandidates } from "../shared/omics/extract/sheet-pass";
import { indexLayer } from "../shared/omics/spans/offsets";

/** The deterministic passes on tables written here: blank rows and unlabelled rows in a sheet
 * with two label columns, and a table whose markup marks no heading or a blank one. */
describe("a sheet with two label columns", () => {
  const layer = [
    "\f# sheet\t1\tGrouped\tA1:D8",
    "Table S6 Scores across datasets",
    "Metric\tDataset\tModelA\tModelB",
    "ASW\tDS1\t0.81\t0.75",
    "\tDS2\t0.79\t0.72",
    "\t\t0.61\t0.62",
    "\t\t\t",
    "\tDS3\t0.51\t0.52",
    "",
  ].join("\n");
  const index = indexLayer(layer, createHash("sha256").update(layer).digest("hex"), "ooxml-sheet-tsv@1");
  const { candidates } = sheetCandidates({
    decider: buildDecider([{ id: "model-a", kind: "model", name: "ModelA" }, { id: "model-b", kind: "model", name: "ModelB" }]),
    sourceId: "fixture-source",
    index,
    sanity: "pass",
  });
  const labelAt = (row: number) => candidates.find((candidate) => candidate.position.row === row && candidate.position.column === 3);

  it("carries the first label down to a row that prints only the second", () => {
    expect(labelAt(4)).toMatchObject({ row_label: "ASW", printed_value: "0.79" });
    expect(labelAt(4)!.row_label_span?.exact).toBe("ASW");
  });

  it("gives no label to a row that prints neither, and stops carrying a label at a blank row", () => {
    expect(labelAt(5)).toMatchObject({ row_label: "", row_label_span: null, printed_value: "0.61" });
    expect(labelAt(6)).toBeUndefined();
    expect(labelAt(7)).toMatchObject({ row_label: "", row_label_span: null, printed_value: "0.51" });
  });
});

describe("a table whose headings the markup does not give", () => {
  function candidatesOf(page: string) {
    const tree = layerOf(Buffer.from(page, "utf8"), { mediaType: "text/html" });
    if (!tree.layer || !tree.grid) throw new Error("the fixture produced no text layer or no grid");
    const index = indexLayer(tree.layer.bytes.toString("utf8"), tree.layer.output_sha256, tree.layer.normaliser);
    return gridCandidates({ decider: buildDecider([]), sourceId: "fixture-source", index, grid: readGrid(tree.grid.bytes.toString("utf8")), gridLayerSha256: tree.grid.output_sha256, sanity: "pass" }).candidates;
  }
  const table = (rows: string) => `<!doctype html><html><body><p>Results.</p><table><caption>Table 3. Cost of one run.</caption>${rows}</table></body></html>`;

  it("leaves the metric undecided over a column with a blank heading, and gives that heading no span", () => {
    const found = candidatesOf(table("<thead><tr><th>Model</th><th>AUROC</th><th></th></tr></thead><tbody><tr><td>Alpha-1</td><td>0.812</td><td>0.44</td></tr></tbody>"));
    const blank = found.find((candidate) => candidate.printed_value === "0.44")!;
    expect(blank.column_header_span).toBeNull();
    expect(blank.metric.decided).toBeNull();
    expect(blank.undecided.find((open) => open.field === "metric")?.reason).toBe("header_blank");
    expect(found.find((candidate) => candidate.printed_value === "0.812")!.column_header_span?.exact).toBe("AUROC");
  });

  it("decides the metric and leaves its direction open where the vocabulary declares none", () => {
    const found = candidatesOf(table("<thead><tr><th>Model</th><th>Cohen's d</th></tr></thead><tbody><tr><td>Alpha-1</td><td>0.8</td></tr></tbody>"));
    expect(found[0].metric.decided).toBe("cohens-d");
    const open = found[0].undecided.find((entry) => entry.field === "direction")!;
    expect(open.reason).toBe("no_concept_matched");
    expect(open.decide).toBe("whether a higher or a lower cohens-d is better, which data/vocab/metric.ttl does not declare for that concept");
  });

  it("reads a heading row the markup wrote as ordinary cells, and says the heading was inferred", () => {
    const found = candidatesOf(table("<tr><td>Model</td><td>AUROC</td><td>Runtime</td></tr><tr><td>Alpha-1</td><td>0.812</td><td>45 min</td></tr><tr><td>Beta-2</td><td>0.790</td><td>50 min</td></tr>"));
    expect(new Set(found.map((candidate) => candidate.header_source))).toEqual(new Set(["inferred"]));
    // A unit after the number is read only under a resource metric.
    expect(found.filter((candidate) => candidate.column_header[0] === "Runtime").map((candidate) => candidate.numeric_value)).toEqual(["45", "50"]);
  });

  it("has no heading to read where every row is numbers, and leaves each metric to be decided", () => {
    const found = candidatesOf(table("<tr><td>0.1</td><td>0.2</td></tr><tr><td>0.3</td><td>0.4</td></tr>"));
    expect(found.length).toBeGreaterThan(0);
    for (const candidate of found) {
      expect(candidate.header_source).toBe("none");
      expect(candidate.undecided.find((open) => open.field === "metric")?.reason).toBe("no_header_marked");
    }
  });
});
