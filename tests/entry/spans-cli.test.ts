import fs from "node:fs";
import path from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { layerOf, readGrid, walk } from "../../shared/archive/layers/index";
import { folderWith, runScript } from "../helpers/run-script";

/** The layer registry, the object cache and the figures file are stood in, so these tests cover
 * the command over a store small enough to read: which layer each locator is tried on, how each
 * outcome is counted, and what every subcommand prints and writes. The resolvers are the real ones. */
const m = vi.hoisted(() => ({
  registry: [] as any[],
  text: {} as Record<string, string | Error>,
  held: new Set<string>(),
  buckets: {} as Record<string, string>,
  grids: {} as Record<string, unknown>,
  inputs: [] as { path: string; sha256: string }[][],
  written: [] as any[],
  figures: { documents: [] as string[], figures: {} as Record<string, number> },
}));
vi.mock("../../scripts/archive/objects", () => ({ hasObject: (sha: string) => m.held.has(sha) }));
vi.mock("../../scripts/archive/receipts", () => ({
  readReceipts: () => [
    { source_id: "paper", outcome: "stored", sha256: "o1", source_class: "paper" },
    { source_id: "bare", outcome: "refused", source_class: "paper", reason: "paywall" },
  ],
  latestBySource: (rows: any[]) => new Map(rows.map((row) => [row.source_id, row])),
}));
vi.mock("../../shared/omics/layers/index", async (original) => ({
  ...(await original<typeof import("../../shared/omics/layers/index")>()),
  readRegistry: () => m.registry,
  readUnsupported: () => [],
  coverageOf: (sources: string[]) => ({ rows: sources.map((source) => ({ source_id: source, bucket: m.buckets[source] ?? "no_capture" })) }),
  layerText: (record: any) => {
    const text = m.text[record.layer_sha256];
    if (text instanceof Error) throw text;
    return text;
  },
  gridForLayer: (sha: string) => (sha in m.grids ? { layer_sha256: sha } : null),
  gridOfRecord: (record: any) => {
    const grid = m.grids[record.layer_sha256];
    if (grid instanceof Error) throw grid;
    return grid;
  },
}));
vi.mock("../../shared/omics/reports/figures", async (original) => ({
  ...(await original<typeof import("../../shared/omics/reports/figures")>()),
  inputFiles: () => m.inputs.shift() ?? [],
  writeFigures: (_root: string, figures: unknown) => m.written.push(figures),
  readFigures: () => m.figures,
}));

const LAYOUT = [
  "Introduction",
  "",
  "We report accuracy for three models, and Table 3 gives the numbers.",
  "",
  "            Table 3. Accuracy by model",
  "      Model                          AUROC          AUPRC",
  "      Caduceus                       0.912          0.845",
  "      DNABERT-2                      0.903          0.831",
  "      Ridge (one-hot)                0.874",
  "",
  "            Figure 2. Accuracy against sequence length, with 95% intervals",
  "      Panels a and b share an axis.",
  "",
  "Results",
  "",
  "Accuracy rose with length.",
].join("\n");

const layer = (sha: string, sources: string[], more: Record<string, unknown> = {}) => ({
  layer_sha256: sha,
  object_sha256: `object-${sha}`,
  normaliser: "pdf-text-layer@1",
  sanity: "pass",
  source_ids: sources,
  metrics: { characters: 100 },
  ...more,
});
const result = (id: string, sources: string[], locator: string, value: string) =>
  JSON.stringify({ id, source_ids: sources, attributes: { source_locator: locator, printed_value: value } });

/** A page with one table, as its text layer and the grid read from the same markup. */
function page(): { sha: string; normaliser: string; text: string; grid: unknown } {
  const markup =
    "<html><body><p>Table 3: Accuracy by model.</p><table><thead><tr><th>Model</th><th>AUROC</th></tr></thead>" +
    "<tbody><tr><td>Caduceus</td><td>0.912</td></tr><tr><td>Ridge</td><td>0.874</td></tr></tbody></table></body></html>";
  let text: any = null;
  let grid: any = null;
  for (const { node } of walk(layerOf(Buffer.from(markup, "utf8"), { mediaType: "text/html" }))) {
    if (node.layer) text = node.layer;
    if (node.grid) grid = node.grid;
  }
  return { sha: text.output_sha256, normaliser: text.normaliser, text: text.bytes.toString("utf8"), grid: readGrid(grid.bytes.toString("utf8")) };
}

