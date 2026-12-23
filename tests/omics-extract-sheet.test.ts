/** The deterministic sheet pass, over a layer written in the normaliser's own format.
 *
 * The proposition worth a test of its own is the off by one. A block opens with a header line
 * that is not a sheet row, so sheet row R is the layer line at the block's header line plus R,
 * and the second sheet of a workbook starts over at row 1. A pass that counted layer lines
 * would put a span on a number from the row above, or from the previous sheet, and the span
 * would still hold a number: it would print a plausible wrong value rather than refuse, which
 * is the worst thing a reader of this layer can do.
 */
import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { createHash } from "node:crypto";
import { blockMarker } from "../shared/archive/layers/office/sheet";
import { indexLayer } from "../shared/omics/spans/offsets";
import { sliceSpan } from "../shared/omics/layers/index";
import { buildDecider, decideCell } from "../shared/omics/extract/decide";
import { RESOURCE_METRICS, resolveMetricHeading, SCIB_CONTEXT_METRICS } from "../shared/omics/extract/labels";
import { readCellValue } from "../shared/omics/extract/value";
import { sheetCandidates } from "../shared/omics/extract/sheet-pass";

const layer =
  `${blockMarker}1\tScores\tA1:C3\n` +
  "Model\tAUROC\tNotes\n" +
  "Alpha-1\t0.812\ttuned\n" +
  "Beta-2\t0.7905\t\n" +
  `${blockMarker}2\tCounts\tA1:B2\n` +
  "Model\tn\n" +
  "Alpha-1\t1200\n";

function run() {
  const index = indexLayer(layer, createHash("sha256").update(layer).digest("hex"), "ooxml-sheet-tsv@1");
  return { index, ...sheetCandidates({ decider: buildDecider([]), sourceId: "fixture-source", index, sanity: "pass" }) };
}

