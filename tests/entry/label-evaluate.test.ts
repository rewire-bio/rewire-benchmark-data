import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { folderWith } from "../helpers/run-script";

/** The store's records, its layers and the extractor's tables are stood in, so this covers how
 * the held-out set is built from them: which tables get a frozen answer, what the dry run and the
 * oracle pass count, and the four files written. The shortlist, the checks and the stage are real. */
const m = vi.hoisted(() => ({
  kinds: {} as Record<string, any[]>,
  tables: {} as Record<string, any[]>,
  layers: {} as Record<string, any[]>,
  grids: new Set<string>(),
  text: {} as Record<string, string>,
}));
vi.mock("../../scripts/omics/records", () => ({ readKind: (kind: string) => m.kinds[kind] ?? [] }));
vi.mock("../../shared/omics/layers/index", () => ({
  layersForSource: (source: string) => m.layers[source] ?? [],
  layerText: (record: any) => m.text[record.layer_sha256],
  gridForLayer: (sha: string) => (m.grids.has(sha) ? { layer_sha256: sha } : null),
}));
vi.mock("../../shared/omics/extract/index", async (original) => ({
  ...(await original<typeof import("../../shared/omics/extract/index")>()),
  buildDecider: () => ({}),
  extractSource: (source: string) => {
    if (!(source in m.tables)) throw new Error(`no tables for ${source}`);
    return { candidates: m.tables[source] };
  },
}));
vi.mock("../../shared/omics/extract/label/index", async (original) => ({
  ...(await original<typeof import("../../shared/omics/extract/label/index")>()),
  tablesOf: (candidates: unknown[]) => candidates,
}));

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const A = "a".repeat(64);
const B = "b".repeat(64);
const C = "c".repeat(64);
const TEXT_A = [
  "Table 1. Results on the Genomic Benchmark",
  "Model  AUROC",
  "Alpha  0.9",
  "Table 2. Genomic Benchmark and Splice Site Atlas",
  "Model  AUROC",
  "Alpha  0.8",
  "T3",
  "Alpha  0.7",
  "Table 4. Yeast H3K4me1 and Yeast H3K4me2 and Yeast H3K4me3",
  "Alpha  0.6",
].join("\n");

const table = (id: string, source: string, layer: string, text: string, caption: string, lines: number, more: Record<string, unknown> = {}) => {
  const start = text.indexOf(caption);
  return {
    table_id: id,
    source_id: source,
    layer_sha256: layer,
    anchor: { kind: "table", index: 0, caption, label: caption.split(".")[0] },
    anchor_text: caption,
    anchor_text_from: "caption",
    column_headers: ["AUROC"],
    row_labels: ["Alpha"],
    held_back: { column_headers: 0, row_labels: 0, numeric: 0 },
    extent: { start, end: text.split("\n").slice(0, lines).join("\n").length },
    candidate_ids: [`${id}-c1`, `${id}-c2`],
    decided: [],
    ...more,
  };
};

const HEADER = "id\tclass\tparse_bucket\toutcome\treason_or_kind\tlayer_sha256\tvalue_present\tvalue_exact\tgrid_route\tlayers_tried\tsource_ids\tstart\tend";
const span = (id: string, sources: string, layer: string, text: string, value: string, more: Partial<{ outcome: string; cls: string }> = {}) => {
  const start = text.indexOf(value);
  return [id, more.cls ?? "table_row_col", "full", more.outcome ?? "resolved", "table_cell", layer, "true", "true", "", "1", sources, String(start), String(start + value.length)].join("\t");
};