const CELL = "Table 3, row 'Caduceus', column 'AUROC'";

function store(lines: string[], more: Record<string, string> = {}): string {
  return folderWith({
    "data/evidence/results/a.jsonl": `${lines.join("\n")}\n\n`,
    "data/evidence/results/readme.txt": "not results",
    "data/entities/sources.jsonl": ["paper", "bare", "odd", "other", "broken", "weak", "html"].map((id) => JSON.stringify({ id })).join("\n"),
    ...more,
  });
}

/** One store that reaches every way a locator is counted. */
function everything(): string {
  const tabled = page();
  m.registry = [
    layer("weak", ["paper"], { sanity: "suspect" }),
    layer("html", ["paper"], { normaliser: "html-text@1", metrics: { characters: 5 } }),
    layer("main", ["paper", "paper2"]),
    layer("grid", ["paper"], { normaliser: "pdf-table-grid@1" }),
    layer("failed", ["broken"], { sanity: "fail" }),
    layer("gone", ["other"]),
    layer("unread", ["odd"]),
    layer(tabled.sha, ["tabled"], { normaliser: tabled.normaliser }),
  ];
  m.text = { main: `${LAYOUT}\n\u{1F600}`, html: "Nothing here.", weak: "Nothing here either.", unread: new Error("no bytes"), [tabled.sha]: tabled.text };
  m.held = new Set(["object-main", "object-html", "object-weak", "object-unread", `object-${tabled.sha}`]);
  m.buckets = { bare: "no_normaliser", html: "not_the_artifact" };
  m.grids = { main: new Error("grid bytes missing"), html: { tables: [] }, [tabled.sha]: tabled.grid };
  return store([
    result("exact", ["paper", "paper2"], CELL, "0.912"),
    result("rounded", ["paper"], CELL, "0.9120"),
    result("partial", ["paper"], CELL, "0.9125"),
    result("wrong", ["paper"], CELL, "0.5"),
    result("unprinted", ["paper"], CELL, ""),
    result("in-grid", ["tabled"], CELL, "0.912"),
    result("in-grid-wrong", ["tabled"], "Table 3, row 'Ridge', column 'AUROC'", "0.5"),
    result("not-in-grid", ["tabled"], "Table 3, row 'Nobody', column 'AUROC'", "0.5"),
    result("close", ["paper"], "Table 3, row 'DNABERT-2', column 'AUROC'", "0.9030"),
    result("figure", ["paper"], "Figure 2", "0.7"),
    result("drawn", ["paper"], `${CELL}, value read off the figure`, "0.3"),
    result("later", ["paper"], `${CELL} (HTML)`, "0.912"),
    result("missing-table", ["paper"], "Table 9, row 'Caduceus', column 'AUROC'", "0.1"),
    result("failed-layer", ["broken"], CELL, "0.1"),
    result("no-bytes", ["other"], CELL, "0.1"),
    result("no-normaliser", ["bare"], CELL, "0.1"),
    result("not-the-artifact", ["html"], CELL, "0.1"),
    result("no-capture", ["nowhere"], CELL, "0.1"),
    result("unreadable-text", ["odd"], CELL, "0.1"),
    JSON.stringify({ id: "bare-record" }),
  ]);
}

beforeEach(() => {
  m.registry = [];
  m.text = {};
  m.held = new Set();
  m.buckets = {};
  m.grids = {};
  m.inputs = [];
  m.written = [];
  m.figures = { documents: [], figures: {} };
  delete process.env.SPAN_DETAIL;
});

