import fs from "node:fs";
import path from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { folderWith, runScript } from "../helpers/run-script";

/** The readers and the label stage are stood in, so these tests cover the command: its options,
 * the files it writes into the batch folder and what it prints. */
const m = vi.hoisted(() => ({
  calls: {} as Record<string, any>,
  sources: [] as any[],
  extracted: null as any,
  labelled: null as any,
  layers: [] as any[],
  recall: null as any,
}));
vi.mock("../../scripts/omics/records", () => ({ readKind: (kind: string) => (kind === "source" ? m.sources : kind === "benchmark" ? [{ id: "bench", kind: "benchmark" }] : []) }));
vi.mock("../../shared/omics/extract/index", () => ({
  systemKinds: ["model"],
  assessmentKinds: ["benchmark"],
  buildDecider: (named: unknown[], vocabRoot: string) => ({ named, vocabRoot }),
  extractSource: (sourceId: string, decider: unknown, root: string) => {
    m.calls.extract = { sourceId, decider, root };
    return m.extracted;
  },
}));
vi.mock("../../shared/omics/extract/label/index", () => ({
  DEFAULT_EFFORT: "low",
  DEFAULT_MODEL: "model-default",
  SHORTLIST_MAX: 12,
  SHORTLIST_METHODS: ["lexical", "search"],
  buildShortlistIndex: (assessments: unknown[]) => ({ assessments }),
  loadPrompt: () => "prompt",
  readCache: () => ({ cached: true }),
  writeCache: (file: string) => void (m.calls.cacheWritten = file),
  recordedTransport: (replies: unknown) => ({ recorded: replies }),
  liveTransport: () => ({ live: true }),
  tablesOf: (candidates: unknown[]) => candidates,
  labelTables: async (input: any) => {
    m.calls.label = input;
    m.calls.title = input.sourceTitle();
    m.calls.indexes = [input.layerIndex("layer-1"), input.layerIndex("layer-1"), input.layerIndex("layer-unknown")];
    return m.labelled;
  },
}));
vi.mock("../../shared/omics/layers/index", () => ({ layersForSource: () => m.layers, layerText: () => "text" }));
vi.mock("../../shared/omics/spans/offsets", () => ({ indexLayer: (text: string, sha: string) => ({ text, sha }) }));
vi.mock("../../scripts/omics/extract/label-evaluate", () => ({ labelEvaluate: async (root: string, options: unknown) => void (m.calls.evaluate = { root, options }) }));
vi.mock("../../scripts/omics/extract/label-measure", () => ({
  labelMeasure: async (root: string, options: unknown) => void (m.calls.measure = { root, options }),
  recordedTransport: (replies: unknown) => ({ recorded: replies }),
  rescoreAnswers: (file: string) => ({ rescored: file }),
  labelRecall: (input: unknown) => ({ ...m.recall, input }),
  recallTable: (rows: string[]) => rows,
}));

const script = "scripts/omics/extract/cli.ts";
const extract = (cwd: string, ...args: string[]) => runScript(script, { cwd, args });
const today = new Date().toISOString().slice(0, 10);
const candidate = (id: string, undecided: object[] = []) => ({ candidate_id: id, undecided });
const question = (field: string, evidence: string) => ({ field, reason: "unrecognised heading", evidence, decide: "by a reviewer" });
const tally = (over: object = {}) => ({ complete: 1, needs_completion: 2, layers: [{ normaliser: "jats" }, { normaliser: "jats" }], skipped: [{ normaliser: "pdf", reason: "no tables" }], undecided_by_field: { metric: 1, system: 3 }, ...over });

beforeEach(() => {
  m.calls = {};
  m.sources = [{ id: "src", name: "A paper", attributes: { url: "https://x.org", artifact_sha256: "abc" } }];
  m.extracted = {
    candidates: [candidate("c1", [question("system", "Ours"), question("metric", "Acc")]), candidate("c2", [question("system", "Ours")]), candidate("c3")],
    tally: tally(),
  };
  m.labelled = {
    outcomes: [{ table: 1, label: "bench" }],
    receipt: { per_table: "extract/label/per-table.jsonl", labelled: 1, abstained: 2, refused: 3, asked: 6, tables: 6, candidates_labelled: 4, shortlist: { median: 5, considered: 9, empty: 1 }, refusals_by_reason: { not_on_shortlist: 1, quote_absent: 2 } },
  };
  m.layers = [{ layer_sha256: "layer-1", normaliser: "jats" }];
  m.recall = { basis: "captions", rows: ["lexical 80%"] };
});

