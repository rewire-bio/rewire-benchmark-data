import fs from "node:fs";
import path from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { coverageBuckets } from "../../shared/omics/layers/types";
import { folderWith, runScript } from "../helpers/run-script";

/** The layer builders and the archive readers are stood in, so these tests cover the command:
 * what it asks for, what it writes and prints, and its exit code. */
const m = vi.hoisted(() => ({
  manifest: new Map<string, any>(),
  held: new Set<string>(),
  built: null as any,
  registry: [] as any[],
  unsupported: [] as any[],
  coverage: null as any,
  byObject: {} as Record<string, any>,
  shown: [] as any[],
  written: [] as string[],
}));
vi.mock("../../scripts/archive/manifest", () => ({ readManifest: () => m.manifest }));
vi.mock("../../scripts/archive/objects", () => ({ hasObject: (sha: string) => m.held.has(sha), readObject: (sha: string) => Buffer.from(sha) }));
vi.mock("../../scripts/archive/receipts", () => ({
  readReceipts: () => [{ source_id: "s1", outcome: "stored", sha256: "a", reason: null, source_class: "paper" }],
  latestBySource: (rows: any[]) => new Map(rows.map((row) => [row.source_id, row])),
}));
vi.mock("../../shared/omics/layers/index", () => ({
  buildRegistry: (rows: Iterable<any>, read: (sha: string) => Buffer, progress: (sha: string, done: number) => void) => {
    let done = 0;
    for (const row of rows) {
      try { read(row.sha256); } catch (error) { m.built.unreadable.push({ object_sha256: row.sha256, container_path: null, reason: (error as Error).message }); }
      progress(row.sha256, ++done);
    }
    progress("x", 100);
    return m.built;
  },
  coverageOf: (sources: string[], facts: Map<string, unknown>) => ({ ...m.coverage, asked: { sources, facts: [...facts.values()] } }),
  layerText: () => "t".repeat(400),
  layersForObject: () => m.shown,
  layersForSource: () => m.shown,
  layersOfObject: (row: any) => m.byObject[row.sha256],
  readRegistry: () => m.registry,
  readUnsupported: () => m.unsupported,
  registryPath: (root: string) => path.join(root, "registry.jsonl"),
  unsupportedPath: (root: string) => path.join(root, "unsupported.jsonl"),
  serialiseRegistry: (records: any[]) => records.map((r) => JSON.stringify(r)).join("\n"),
  serialiseUnsupported: (rows: any[]) => rows.map((r) => JSON.stringify(r)).join("\n"),
  thresholds: { min_characters: 200 },
  writeRegistry: (records: any[], root: string) => { m.written.push("registry"); fs.writeFileSync(path.join(root, "registry.jsonl"), records.map((r) => JSON.stringify(r)).join("\n")); },
  writeUnsupported: (rows: any[], root: string) => { m.written.push("unsupported"); fs.writeFileSync(path.join(root, "unsupported.jsonl"), rows.map((r) => JSON.stringify(r)).join("\n")); },
}));

const script = "scripts/omics/layers/cli.ts";
const layer = (object: string, sanity = "pass", over: object = {}) => ({ layer_sha256: `l-${object}`, object_sha256: object, sanity, normaliser: "jats", metrics: { characters: 10 }, container_path: null, sanity_reasons: [], source_ids: ["s1"], ...over });
const row = (sha256: string) => ({ sha256, source_ids: ["s2", "s1"], store: "r2", visibility: "private" });

beforeEach(() => {
  m.manifest = new Map([["a", row("a")]]);
  m.held = new Set(["a"]);
  m.built = { records: [layer("a"), layer("b", "suspect"), layer("c", "fail")], unsupported: [{ object_sha256: "d" }], unreadable: [] };
  m.registry = [];
  m.unsupported = [];
  m.byObject = {};
  m.shown = [];
  m.written = [];
});

