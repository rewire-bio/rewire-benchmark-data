import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { folderWith } from "../helpers/run-script";

/** The store's records, the extractor's tables and the model are stood in, so these tests cover
 * the measurement itself: what it plans, what it asks under the cap, how it scores each answer,
 * and the files it writes. The shortlist rules are the real ones. */
const m = vi.hoisted(() => ({
  kinds: {} as Record<string, any[]>,
  tables: {} as Record<string, any[]>,
  answers: {} as Record<string, any>,
  asked: [] as string[],
  extra: 0,
  fail: null as Error | null,
  live: 0,
}));
vi.mock("../../scripts/omics/records", () => ({ readKind: (kind: string) => m.kinds[kind] ?? [] }));
vi.mock("../../shared/omics/layers/index", () => ({
  layersForSource: (source: string) => (source === "source-bare" ? [] : [{ layer_sha256: "a".repeat(64), normaliser: "pdf-text-layer@1" }]),
  layerText: () => "Table 1. Results on the Genomic Benchmark",
}));
vi.mock("../../shared/omics/extract/index", async (original) => ({
  ...(await original<typeof import("../../shared/omics/extract/index")>()),
  buildDecider: () => ({}),
  extractSource: (source: string) => {
    if (!(source in m.tables)) throw new Error(`no layer for ${source}`);
    return { candidates: m.tables[source] };
  },
}));
vi.mock("../../shared/omics/extract/label/index", async (original) => ({
  ...(await original<typeof import("../../shared/omics/extract/label/index")>()),
  tablesOf: (candidates: unknown[]) => candidates,
  liveTransport: () => async () => {
    m.live += 1;
    return {};
  },
  // One question per table, through the transport it was given, answered from `m.answers`.
  labelTables: async (input: any) => {
    const outcomes = [];
    const refusals: Record<string, number> = {};
    for (const table of input.tables) {
      input.sourceTitle(table.source_id);
      input.sourceTitle("a source the store does not hold");
      input.layerIndex(table.layer_sha256);
      input.layerIndex("no such layer");
      const answer = m.answers[table.table_id] ?? { outcome: "abstained" };
      const key = `${table.table_id}:${input.model}`;
      if (!input.cache.get(key)) {
        try {
          await input.transport({});
          m.asked.push(table.table_id);
          input.cache.set(key, { reply: "paid" });
        } catch {
          refusals.transport_failed = (refusals.transport_failed ?? 0) + 1;
        }
      }
      if (answer.reason) refusals[answer.reason] = (refusals[answer.reason] ?? 0) + 1;
      outcomes.push({ table_id: table.table_id, answer: null, reason: null, measured: null, record_id: null, ...answer });
    }
    for (let extra = 0; extra < m.extra; extra += 1) await input.transport({}).catch(() => {});
    if (m.fail) throw m.fail;
    outcomes.push({ table_id: "a table nobody asked about", outcome: "abstained", answer: null, reason: null, measured: null });
    return { outcomes, receipt: { refusals_by_reason: refusals, tokens: { input: 100 * input.tables.length, output: 10 * input.tables.length } } };
  },
}));

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

const table = (id: string, source: string, caption: string, more: Record<string, unknown> = {}) => ({
  table_id: id,
  source_id: source,
  layer_sha256: "a".repeat(64),
  anchor: { kind: "table", index: 0, caption, label: "Table 1" },
  anchor_text: caption,
  anchor_text_from: "caption",
  column_headers: ["AUROC"],
  row_labels: ["a model"],
  held_back: { column_headers: 0, row_labels: 0, numeric: 0 },
  extent: { start: 0, end: 40 },
  candidate_ids: [`${id}-c1`],
  decided: [],
  ...more,
});

const HEADER = "source\ttable_id\ttruth_count\ttruth_ids\tscored_answer\tshortlist_full_hit\tshortlist_lexical_hit\tcaption";
const row = (source: string, id: string, truth: string[], caption: string) =>
  [source, id, String(truth.length), truth.join("|"), truth.length === 1 ? truth[0] : "none", "1", "1", JSON.stringify(caption)].join("\t");