const spans = (root: string, args: string[], env: Record<string, string> = {}) =>
  runScript("scripts/omics/spans/cli.ts", { args, env: { SPAN_ROOT: root, ...env } });

describe("the span measurement", () => {
  it("counts each locator once, by what the layer printed for it", async () => {
    const { measure } = await import("../../scripts/omics/spans/cli");
    const root = everything();
    const lines: string[] = [];
    const report = measure({ root, log: (line) => lines.push(line) });
    const of = (id: string) => report.work.find((item) => item.result.id === id)!;

    expect(report.locators).toBe(20);
    expect(of("exact")).toMatchObject({ value_present: true, value_exact: true, tried: 1 });
    expect(of("rounded")).toMatchObject({ value_present: true, value_exact: true });
    expect(of("partial")).toMatchObject({ value_present: false, value_partial: true });
    expect(of("wrong")).toMatchObject({ value_present: false, value_partial: false, value_in_image: false });
    expect(of("unprinted")).toMatchObject({ value_present: false, value_in_image: false });
    expect(of("figure").resolved?.kind).toBe("figure_caption");
    expect(of("figure").value_in_image).toBe(true);
    expect(of("drawn").value_in_image).toBe(true);
    // The locator names the HTML layer, so that one is tried first and the PDF layer second.
    expect(of("later").candidates[0].normaliser).toBe("html-text@1");
    expect(of("later").tried).toBeGreaterThan(1);
    expect(report.later_layer).toBeGreaterThanOrEqual(1);
    expect(of("missing-table").resolved).toBeNull();
    expect(of("missing-table").tried).toBe(3);

    expect(of("failed-layer").refusal?.reason).toBe("layer_unusable");
    expect(of("no-bytes").refusal?.reason).toBe("layer_not_readable");
    expect(of("no-normaliser").refusal?.reason).toBe("no_normaliser");
    expect(of("not-the-artifact").refusal?.reason).toBe("not_the_artifact");
    expect(of("no-capture").refusal?.reason).toBe("no_capture");
    expect(of("bare-record").refusal?.reason).toBe("no_capture");
    expect(of("unreadable-text").refusal).toMatchObject({ reason: "layer_not_readable", layer_sha256: "unread" });

    expect(of("in-grid")).toMatchObject({ value_exact: true, grid_route: expect.any(String) });
    expect(of("in-grid").resolved?.kind).toBe("grid_cell");
    expect(of("in-grid-wrong").value_present).toBe(false);
    expect(of("not-in-grid").grid_route).toEqual(expect.any(String));
    expect([...report.by_grid_route.values()].reduce((sum, row) => sum + row.resolved, 0)).toBe(2);

    // A layer read on two passes is counted on each, so the one layer with a code point above
    // the basic plane counts twice here.
    expect(report.layers_astral).toBe(2);
    expect(report.astral_points).toBe(2);
    expect(report.grids_read).toBe(2);
    expect(report.grids_unreadable).toBe(1);
    expect(report.resolved).toBe([...report.by_kind.values()].reduce((sum, count) => sum + count, 0));
    expect(report.locators - report.resolved).toBe([...report.by_reason.values()].reduce((sum, count) => sum + count, 0));
    expect(lines[0]).toMatch(/^pass 1: \d+ layers, \d+ locators$/);
  });

  it("reads no grid when told not to, stops at the limit and needs no log", async () => {
    const { measure } = await import("../../scripts/omics/spans/cli");
    const root = everything();
    const report = measure({ root, limit: 2, grid: false });
    expect(report.locators).toBe(2);
    expect(report.grids_read).toBe(0);
    expect(report.grids_unreadable).toBe(0);
  });

  it("says so every hundred layers", async () => {
    const { measure } = await import("../../scripts/omics/spans/cli");
    m.registry = Array.from({ length: 100 }, (_, at) => layer(`l${at}`, [`s${at}`]));
    m.text = Object.fromEntries(m.registry.map((record) => [record.layer_sha256, LAYOUT]));
    m.held = new Set(m.registry.map((record) => record.object_sha256));
    const root = store(m.registry.map((record, at) => result(`r${at}`, record.source_ids, CELL, "0.912")));
    const lines: string[] = [];
    expect(measure({ root, log: (line) => lines.push(line) }).resolved).toBe(100);
    expect(lines).toContain("  100 of 100 layers");
  });
});