function store(): { spans: string; out: string } {
  const link = (relation: string, target_id: string) => ({ relation, target_id });
  m.kinds = {
    evaluation: [
      { id: "eval-genomic", links: [link("assessment", "protocol-genomic")] },
      { id: "eval-splice", links: [link("assessment", "protocol-splice")] },
      { id: "eval-me1", links: [link("assessment", "protocol-me1")] },
      { id: "eval-suite", links: [link("assessment", "benchmark-suite")] },
      { id: "eval-unnamed", links: [link("assessment", "protocol-unnamed")] },
      { id: "eval-loose" },
    ],
    result: [
      { id: "r1", links: [link("evaluation", "eval-genomic")] },
      { id: "r2", links: [link("evaluation", "eval-genomic")] },
      { id: "r3", links: [link("evaluation", "eval-splice")] },
      { id: "r4", links: [link("evaluation", "eval-unnamed")] },
      { id: "r5", links: [link("evaluation", "eval-me1")] },
      { id: "r6", links: [link("evaluation", "eval-suite")] },
      { id: "r7", links: [link("evaluation", "eval-loose")] },
      { id: "r8" },
      { id: "r9", links: [link("evaluation", "eval-genomic")] },
      { id: "r11", links: [link("evaluation", "eval-genomic")] },
    ],
    protocol: [
      { id: "protocol-genomic", kind: "protocol", name: "Genomic Benchmark", source_ids: ["source-one"], links: [link("part_of", "benchmark-suite")] },
      { id: "protocol-splice", kind: "protocol", name: "Splice Site Atlas", source_ids: ["source-one"], links: [link("part_of", "benchmark-suite")] },
      { id: "protocol-me1", kind: "protocol", name: "Yeast H3K4me1 sequence classification", source_ids: ["source-one"], links: [link("parent", "benchmark-suite")] },
      { id: "protocol-me2", kind: "protocol", name: "Yeast H3K4me2 sequence classification", source_ids: ["source-one"], links: [link("parent", "benchmark-suite")] },
      { id: "protocol-unnamed", kind: "protocol", source_ids: ["source-one"] },
    ],
    benchmark: [{ id: "benchmark-suite", kind: "benchmark", name: "Yeast Suite", source_ids: ["source-one"] }],
    source: [{ id: "source-one", name: "The first paper" }, { id: "source-sheet", attributes: { title: "A workbook" } }, { id: "source-three" }],
  };
  m.text = { [A]: TEXT_A, [B]: "Sheet 1\nAlpha\t0.5", [C]: "Table 1. Genomic Benchmark once more\nAlpha  0.4" };
  m.layers = {
    "source-one": [
      { layer_sha256: "f".repeat(64), normaliser: "html-text@1", sanity: "fail" },
      { layer_sha256: A, normaliser: "pdf-text-layer@1", sanity: "pass" },
    ],
    "source-sheet": [{ layer_sha256: B, normaliser: "ooxml-sheet-tsv@1", sanity: "pass" }],
    "source-three": [{ layer_sha256: C, normaliser: "pdf-text-layer@1", sanity: "pass" }],
    "source-plain": [{ layer_sha256: "d".repeat(64), normaliser: "pdf-text-layer@1", sanity: "pass" }],
    "source-broken": [{ layer_sha256: "e".repeat(64), normaliser: "ooxml-sheet-tsv@1", sanity: "pass" }],
  };
  m.grids = new Set([A, C]);
  m.tables = {
    "source-one": [
      table("t-single", "source-one", A, TEXT_A, "Table 1. Results on the Genomic Benchmark", 3),
      table("t-multi", "source-one", A, TEXT_A, "Table 2. Genomic Benchmark and Splice Site Atlas", 6),
      table("t-short", "source-one", A, TEXT_A, "T3", 8),
      table("t-twins", "source-one", A, TEXT_A, "Table 4. Yeast H3K4me1 and Yeast H3K4me2 and Yeast H3K4me3", 10),
    ],
    "source-sheet": [
      table("t-sheet", "source-sheet", B, m.text[B], "Sheet 1", 2, { decided: ["protocol-genomic"] }),
      table("t-empty", "source-sheet", B, m.text[B], "Alpha", 2, { extent: { start: 0, end: 0 } }),
    ],
    // The store names a layer for this table that the source's registry does not hold.
    "source-three": [table("t-lost", "source-three", "9".repeat(64), m.text[C], "Table 1. Genomic Benchmark once more", 2, { extent: { start: 0, end: 60 } })],
  };
  const folder = folderWith({
    "spans.tsv": [
      HEADER,
      span("r1", "source-one", A, TEXT_A, "0.9"),
      span("r2", "source-one|source-absent", A, TEXT_A, "0.9"),
      span("r3", "source-one", A, TEXT_A, "0.8"),
      span("r9", "source-one", A, TEXT_A, "Alpha  0.8", { cls: "table_row" }),
      span("r4", "source-one", A, TEXT_A, "0.7"),
      span("r5", "source-one", A, TEXT_A, "0.6"),
      span("r7", "source-one", A, TEXT_A, "Table 4"),
      span("r6", "source-sheet", B, m.text[B], "0.5"),
      span("r8", "source-plain", "d".repeat(64), "x 0.1", "0.1"),
      span("r10", "source-broken", "e".repeat(64), "x 0.1", "0.1"),
      span("r11", "source-three", "9".repeat(64), m.text[C], "0.4"),
      span("r12", "source-three", C, m.text[C], "0.4"),
      span("r13", "source-one", A, `${TEXT_A}\nafter 0.123`, "0.123"),
      span("refused", "source-one", A, TEXT_A, "0.9", { outcome: "refused" }),
      "",
    ].join("\n"),
  });
  return { spans: path.join(folder, "spans.tsv"), out: path.join(folder, "out") };
}

beforeEach(() => {
  vi.spyOn(console, "log").mockImplementation(() => {});
  vi.spyOn(console, "error").mockImplementation(() => {});
});