/** Five frozen tables: one the words reach, one only a citation reaches, one reporting two
 * assessments, one nothing reaches, and one whose source no longer rebuilds. */
function frozen(): { heldout: string; out: string } {
  m.kinds = {
    protocol: [
      { id: "protocol-genomic", kind: "protocol", name: "Genomic Benchmark", source_ids: ["source-one"] },
      { id: "protocol-cited", kind: "protocol", name: "Enhancer Activity Zebrafish", source_ids: ["source-one"] },
      { id: "protocol-other", kind: "protocol", name: "Splice Site Atlas", source_ids: [] },
    ],
    source: [{ id: "source-one", name: "The first paper" }, { id: "source-two", attributes: { title: "The second paper" } }, { id: "source-bare" }],
  };
  m.tables = {
    "source-one": [
      table("t-words", "source-one", "Table 1. Results on the Genomic Benchmark"),
      table("t-two", "source-one", "Table 2. Genomic Benchmark and Splice Site Atlas"),
      table("t-unfrozen", "source-one", "Table 9. Not in the frozen set"),
    ],
    "source-two": [
      table("t-other", "source-two", "Table 1. Splice Site Atlas accuracy"),
      table("t-nothing", "source-two", "Table 3. Wall clock"),
    ],
    "source-bare": [table("t-bare", "source-bare", "Table 1. Genomic Benchmark again")],
  };
  const folder = folderWith({
    "heldout.tsv": [
      HEADER,
      row("source-one", "t-words", ["protocol-genomic"], "Table 1. Results on the Genomic Benchmark"),
      row("source-one", "t-two", ["protocol-genomic", "protocol-other"], "Table 2. Genomic Benchmark and Splice Site Atlas"),
      row("source-two", "t-other", ["protocol-genomic"], "Table 1. Splice Site Atlas accuracy"),
      row("source-two", "t-nothing", ["protocol-genomic"], "Table 3. Wall clock"),
      row("source-bare", "t-bare", ["protocol-genomic"], "Table 1. Genomic Benchmark again"),
      row("source-gone", "t-gone", ["protocol-genomic"], "Table 1. Gone"),
      "",
    ].join("\n"),
  });
  return { heldout: path.join(folder, "heldout.tsv"), out: path.join(folder, "out") };
}

beforeEach(() => {
  m.kinds = {};
  m.tables = {};
  m.answers = {};
  m.asked = [];
  m.extra = 0;
  m.fail = null;
  m.live = 0;
  vi.spyOn(console, "log").mockImplementation(() => {});
  vi.spyOn(console, "error").mockImplementation(() => {});
});

const load = () => import("../../scripts/omics/extract/label-measure");
const label = (id: string, confidence_rule_would_refuse = false) => ({
  outcome: "labelled",
  record_id: id,
  answer: { record_id: id, quote: "Genomic Benchmark", confidence: "high" },
  measured: { confidence_rule_would_refuse },
});