describe("whether a span prints the stored value", () => {
  it("compares two spellings of a number at the precision the record writes", async () => {
    const { valuePresence } = await import("../../scripts/omics/spans/cli");
    const same = { present: true, exact: true, partial: false };
    expect(valuePresence("9.12e-1", "0.912")).toEqual(same);
    expect(valuePresence("0.000000912", "9.12e-7")).toEqual(same);
    expect(valuePresence("1e-7", "0.0000001")).toEqual(same);
    expect(valuePresence("1.5e21", "1500000000000000000000")).toEqual(same);
    expect(valuePresence("1.25e2", "125")).toEqual(same);
    expect(valuePresence("0.9996", "1.000")).toEqual(same);
    expect(valuePresence("99.96", "100.0")).toEqual(same);
    expect(valuePresence("-0.4996", "-0.500")).toEqual(same);
    expect(valuePresence("0.04", "0")).toEqual(same);
    expect(valuePresence("0.912", "0.913").present).toBe(false);
    expect(valuePresence("1e999", "1e999")).toEqual(same);
    expect(valuePresence("1e999", "2e999").present).toBe(false);
    expect(valuePresence("0.912 \u00b1 0.01", "0.912\u00b10.01")).toEqual(same);
    expect(valuePresence("anything", "")).toEqual({ present: false, exact: false, partial: false });
  });
});