describe("layers build and check", () => {
  it("build writes both files, counts each sanity verdict and fails when an object could not be read", async () => {
    const root = folderWith({});
    const run = await runScript(script, { cwd: root, args: ["build"] });
    expect(run.code).toBe(0);
    expect(run.out).toContain("layers           3");
    expect(run.out).toContain("sanity suspect   1");
    expect(run.err).toContain("100 of 1 objects");
    expect(m.written).toEqual(["registry", "unsupported"]);
    m.held = new Set();
    const unread = await runScript(script, { cwd: root, args: ["build"] });
    expect(unread.code).toBe(1);
    expect(unread.out).toContain("objects unread   1");
  });

  it("check passes when both files are what the store produces and names each difference", async () => {
    const root = folderWith({});
    const absent = await runScript(script, { cwd: root, args: ["check"] });
    expect(absent.code).toBe(1);
    expect(absent.err).toContain("data/omics/layers/registry.jsonl is not what the store produces");
    expect(absent.err).toContain("data/omics/layers/unsupported.jsonl is not what the store produces");
    expect(absent.out).toBe("2 problems");
    await runScript(script, { cwd: root, args: ["build"] });
    const same = await runScript(script, { cwd: root, args: ["check"] });
    expect(same.code).toBe(0);
    expect(same.out).toBe("3 layers reproduce");
    m.held = new Set();
    const unread = await runScript(script, { cwd: root, args: ["check"] });
    expect(unread.err).toContain("a: the bytes are not in the object cache");
  });
});

describe("layers coverage and surface", () => {
  const rows = [
    { bucket: "layer_pass", characters: 1000, detail: "" },
    { bucket: "layer_suspect", characters: 3000, detail: "" },
    { bucket: "layer_fail", characters: 0, detail: "" },
    { bucket: "not_the_artifact", characters: 0, detail: "" },
    { bucket: "no_capture", characters: 0, detail: "" },
    { bucket: "unknown", characters: 0, detail: "" },
    ...["the package did not expand", "office presentation package", "opendocument package", "office package", "legacy office binary", "raster image", "something else"]
      .map((detail) => ({ bucket: "no_normaliser", characters: 0, detail })),
  ];
  const tally = (over: object = {}) => ({
    sources: rows.length, characters: 4000, distinct_characters: 3500, distinct_layers: 2,
    buckets: Object.fromEntries(coverageBuckets.map((bucket) => [bucket, rows.filter((r) => r.bucket === bucket).length])),
    by_class: { paper: { sources: 5, usable: 2, characters: 4000 }, repository: { sources: 8, usable: 0, characters: 0 } }, ...over,
  });
  const store = () => folderWith({ "data/entities/sources.jsonl": '{"id":"s1"}\n\n{"id":"s2"}\n' });

  it("coverage prints one line a bucket and the identity, and fails on a problem", async () => {
    m.coverage = { rows, tally: tally(), problems: [] };
    const run = await runScript(script, { cwd: store(), args: ["coverage"] });
    expect(run.code).toBe(0);
    expect(run.out).toContain("layer_suspect           1          3,000");
    expect(run.out).toContain(`sources ${rows.length}`);
    m.coverage = { rows, tally: tally(), problems: ["s9 has a receipt and no source"] };
    const bad = await runScript(script, { cwd: store(), args: ["coverage"] });
    expect(bad.code).toBe(1);
    expect(bad.err).toBe("s9 has a receipt and no source");
  });

  it("surface says what is usable and what each blocked source would need", async () => {
    m.coverage = { rows, tally: tally(), problems: [] };
    const run = await runScript(script, { cwd: store(), args: ["surface"] });
    expect(run.code).toBe(0);
    expect(run.out).toContain("characters per source   min 1000, median 3000, p95 3000, max 3000");
    for (const work of ["a repair of the stored bytes", "a slide normaliser", "an opendocument normaliser", "a main part this office package does not declare", "a reader for the pre-2007 office binary formats", "optical character recognition", "a normaliser for a format nothing here reads", "a second capture route", "a rescue wave against the host", "a rebuild of the layer", "unclassified"])
      expect(run.out).toContain(work);
    expect(run.out).toContain("    11  total");
    m.coverage = { rows: [], tally: tally({ sources: 0 }), problems: [] };
    expect((await runScript(script, { cwd: store(), args: ["surface"] })).out).not.toContain("characters per source");
  });
});