describe("the label evaluation", () => {
  it("freezes an answer for every table the store's results sit in, and writes what it measured", async () => {
    const { labelEvaluate } = await import("../../scripts/omics/extract/label-evaluate");
    const { spans, out } = store();
    await labelEvaluate(root, { spans, out, date: "2026-12-23" });
    const prefix = path.join(out, "label-evaluation-2026-12-23");
    const rows = (file: string) => fs.readFileSync(file, "utf8").trim().split("\n").map((line) => line.split("\t"));

    const heldout = rows(`${prefix}-heldout.tsv`);
    const byTable = new Map(heldout.slice(1).map((cells) => [cells[1], Object.fromEntries(heldout[0].map((name, at) => [name, cells[at]]))]));
    expect(byTable.get("t-single")).toMatchObject({ source: "source-one", truth_count: "1", truth_ids: "protocol-genomic", scored_answer: "protocol-genomic", results: "2", shortlist_full_hit: "1", caption_resolves: "ok", normaliser: "pdf-text-layer@1" });
    expect(byTable.get("t-multi")).toMatchObject({ truth_count: "2", truth_ids: "protocol-genomic|protocol-splice", scored_answer: "none" });
    expect(byTable.get("t-short")).toMatchObject({ truth_ids: "protocol-unnamed", caption_resolves: "not_attempted" });
    expect(byTable.get("t-sheet")).toMatchObject({ truth_kinds: "benchmark", decided: "1", normaliser: "ooxml-sheet-tsv@1" });
    expect(byTable.get("t-lost")).toMatchObject({ normaliser: "unknown", caption_resolves: "not_attempted" });
    expect(byTable.has("t-empty")).toBe(false);

    const oracle = rows(`${prefix}-oracle.tsv`);
    expect(oracle[0]).toEqual(["source", "table_id", "truth", "quote_kind", "medium", "high", "refusal"]);
    expect(oracle.find((cells) => cells[1] === "t-single")).toEqual(["source-one", "t-single", "protocol-genomic", "whole_caption", "1", "1", ""]);
    expect(oracle.find((cells) => cells[1] === "t-lost")?.slice(3)).toEqual(["record_name", "0", "0", "no_layer"]);
    expect(oracle.some((cells) => cells[1] === "t-multi")).toBe(false);

    const confusable = rows(`${prefix}-confusable.tsv`);
    expect(confusable.find((cells) => cells[1] === "t-twins")?.[5]).toBe("1");
    expect(confusable.find((cells) => cells[1] === "t-multi")?.slice(2, 4)).toEqual(["2", "none"]);

    const summary = JSON.parse(fs.readFileSync(`${prefix}.json`, "utf8"));
    expect(summary.spans).toBe("spans.tsv");
    expect(summary.store.resolved_to_a_span).toBe(13);
    expect(summary.store.resolved_by_class).toEqual({ table_row: 1, table_row_col: 12 });
    expect(summary.population).toMatchObject({ sources: 4, tables: 7, outside_run_sources: 1, outside_by_kind: { table_cell: 1 }, same_layer_outside_every_extent: 1, no_table_in_that_layer: 2, results_inside_a_table_extent: 9 });
    expect(summary.heldout).toMatchObject({ tables: 6, sources: 3, single_assessment_tables: 5, multi_assessment_tables: 1 });
    expect(summary.heldout.results_per_table.n).toBe(6);
    expect(summary.shortlist.both_rules.hit).toBeGreaterThan(0);
    expect(summary.dry_run.tables).toBe(7);
    expect(summary.dry_run.questions_a_live_run_would_ask).toBeGreaterThan(0);
    expect(summary.dry_run.reply_fields).toEqual(expect.arrayContaining(["record_id", "quote"]));
    expect(summary.dry_run.refused_before_asking).toEqual({ no_anchor_text: 1, already_decided: 1, empty_shortlist: 1, quote_unresolved: 1 });
    expect(summary.dry_run.questions_a_live_run_would_ask).toBe(3);
    expect(summary.oracle).toEqual({ single: 5, medium_ok: 2, high_ok: 2, name_in_caption: 2, refused_by_reason: { quote_unresolved: 1, already_decided: 1, no_layer: 1 } });
    expect(summary.proposed_refusals).toMatchObject({ twin_similarity: 0.6, single_tables: 5, multi_tables: 1, single_with_twin: 1, multi_parent_on_shortlist: 1 });
    expect(console.log).toHaveBeenCalledWith(JSON.stringify(summary, null, 2));
    expect(console.error).toHaveBeenCalledWith("source-broken: no tables for source-broken");
  });

  it("measures a dump with nothing resolved in it", async () => {
    const { labelEvaluate } = await import("../../scripts/omics/extract/label-evaluate");
    m.kinds = {};
    const folder = folderWith({ "spans.tsv": `${HEADER}\n` });
    await labelEvaluate(root, { spans: path.join(folder, "spans.tsv"), out: path.join(folder, "out"), date: "2026-12-24" });
    const summary = JSON.parse(fs.readFileSync(path.join(folder, "out/label-evaluation-2026-12-24.json"), "utf8"));
    expect(summary.heldout.tables).toBe(0);
    expect(summary.heldout.cells_per_table).toEqual({ n: 0, min: 0, p50: 0, p90: 0, max: 0, mean: 0 });
  });

  it("names the column a dump lacks", async () => {
    const { labelEvaluate } = await import("../../scripts/omics/extract/label-evaluate");
    const folder = folderWith({ "spans.tsv": "id\tclass\toutcome\n" });
    await expect(labelEvaluate(root, { spans: path.join(folder, "spans.tsv"), out: path.join(folder, "out"), date: "d" })).rejects.toThrow(
      /has no reason_or_kind column\. Regenerate it with SPAN_DETAIL set on a current build\./,
    );
  });
});