describe("extract, one source", () => {
  it("refuses bad arguments with the usage", async () => {
    const root = folderWith({});
    for (const [args, reason] of [
      [[], "Usage: npm run extract --"],
      [["src", "--nothing"], "Unknown option --nothing"],
      [["src", "other"], "One source at a time; got src and other"],
      [["src", "--date", "today"], "--date takes YYYY-MM-DD; got today"],
      [["src", "--replies", "r.json"], "--replies is for --label and does nothing without it"],
      [["absent"], "No source record is called absent"],
    ] as const) {
      const run = await extract(root, ...args);
      expect(run.code).toBe(1);
      expect(run.err).toContain(reason);
    }
  });

  it("writes the candidates, the coverage, one line a distinct question and an unreviewed receipt", async () => {
    const root = folderWith({});
    const run = await extract(root, "src", "--date", "2026-12-01", "--root", "store");
    expect(run.code).toBeNull();
    expect(m.calls.extract).toMatchObject({ sourceId: "src", root: "store", decider: { vocabRoot: "." } });
    const folder = path.join(root, "data/omics/extract-src-2026-12-01");
    expect(fs.readFileSync(path.join(folder, "extract/candidates.jsonl"), "utf8").trim().split("\n")).toHaveLength(3);
    const questions = fs.readFileSync(path.join(folder, "extract/questions.jsonl"), "utf8").trim().split("\n").map((line) => JSON.parse(line));
    expect(questions.map((q) => [q.field, q.asked, q.candidates])).toEqual([["system", 2, ["c1", "c2"]], ["metric", 1, ["c1"]]]);
    expect(fs.readFileSync(path.join(folder, "batch.jsonl"), "utf8")).toBe("");
    const receipt = JSON.parse(fs.readFileSync(path.join(folder, "review.json"), "utf8"));
    expect(receipt.reviewer).toBeNull();
    expect(receipt.limitations[1]).toContain("No model ran.");
    expect(receipt.extraction).toMatchObject({ batch: "extract-src-2026-12-01", source: "src", url: "https://x.org", artifact_sha256: "abc", candidates: 3, complete: 1, needs_completion: 2, extracted_at: "2026-12-01" });
    expect(run.out).toContain("3 candidates, 1 complete, 2 needing completion");
    expect(run.out).toContain("  layers read: jats");
    expect(run.out).toContain("  layers skipped: pdf:no tables");
    expect(run.out.indexOf("undecided system: 3")).toBeLessThan(run.out.indexOf("undecided metric: 1"));
  });

  it("keeps a review already on the receipt and the records already in the batch, and names the batch as asked", async () => {
    const root = folderWith({ "out/mine/review.json": JSON.stringify({ reviewer: "someone" }), "out/mine/batch.jsonl": "{}\n", "store/data/vocab/x": "" });
    m.sources = [{ id: "src", name: 7 }];
    m.extracted = { candidates: [], tally: tally({ layers: [], skipped: [], undecided_by_field: {} }) };
    const run = await extract(root, "src", "--batch", "mine", "--out", "out", "--root", "store", "--json");
    expect(JSON.parse(run.out).complete).toBe(1);
    expect(m.calls.extract.decider.vocabRoot).toBe("store");
    const receipt = JSON.parse(fs.readFileSync(path.join(root, "out/mine/review.json"), "utf8"));
    expect(receipt.reviewer).toBe("someone");
    expect(receipt.extraction).toMatchObject({ url: null, artifact_sha256: null, extracted_at: today });
    expect(fs.readFileSync(path.join(root, "out/mine/batch.jsonl"), "utf8")).toBe("{}\n");
    expect(fs.readFileSync(path.join(root, "out/mine/extract/candidates.jsonl"), "utf8")).toBe("");
    expect(fs.readFileSync(path.join(root, "out/mine/extract/questions.jsonl"), "utf8")).toBe("");
    const quiet = await extract(folderWith({}), "src");
    expect(quiet.out).toContain("  layers read: none");
    expect(quiet.out).toContain("  layers skipped: none");
  });

  it("with --label asks the model over the tables read and writes the stage's own files", async () => {
    const root = folderWith({});
    const run = await extract(root, "src", "--label", "--model", "m2", "--effort", "high", "--date", "2026-12-01");
    expect(run.code).toBeNull();
    expect(m.calls.label).toMatchObject({ transport: { live: true }, model: "m2", effort: "high", prompt: "prompt", shortlistIndex: { assessments: [{ id: "bench", kind: "benchmark" }] } });
    expect(m.calls.title).toBe("A paper");
    expect(m.calls.indexes).toEqual([{ text: "text", sha: "layer-1" }, { text: "text", sha: "layer-1" }, null]);
    const folder = path.join(root, "data/omics/extract-src-2026-12-01");
    expect(fs.readFileSync(path.join(folder, "extract/label/per-table.jsonl"), "utf8").trim().split("\n")).toHaveLength(1);
    expect(JSON.parse(fs.readFileSync(path.join(folder, "extract/label-receipt.json"), "utf8")).labelled).toBe(1);
    expect(m.calls.cacheWritten).toBe(path.join("data/omics/extract-src-2026-12-01", "extract/label-cache.json"));
    expect(run.out).toContain("  label stage: 1 labelled, 2 could not tell, 3 refused, over 6 tables (4 candidates labelled)");
    expect(run.out.indexOf("refused quote_absent: 2")).toBeLessThan(run.out.indexOf("refused not_on_shortlist: 1"));
    expect(JSON.parse(fs.readFileSync(path.join(folder, "review.json"), "utf8")).limitations[1]).toContain("No value was read by anything but the deterministic pass.");
  });

  it("answers from a recording when given one, titles an unnamed source by its id and prints nothing extra as JSON", async () => {
    const root = folderWith({ "replies.json": JSON.stringify({ q: "a" }) });
    m.sources = [{ id: "src" }];
    m.labelled = { outcomes: [], receipt: { ...m.labelled.receipt, per_table: "extract/label/per-table.jsonl" } };
    const run = await extract(root, "src", "--label", "--replies", "replies.json", "--json");
    expect(m.calls.label.transport).toEqual({ recorded: { q: "a" } });
    expect(m.calls.title).toBe("src");
    expect(run.out).not.toContain("label stage");
    expect(fs.readFileSync(path.join(root, `data/omics/extract-src-${today}/extract/label/per-table.jsonl`), "utf8")).toBe("");
  });
});