describe("npm run spans", () => {
  it("measures both arms, writes the tables and the figures, and prints the totals", async () => {
    const root = everything();
    const detail = path.join(root, "detail.tsv");
    const run = await spans(root, [], { SPAN_DETAIL: detail });
    expect(run.code).toBeNull();
    const out = path.join(root, "maintenance/reports");
    const files = fs.readdirSync(out).sort();
    expect(files.map((name) => name.replace(/^span-resolution-\d{4}-\d{2}-\d{2}-/, ""))).toEqual([
      "by-class.tsv",
      "by-grid-route.tsv",
      "by-kind.tsv",
      "by-parse-bucket.tsv",
      "by-reason.tsv",
    ]);
    expect(fs.readFileSync(path.join(out, files[4]), "utf8")).toContain("TOTAL REFUSED\t");
    expect(fs.readFileSync(detail, "utf8").split("\n")[0]).toMatch(/^id\tclass\tparse_bucket\toutcome/);
    expect(fs.readFileSync(detail, "utf8")).toMatch(/exact\t.*\tresolved\ttable_cell\tmain\ttrue\ttrue/);
    expect(fs.readFileSync(detail, "utf8")).toMatch(/no-capture\t.*\trefused\tno_capture\t\t\t\t/);
    expect(m.written).toHaveLength(1);
    expect(m.written[0]).toMatchObject({ command: "npm run spans -- measure", figures: { locators: 20, "reason.no_capture": 2 } });
    expect(m.written[0].figures["legacy.resolved"]).toEqual(expect.any(Number));
    expect(m.written[0].figures["kind.table_cell.spans"]).toBeGreaterThan(0);
    expect(m.written[0].figures["class.table_cell.locators"] ?? m.written[0].figures.resolved).toEqual(expect.any(Number));
    expect(run.out).toContain("locators 20, resolved ");
    expect(run.out).toContain("grids read 2, 1 unreadable");
    expect(run.out).toContain("the quote rule as a pair, legacy then shipped");
    expect(run.out).toMatch(/\d+ s$/);
    expect(run.err).toContain("legacy arm: pass 1");
  });

  it("writes the tables elsewhere without touching the figures", async () => {
    const root = everything();
    m.grids = {};
    const out = path.join(root, "elsewhere");
    const run = await spans(root, ["measure", "--out", out]);
    expect(fs.readdirSync(out)).toHaveLength(5);
    expect(m.written).toEqual([]);
    expect(run.out).toMatch(/grids read 0\n/);
  });

  it("writes nothing for one arm of a pair", async () => {
    const root = everything();
    const detail = path.join(root, "detail.tsv");
    const run = await spans(root, ["measure", "--legacy-quote"], { SPAN_DETAIL: detail });
    expect(run.out).toContain("one arm of a pair: nothing written");
    expect(fs.existsSync(path.join(root, "maintenance/reports"))).toBe(false);
    expect(fs.existsSync(detail)).toBe(true);
    expect(run.out).not.toContain("the quote rule as a pair");
    for (const flag of ["--no-grid", "--no-sheet"]) expect((await spans(everything(), ["measure", flag])).out).toContain("one arm of a pair");
  });

  it("writes nothing when the tree moved under it", async () => {
    const root = everything();
    m.inputs = [[{ path: "data/a", sha256: "1" }], [{ path: "data/a", sha256: "2" }]];
    const run = await spans(root, ["measure"]);
    expect(run.code).toBe(1);
    expect(run.err).toContain("the tree moved while this run was measuring it, so nothing was written. 1 input file changed:\n  data/a\n");
    expect(fs.existsSync(path.join(root, "maintenance/reports"))).toBe(false);

    m.inputs = [
      [{ path: "data/a", sha256: "1" }, { path: "data/b", sha256: "1" }],
      [{ path: "data/a", sha256: "2" }, { path: "data/b", sha256: "2" }],
    ];
    expect((await spans(everything(), ["measure"])).err).toContain("2 input files changed");
  });

  it("measures a store with nothing in it", async () => {
    const run = await spans(store([]), ["measure"]);
    expect(run.out).toContain("locators 0, resolved 0 (0.0%)");
  });

  it("lays the value check's rows against the span outcomes", async () => {
    const root = everything();
    fs.mkdirSync(path.join(root, "data/omics/batch-1"), { recursive: true });
    fs.mkdirSync(path.join(root, "data/omics/batch-2"), { recursive: true });
    fs.writeFileSync(
      path.join(root, "data/omics/batch-1/value-check.tsv"),
      ["id\tstatus\ta\tb", "exact\tmatch\tx\ty", "partial\tmatch\tx\ty", "wrong\tmismatch\tx\ty", "no-capture\tmatch\tx\ty", "absent\tmatch\tx\ty", "short\trow", ""].join("\n"),
    );
    const run = await spans(root, ["control"]);
    expect(run.out).toContain("value-check rows found in the store: 4 of 5 over 1 files");
    expect(run.out).toContain("match\tspan_with_value\t1");
    expect(run.out).toContain("match\tspan_inside_value\t1");
    expect(run.out).toContain("mismatch\tspan_without_value\t1");
    expect(run.out).toContain("match\tno_capture\t1");
  });

  it("reports the two rates the numeric rule is held to", async () => {
    const run = await spans(everything(), ["value-check"]);
    expect(run.out).toMatch(/^resolved spans \d+; number pairs \d+, of which the rule accepts \d+\n/);
    expect(run.out).toContain("spans the numeric rule alone finds the value in: 2 (table_cell 2), of which the character test called 2 part of the value and 0 no part of it");
    expect(run.out).toMatch(/a different number at the record's precision: tried \d+, accepted by the numeric rule 0 \(0\.0000%\)/);
    expect(run.out).toMatch(/several numbers, one of them rounding to the stored value: tried \d+, accepted 0/);
    expect(run.out).toMatch(/sheet_cell spans 0: print the stored value 0/);

    expect((await spans(store([]), ["value-check"])).out).toContain("tried 0, accepted by the numeric rule 0 (0.0000%)");
  });

  it("counts a different number the rule accepts, by which test accepted it", async () => {
    m.registry = [layer("main", ["paper"])];
    m.text = {
      main: [
        "            Table 1. Scores",
        "      Model                          Score                    Count          Tiny",
        "      Alpha                          0.8682723692516865       0              1e-7",
        "      Beta                           0.5                      1              1e-3",
      ].join("\n"),
    };
    m.held = new Set(["object-main"]);
    const root = store([
      // At the edge of what a double holds, a number one unit away rounds to the record's value.
      result("edge", ["paper"], "Table 1, row 'Alpha', column 'Score'", "0.868272369251686"),
      // A record of 0 is printed by 10, which only the character test accepts.
      result("zero", ["paper"], "Table 1, row 'Alpha', column 'Count'", "0"),
      result("tiny", ["paper"], "Table 1, row 'Alpha', column 'Tiny'", "0.0000001"),
    ]);
    const run = await spans(root, ["value-check"]);
    expect(run.out).toContain("resolved spans 3; number pairs 3, of which the rule accepts 3");
    expect(run.out).toMatch(/accepted by the numeric rule [1-9]\d* \(/);
    expect(run.out).toMatch(/accepted by the character test [1-9]\d* \(/);
    expect(run.out).toMatch(/15 decimal places or fewer: tried \d+, accepted by the numeric rule [1-9]/);
    expect(run.out).toMatch(/further than one unit of the record's last place: tried \d+, accepted by the numeric rule 0\n/);
  });

  it("shows one result's span, or its refusal, or that there is none", async () => {
    const root = everything();
    const shown = await spans(root, ["show", "exact"]);
    expect(shown.out).toContain("exact\n  locator  Table 3, row 'Caduceus', column 'AUROC'\n  printed  0.912\n");
    expect(shown.out).toMatch(/layers {3}pdf-text-layer@1 main, /);
    expect(shown.out).toMatch(/span {5}table_cell \[\d+, \d+\) code points, \[\d+, \d+\) bytes\n {2}exact {4}"0\.912"/);
    expect(shown.out).toContain('crossed  row "Caduceus", column "AUROC"');

    expect((await spans(root, ["show", "figure"])).out).toContain("crossed  row null, column null");
    const refused = await spans(root, ["show", "no-capture"]);
    expect(refused.out).toContain("layers   none\n  refused  no_capture: no readable layer for nowhere");
    expect((await spans(root, ["show", "nobody"])).out).toBe("no result with id nobody");
    expect((await spans(root, ["show"])).out).toBe("no result with id ");
  });

  it("rewrites the tagged figures in the documents the figures file names", async () => {
    const root = folderWith({
      "docs/one.md": "Resolved 12 <!-- figure:resolved --> of 20 <!-- figure:locators --> and 3 <!-- figure:unheld -->.",
      "docs/two.md": "Resolved 14 <!-- figure:resolved -->, 1 <!-- figure:unheld --> and 2 <!-- figure:other -->.",
      "docs/three.md": "Read 9 <!-- figure:locators -->.",
    });
    m.figures = { documents: ["docs/one.md", "docs/absent.md", "docs/two.md", "docs/three.md"], figures: { resolved: 14, locators: 21 } };
    const run = await spans(root, ["retag"]);
    expect(run.out).toContain("docs/absent.md: not in this tree\n");
    expect(run.out).toContain("docs/one.md: 2 figures rewritten (resolved was 12, locators was 20); 1 tagged figure ");
    expect(run.out).toMatch(/docs\/one\.md: .* does not hold: unheld\n/);
    expect(run.out).toMatch(/docs\/two\.md: 0 figures rewritten; 2 tagged figures .* does not hold: unheld, other\n/);
    expect(run.out).toContain("docs/three.md: 1 figure rewritten (locators was 9)");
    expect(fs.readFileSync(path.join(root, "docs/one.md"), "utf8")).toBe("Resolved 14 <!-- figure:resolved --> of 21 <!-- figure:locators --> and 3 <!-- figure:unheld -->.");
  });

  it("prints its usage for a command it does not have", async () => {
    expect((await spans(store([]), ["nonsense"])).out).toMatch(/^usage: npm run spans -- measure/);
  });
});