describe("the label measurement", () => {
  it("plans without asking or writing", async () => {
    const { labelMeasure } = await load();
    const { heldout, out } = frozen();
    const planned = (await labelMeasure(root, { heldout, out, date: "2026-12-23", maxQuestions: 3, planOnly: true })) as any;
    expect(planned.asked_nothing).toBe(true);
    expect(planned.cap).toBe(3);
    expect(planned.questions_planned).toBe(3);
    expect(planned.not_asked_because_of_the_cap).toBeGreaterThan(0);
    expect(planned.shortlist).toEqual({ method: "lexical", max: 15 });
    expect(planned.sources_that_would_not_rebuild).toEqual([{ source: "source-gone", message: "no layer for source-gone" }]);
    expect(planned.by_pass.both_rules.shortlist).toMatchObject({ tables: 5, empty: 1 });
    expect(planned.by_pass.both_rules.shortlist.holds_truth).toBeGreaterThan(planned.by_pass.lexical_only.shortlist.holds_truth - 1);
    expect(planned.by_pass.lexical_only.shortlist.lacks_truth).toBeGreaterThan(0);
    expect(planned.shortlist_recall.length).toBeGreaterThan(0);
    expect(m.asked).toEqual([]);
    expect(fs.existsSync(out)).toBe(false);
    expect(console.log).toHaveBeenCalledWith(JSON.stringify(planned, null, 2));
  });

  it("asks under the cap, scores every answer and writes the report, the figures and the answers", async () => {
    const { labelMeasure } = await load();
    const { heldout, out } = frozen();
    m.answers = {
      "t-words": label("protocol-genomic", true),
      "t-two": { outcome: "abstained" },
      "t-other": label("protocol-other", true),
    };
    const lines: string[] = [];
    let calls = 0;
    const summary = (await labelMeasure(root, {
      heldout, out, date: "2026-12-23", maxQuestions: 50, shortlistMethod: "search", shortlistMax: 30, model: "a-model", effort: "low",
      transport: async () => {
        calls += 1;
        return {} as any;
      },
      log: (line) => lines.push(line),
    })) as any;

    expect(summary.heldout_rows).toBe(6);
    expect(summary.heldout_rows_rebuilt).toBe(5);
    expect(summary.tables_built_over_those_sources).toBe(6);
    expect(summary.cost.questions_asked).toBe(calls);
    // The second rule is asked about the same tables, and the answers the first paid for are read back.
    expect(summary.cost.answers_read_back_from_the_cache).toBe(summary.cost.questions_planned - calls);
    expect(summary.cost.answers_read_back_from_the_cache).toBeGreaterThan(0);
    expect(summary.by_pass.both_rules).toMatchObject({ correct: 1, wrong: 1, abstained: 2, multi_assessment_tables_asked: 1, abstained_on_multi_assessment_tables: 1 });
    expect(summary.by_pass.both_rules.removed_rule_would_refuse).toEqual({ labels: 2, correct: 1, wrong: 1 });
    expect(summary.model).toBe("a-model");

    const prefix = path.join(out, "label-measurement-2026-12-23");
    const answers = fs.readFileSync(`${prefix}-answers.tsv`, "utf8").trim().split("\n");
    expect(answers[0].split("\t").slice(0, 4)).toEqual(["pass", "source", "table_id", "truth_count"]);
    expect(answers).toContainEqual(expect.stringMatching(/^both_rules\tsource-one\tt-words\t1\tprotocol-genomic\tprotocol-genomic\tlabelled\tcorrect\thigh\t\t\d+\t1\t"Genomic Benchmark"\t1$/));
    expect(answers).toContainEqual(expect.stringMatching(/^both_rules\tsource-one\tt-two\t2\tnone\t\tabstained\tabstained\t\t\t\d+\t1\t""\t$/));
    expect(JSON.parse(fs.readFileSync(`${prefix}.json`, "utf8")).cost.cap).toBe(50);
    const report = fs.readFileSync(`${prefix}.md`, "utf8");
    expect(report).toContain("# Label stage: measured answers, 2026-12-23");
    expect(report).toContain("| Shortlist method and cap | `search`, 30 |");
    expect(report).toContain("Rule: `cites_this_source or keyword_search`, at most 30 records.");
    expect(report).toContain("Rule: `keyword_search`, at most 30 records.");
    expect(report).toContain("it would have refused 2 of the labels counted above, 1 of them correct and 1 wrong.");
    expect(report).not.toContain("Refusals by reason:");
    expect(fs.existsSync(path.join(out, "label-measure-cache-2026-12-23.json"))).toBe(true);
    expect(lines.at(-1)).toBe(`wrote ${prefix}.md, ${prefix}.json, ${prefix}-answers.tsv`);
    expect(lines.some((line) => line.includes("failed in the transport"))).toBe(false);
  });

  it("reads earlier answers back, names refusals and counts what the transport lost", async () => {
    const { labelMeasure } = await load();
    const { heldout, out } = frozen();
    const earlier = path.join(path.dirname(heldout), "earlier.json");
    fs.writeFileSync(earlier, JSON.stringify({ "t-words:a-model": { reply: "paid before" } }));
    m.answers = { "t-words": { outcome: "refused", reason: "quote_unresolved", answer: { record_id: "protocol-genomic", quote: "x", confidence: "medium" }, measured: { confidence_rule_would_refuse: false } } };
    const summary = (await labelMeasure(root, {
      heldout, out, date: "2026-12-24", maxQuestions: 50, cacheFrom: earlier, model: "a-model",
      transport: async () => {
        throw new Error("the socket closed");
      },
    })) as any;
    expect(m.asked).toEqual([]);
    expect(summary.cost.transport_failures).toBeGreaterThan(0);
    expect(summary.by_pass.both_rules.refused).toBe(1);
    const report = fs.readFileSync(path.join(out, "label-measurement-2026-12-24.md"), "utf8");
    expect(report).toContain("Refusals by reason:");
    expect(report).toContain("| `quote_unresolved` | 1 |");
    expect(report).toContain("Rule: `cites_this_source or name_in_table`, at most 15 records.");
    const said = vi.mocked(console.error).mock.calls.map((call) => String(call[0]));
    expect(said).toContain(`read 1 earlier answers from ${earlier}`);
    expect(said.some((line) => /questions failed in the transport rather than being answered/.test(line))).toBe(true);
    const answers = fs.readFileSync(path.join(out, "label-measurement-2026-12-24-answers.tsv"), "utf8");
    expect(answers).toMatch(/t-words\t1\tprotocol-genomic\tprotocol-genomic\trefused\trefused\tmedium\tquote_unresolved\t\d+\t1\t"x"\t0\n/);
  });

  it("fails the run, and keeps what was paid for, when more is asked than the cap allows", async () => {
    const { labelMeasure } = await load();
    const { heldout, out } = frozen();
    m.extra = 5;
    await expect(labelMeasure(root, { heldout, out, date: "2026-12-25", maxQuestions: 2, transport: async () => ({}) as any })).rejects.toThrow(
      /The run tried to ask \d+ questions against a cap of 2\. The plan stopped bounding the cost/,
    );
    expect(fs.existsSync(path.join(out, "label-measure-cache-2026-12-25.json"))).toBe(true);
    expect(fs.existsSync(path.join(out, "label-measurement-2026-12-25.md"))).toBe(false);
  });

  it("writes the cache when the stage itself throws", async () => {
    const { labelMeasure } = await load();
    const { heldout, out } = frozen();
    m.fail = new Error("the stage broke");
    await expect(labelMeasure(root, { heldout, out, date: "2026-12-26", maxQuestions: 5, transport: async () => ({}) as any })).rejects.toThrow("the stage broke");
    expect(JSON.parse(fs.readFileSync(path.join(out, "label-measure-cache-2026-12-26.json"), "utf8"))).not.toEqual({});
  });

  it("asks for real where no transport is injected", async () => {
    const { labelMeasure } = await load();
    const { heldout, out } = frozen();
    await labelMeasure(root, { heldout, out, date: "2026-12-27", maxQuestions: 1 });
    expect(m.live).toBe(1);
  });

  it("counts recall from the frozen captions alone", async () => {
    const { labelRecall } = await load();
    const { heldout } = frozen();
    const recall = labelRecall({ heldout });
    expect(recall.basis).toBe("the first 120 characters of each caption in the frozen file, no column headings");
    expect(new Set(recall.rows.map((entry: any) => entry.size))).toEqual(new Set([10, 15, 30]));
  });
});