describe("layers show, thresholds and usage", () => {
  it("shows the layers of an object or a source with the start of the first one's text", async () => {
    m.shown = [layer("a", "suspect", { container_path: "word/document.xml", sanity_reasons: ["short"] }), layer("b")];
    const run = await runScript(script, { args: ["show", "a".repeat(64)] });
    expect(run.code).toBe(0);
    expect(run.out).toContain("  in a at word/document.xml");
    expect(run.out).toContain("  short");
    expect(run.out.split("\n").pop()).toBe("t".repeat(300));
    expect((await runScript(script, { args: ["show", "source-id"] })).code).toBe(0);
    m.shown = [];
    const none = await runScript(script, { args: ["show", "source-id"] });
    expect(none.code).toBe(1);
    expect(none.out).toBe("no layer for source-id");
  });

  it("prints the thresholds, and the usage for anything else", async () => {
    expect((await runScript(script, { args: ["thresholds"] })).out).toContain("  min_characters        200");
    const usage = await runScript(script, { args: ["show"] });
    expect(usage.code).toBe(2);
    expect(usage.err).toContain("usage: npm run layers --");
  });
});

describe("layers update", () => {
  it("needs known options, at least one object, and objects the manifest lists", async () => {
    expect(String((await runScript(script, { args: ["update", "--all"] })).error)).toContain("Unknown option --all for update");
    expect(String((await runScript(script, { args: ["update", "--object"] })).error)).toContain("update requires at least one --object <sha256>");
    expect(String((await runScript(script, { args: ["update", "--object", "zz"] })).error)).toContain("Object zz is not in the manifest");
  });

  it("adds the layers of a new object, refreshes the sources of a known one and reports bytes it does not hold", async () => {
    const root = folderWith({});
    m.manifest = new Map([["a", row("a")], ["new", row("new")], ["gone", row("gone")], ["nolayer", row("nolayer")]]);
    m.held = new Set(["a", "new"]);
    m.registry = [layer("a"), layer("other")];
    m.unsupported = [{ object_sha256: "nolayer" }];
    m.byObject = { new: { records: [layer("new")], unsupported: [{ object_sha256: "new" }], unreadable: [{ object_sha256: "new", container_path: "x", reason: "bad part" }] } };
    const run = await runScript(script, { args: ["update", "--root", root, "--object", "a", "--object", "new", "--object", "new", "--object", "gone", "--object", "nolayer", "--json"] });
    expect(run.code).toBe(1);
    const said = JSON.parse(run.out);
    expect(said).toMatchObject({ objects: ["a", "new", "gone", "nolayer"], registry_changed: true, unsupported_changed: true, added_layers: 1, added_unsupported: 1 });
    expect(said.unreadable.map((u: { reason: string }) => u.reason)).toEqual(["bad part", "the bytes are not in the object cache"]);
    const written = fs.readFileSync(path.join(root, "registry.jsonl"), "utf8").split("\n").map((line) => JSON.parse(line));
    expect(written.find((r) => r.object_sha256 === "a")).toMatchObject({ source_ids: ["s1", "s2"], store: "r2", visibility: "private" });
    expect(written.map((r) => r.object_sha256)).toEqual(["a", "other", "new"]);
  });

  it("writes nothing when nothing changes, and says so in a line", async () => {
    const root = folderWith({});
    m.registry = [{ ...layer("a"), source_ids: ["s1", "s2"], store: "r2", visibility: "private" }];
    fs.writeFileSync(path.join(root, "registry.jsonl"), JSON.stringify(m.registry[0]));
    const run = await runScript(script, { cwd: root, args: ["update", "--object", "a"] });
    expect(run.code).toBe(0);
    expect(run.out).toBe("updated 1 object(s): +0 layers, +0 unsupported");
    expect(m.written).toEqual([]);
  });
});