describe("the deterministic sheet pass", () => {
  it("numbers rows the way the spreadsheet numbers them, in every block", () => {
    const { candidates } = run();
    const references = candidates.map((candidate) => `${candidate.anchor.label} ${candidate.source_locator.split(",")[1].trim()}`);
    expect(references).toEqual(["Scores cell B2", "Scores cell B3", "Counts cell B2"]);
    // Row 2 of the second sheet is a different line of the layer from row 2 of the first, and
    // both are row 2.
    expect(candidates.map((candidate) => candidate.position.row)).toEqual([2, 3, 2]);
  });

  it("puts every candidate on a span that prints its own value", () => {
    const { index, candidates } = run();
    for (const candidate of candidates) {
      const slice = sliceSpan(index.text, candidate.span.start, candidate.span.end);
      expect(slice.exact).toBe(candidate.printed_value);
      expect(slice.byte_start).toBe(candidate.span.byte_start);
    }
    expect(candidates.map((candidate) => candidate.printed_value)).toEqual(["0.812", "0.7905", "1200"]);
  });

  it("takes the heading from row 1 and the row label from column A", () => {
    const { candidates } = run();
    expect(candidates[0].column_header).toEqual(["AUROC"]);
    expect(candidates[0].row_label).toBe("Alpha-1");
    expect(candidates[0].header_source).toBe("first_row");
    expect(candidates[0].metric.decided).toBe("auroc");
    // The word in the Notes column is not a number, so it is no candidate.
    expect(candidates.some((candidate) => candidate.printed_value === "tuned")).toBe(false);
  });

  it("skips leading title rows, carries merged stub labels, and resolves compound headers", () => {
    const layer = [
      "\f# sheet\t1\tGrouped\tA1:F4",
      "Table S6 Scores across datasets",
      "Metric\tDataset\tModelA\t\tModelB\t",
      "ASW\tDS1\t0.81\t0.81 (0.78 - 0.84)\t0.75\t",
      "\tDS2\t0.79\t\t0.72\t",
      "\f# sheet\t2\tCompound\tA1:F2",
      "tool\tBRCA1_FN\tBRCA1_positive_LR\tSpeed (reads/sec)\trank_MEAN_BA\tPositive predictive value",
      "ToolA\t12\t4.54\t1424\t1\t0.91",
      "",
    ].join("\n");
    const index = indexLayer(layer, createHash("sha256").update(layer).digest("hex"), "ooxml-sheet-tsv@1");
    const { candidates } = sheetCandidates({
      decider: buildDecider([
        { id: "model-a", kind: "model", name: "ModelA" },
        { id: "model-b", kind: "model", name: "ModelB" },
      ]),
      sourceId: "fixture-source",
      index,
      sanity: "pass",
    });

    const grouped = candidates.filter((c) => c.anchor.label === "Grouped");
    expect(grouped[0].header_source).toBe("inferred");
    expect(grouped[0].header_rule).toBe("leading_title_skip@1");
    expect(grouped[0].anchor.caption).toBe("Table S6 Scores across datasets");
    expect(grouped[0].column_header).toEqual(["ModelA"]);
    const ds2 = grouped.find((c) => c.position.row === 4 && c.position.column === 3)!;
    expect(ds2.row_label).toBe("ASW");
    expect(ds2.row_label_span?.exact).toBe("ASW");
    // Bare ASW is ambiguous between cell-type and batch ASW unless disambiguated.
    expect(ds2.metric.decided).toBeNull();
    expect(ds2.undecided.find((u) => u.field === "metric")?.reason).toBe("concept_ambiguous");

    const compound = candidates.filter((c) => c.anchor.label === "Compound");
    const metricByCol = new Map(compound.map((c) => [c.column_header[0], c.metric.decided]));
    expect(metricByCol.get("BRCA1_FN")).toBe("false-negative-count");
    expect(metricByCol.get("BRCA1_positive_LR")).toBeNull();
    expect(metricByCol.get("Speed (reads/sec)")).toBe("inference-throughput");
    expect(metricByCol.get("Positive predictive value")).toBe("precision");
    expect(metricByCol.get("rank_MEAN_BA")).toBeNull();
  });

  it("resolves bracketed percentage units, level suffixes, and long parenthetical notes without stripping variant modifiers", () => {
    const extLayer =
      `${blockMarker}1\tExtended\tA1:G2\n` +
      "Model\tPositive predictive value (PPV) [%]\tSensitivity [%], hit level\tOverall sensitivity [%], sample level\tTP (viral mNGS hits with positive PCR result, mixed infections counted as double)\tFN (number of PCR-positive hits not reported by mNGS)\tF1 (macro)\n" +
      "Centrifuge\t100\t93.3\t92.3\t14\t1\t0.85\n";
    const digest = createHash("sha256").update(extLayer, "utf8").digest("hex");
    const index = indexLayer(extLayer, digest, "ooxml-sheet-tsv@1");
    const { candidates } = sheetCandidates({ decider: buildDecider([]), sourceId: "fixture-source", index, sanity: "pass" });
    const byCol = new Map(candidates.map((c) => [c.column_header[0], c]));
    expect(byCol.get("Positive predictive value (PPV) [%]")?.metric.decided).toBe("precision");
    expect(byCol.get("Positive predictive value (PPV) [%]")?.unit.decided).toBe("percent");
    expect(byCol.get("Sensitivity [%], hit level")?.metric.decided).toBe("recall");
    expect(byCol.get("Sensitivity [%], hit level")?.unit.decided).toBe("percent");
    expect(byCol.get("Overall sensitivity [%], sample level")?.metric.decided).toBe("recall");
    expect(byCol.get("Overall sensitivity [%], sample level")?.unit.decided).toBe("percent");
    expect(
      byCol.get("TP (viral mNGS hits with positive PCR result, mixed infections counted as double)")?.metric.decided,
    ).toBe("true-positive-count");
    expect(byCol.get("FN (number of PCR-positive hits not reported by mNGS)")?.metric.decided).toBe("false-negative-count");
    expect(byCol.get("F1 (macro)")?.metric.decided).toBeNull();
  });

  it("resolves bare PCR to scib-pcr-batch only when scIB metrics appear in the same table", () => {
    const pcrLayer = [
      `${blockMarker}1\tScIB\tA1:D4`,
      "Metric\tDataset\tModelOne\tModelTwo",
      "AvgBIO\tDS1\t0.81\t0.75",
      "PCR\tDS1\t0.55\t0.50",
      `${blockMarker}2\tAmbiguousAswOnly\tA1:D4`,
      "Metric\tDataset\tModelOne\tModelTwo",
      "ASW\tDS1\t0.81\t0.75",
      "PCR\tDS1\t0.55\t0.50",
      `${blockMarker}3\tDiagnostic\tA1:C3`,
      "Level\tCentrifuge\tFevir",
      "species\t13\t12",
      "PCR\t14\t15",
      "",
    ].join("\n");
    const digest = createHash("sha256").update(pcrLayer, "utf8").digest("hex");
    const index = indexLayer(pcrLayer, digest, "ooxml-sheet-tsv@1");
    const { candidates } = sheetCandidates({
      decider: buildDecider([
        { id: "model-one", kind: "model", name: "ModelOne" },
        { id: "model-two", kind: "model", name: "ModelTwo" },
        { id: "model-centrifuge", kind: "model", name: "Centrifuge" },
        { id: "model-fevir", kind: "model", name: "Fevir" },
      ]),
      sourceId: "fixture-source",
      index,
      sanity: "pass",
    });
    const scibPcr = candidates.find((c) => c.anchor.label === "ScIB" && c.row_label === "PCR");
    expect(scibPcr?.metric.decided).toBe("scib-pcr-batch");
    const ambigAswPcr = candidates.find((c) => c.anchor.label === "AmbiguousAswOnly" && c.row_label === "PCR");
    expect(ambigAswPcr?.metric.decided).toBeNull();
    const diagPcr = candidates.find((c) => c.anchor.label === "Diagnostic" && c.row_label === "PCR");
    expect(diagPcr?.metric.decided).toBeNull();
  });

  it("reads a unit suffix only under a resource metric, and a unit bracket only on a resource heading", () => {
    expect(readCellValue("45 min")).toBeNull();
    expect(readCellValue("45 min", true)).toEqual({ value: "45", spread: null });
    expect(readCellValue("$ 120")).toBeNull();
    expect(readCellValue("850 MB")).toBeNull();
    expect(readCellValue("16S", true)).toBeNull();
    expect(readCellValue("2H", true)).toBeNull();

    const decider = buildDecider([]);
    expect(resolveMetricHeading(decider.metrics, "Runtime (s)").decided).toBe("runtime");
    expect(resolveMetricHeading(decider.metrics, "F1 (W)").decided).toBeNull();
    expect(resolveMetricHeading(decider.metrics, "RMSD (min)").decided).toBeNull();
    expect(RESOURCE_METRICS.has("runtime")).toBe(true);

    const unitLayer =
      `${blockMarker}1\tTimes\tA1:C3\n` +
      "Model\tRuntime (s)\tAUROC\n" +
      "Alpha-1\t45 min\t850 MB\n" +
      "Beta-2\t12.3 s\t0.79\n";
    const index = indexLayer(unitLayer, createHash("sha256").update(unitLayer).digest("hex"), "ooxml-sheet-tsv@1");
    const { candidates } = sheetCandidates({ decider, sourceId: "fixture-source", index, sanity: "pass" });
    expect(candidates.map((c) => [c.column_header[0], c.printed_value, c.numeric_value])).toEqual([
      ["Runtime (s)", "45 min", "45"],
      ["Runtime (s)", "12.3 s", "12.3"],
      ["AUROC", "0.79", "0.79"],
    ]);
    expect(candidates[0].metric.decided).toBe("runtime");
  });

  it("matches shared metric-heading fixture cases and scIB context definition from disk", () => {
    const rules = JSON.parse(
      fs.readFileSync(path.resolve("shared/omics/extract/metric-heading-rules.json"), "utf8"),
    ) as { scib_context_metrics: string[] };
    const cases = JSON.parse(
      fs.readFileSync(path.resolve("shared/omics/extract/metric-heading-cases.json"), "utf8"),
    ) as {
      name: string;
      printed: string;
      context_metrics: string[];
      expected: { decided: string | null; matches: number; condition: string | null };
    }[];
    expect([...SCIB_CONTEXT_METRICS].sort()).toEqual([...rules.scib_context_metrics].sort());
    const decider = buildDecider([]);
    for (const c of cases) {
      const got = resolveMetricHeading(decider.metrics, c.printed, new Set(c.context_metrics));
      expect(got, c.name).toEqual(c.expected);
    }

    const labelParent = decideCell(decider, {
      metricLevels: ["ASW", "Biological conservation"],
      metricReadFrom: "column_header",
      systemText: "scVI",
      systemReadFrom: "row_label",
      assessmentText: "",
      assessmentReadFrom: "caption",
      printedValue: "0.81",
      headerPresent: true,
      headerReason: null,
    });
    expect(labelParent.fields.metric.decided).toBe("scib-asw-label");

    const batchParent = decideCell(decider, {
      metricLevels: ["ASW", "Batch correction"],
      metricReadFrom: "column_header",
      systemText: "scVI",
      systemReadFrom: "row_label",
      assessmentText: "",
      assessmentReadFrom: "caption",
      printedValue: "0.68",
      headerPresent: true,
      headerReason: null,
    });
    expect(batchParent.fields.metric.decided).toBe("scib-asw-batch");
  });
});