describe("extract label commands", () => {
  const root = () => folderWith({ "replies.json": "{}" });

  it("label-evaluate needs the spans dump and passes its options on", async () => {
    expect((await extract(root(), "label-evaluate")).err).toContain("label-evaluate needs --spans <tsv>");
    await extract(root(), "label-evaluate", "--spans", "s.tsv", "--out", "o", "--date", "2026-12-01");
    expect(m.calls.evaluate).toEqual({ root: ".", options: { spans: "s.tsv", out: "o", date: "2026-12-01" } });
    await extract(root(), "label-evaluate", "--spans", "s.tsv", "--out");
    expect(m.calls.evaluate.options).toEqual({ spans: "s.tsv", out: "maintenance/reports", date: today });
  });

  it("label-rescore and label-recall read and print", async () => {
    expect((await extract(root(), "label-rescore")).err).toContain("label-rescore needs --answers <tsv>");
    expect(JSON.parse((await extract(root(), "label-rescore", "--answers", "a.tsv")).out)).toEqual({ rescored: "a.tsv" });
    expect((await extract(root(), "label-recall", "--heldout")).err).toContain("label-recall needs --heldout <tsv>");
    expect((await extract(root(), "label-recall", "--heldout", "h.tsv")).out).toBe("Basis: captions.\n\nlexical 80%");
    expect(JSON.parse((await extract(root(), "label-recall", "--heldout", "h.tsv", "--json")).out).input).toEqual({ heldout: "h.tsv" });
  });

  it("label-measure refuses to run without a held-out set, a spending cap or valid shortlist options", async () => {
    for (const [args, reason] of [
      [[], "label-measure needs --heldout <tsv>"],
      [["--heldout", "h.tsv"], "label-measure needs --max-questions <n>"],
      [["--heldout", "h.tsv", "--max-questions", "1.5"], "label-measure needs --max-questions <n>"],
      [["--heldout", "h.tsv", "--max-questions", "5", "--shortlist-method", "guess"], "--shortlist-method is one of lexical, search, got guess"],
      [["--heldout", "h.tsv", "--max-questions", "5", "--shortlist-max", "0"], "--shortlist-max is a positive whole number."],
    ] as const) {
      const run = await extract(root(), "label-measure", ...args);
      expect(run.err).toContain(reason);
      expect(m.calls.measure).toBeUndefined();
    }
  });

  it("label-measure passes the cap and options on, and a plan needs no cap", async () => {
    await extract(root(), "label-measure", "--heldout", "h.tsv", "--max-questions", "5", "--replies", "replies.json", "--shortlist-method", "search", "--shortlist-max", "3", "--cache", "c.json", "--model", "m2", "--effort", "high", "--out", "o", "--date", "2026-12-01");
    expect(m.calls.measure.options).toEqual({ heldout: "h.tsv", transport: { recorded: {} }, out: "o", date: "2026-12-01", maxQuestions: 5, shortlistMethod: "search", shortlistMax: 3, cacheFrom: "c.json", model: "m2", effort: "high", planOnly: false });
    await extract(root(), "label-measure", "--heldout", "h.tsv", "--plan");
    expect(m.calls.measure.options).toMatchObject({ transport: undefined, maxQuestions: Number.MAX_SAFE_INTEGER, shortlistMethod: "lexical", shortlistMax: 12, cacheFrom: undefined, model: "model-default", planOnly: true });
  });
});
