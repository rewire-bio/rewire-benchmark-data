import fs from "node:fs";
import path from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { folderWith, runScript } from "../helpers/run-script";

const ran = vi.hoisted(() => ({ calls: [] as { file: string; args: string[] }[], write: null as null | ((args: string[]) => void) }));
vi.mock("node:child_process", async (original) => ({
  ...(await original<typeof import("node:child_process")>()),
  execFileSync: (file: string, args: string[]) => {
    ran.calls.push({ file, args });
    ran.write?.(args);
    return "";
  },
}));

afterEach(() => {
  ran.calls.length = 0;
  ran.write = null;
});

describe("export-benchmark-literature.mjs", () => {
  const script = "scripts/export-benchmark-literature.mjs";

  it("copies the files that exist and removes a copy whose source is gone", async () => {
    const root = folderWith({
      "data/benchmark-literature/papers.json": "[]",
      "public/benchmark-literature/results.csv": "stale",
    });
    await runScript(script, { cwd: root });
    expect(fs.readFileSync(path.join(root, "public/benchmark-literature/papers.json"), "utf8")).toBe("[]");
    expect(fs.existsSync(path.join(root, "public/benchmark-literature/results.csv"))).toBe(false);
  });

  it("does nothing where neither file exists", async () => {
    const root = folderWith({});
    await runScript(script, { cwd: root });
    expect(fs.readdirSync(root)).toEqual([]);
  });
});

describe("release/dispatch-website.mjs", () => {
  const script = "scripts/release/dispatch-website.mjs";

  it("warns and calls nothing without a token", async () => {
    const run = await runScript(script, { env: { GH_TOKEN: undefined } });
    expect(run.out).toContain("::warning::WEBSITE_DISPATCH_TOKEN is not set");
    expect(ran.calls).toEqual([]);
  });

  it("sends the data-release event with a token", async () => {
    const run = await runScript(script, { env: { GH_TOKEN: "t" } });
    expect(ran.calls).toEqual([
      { file: "gh", args: ["api", "repos/rewire-bio/rewire-database/dispatches", "-f", "event_type=data-release"] },
    ]);
    expect(run.out).toContain("Dispatched data-release");
  });
});

describe("release/check-boards.ts", () => {
  const script = "scripts/release/check-boards.ts";
  const manifest = JSON.stringify({ release_id: "r1" });

  it("counts the boards and those with a ranking", async () => {
    const boards = { schema_version: 1, release_id: "r1", released_at: null, method: "m", boards: [] };
    const root = folderWith({ "public/omics/manifest.json": manifest, "public/omics/boards/r1.json": JSON.stringify(boards) });
    const run = await runScript(script, { cwd: root });
    expect(run.err).toBe("");
    expect(run.out).toBe("public/omics/boards/r1.json: 0 boards, 0 with a ranking.");
  });

  it("fails on a file for another release, and on a missing one", async () => {
    const other = { schema_version: 1, release_id: "r0", released_at: null, method: "m", boards: [] };
    const root = folderWith({ "public/omics/manifest.json": manifest, "public/omics/boards/r1.json": JSON.stringify(other) });
    const wrong = await runScript(script, { cwd: root });
    expect(wrong.code).toBe(1);
    expect(wrong.err).toContain("r1");
    fs.rmSync(path.join(root, "public/omics/boards/r1.json"));
    const missing = await runScript(script, { cwd: root });
    expect(missing.code).toBe(1);
    expect(missing.err).toContain("ENOENT");
  });
});

describe("release/stage-discrepancies.ts", () => {
  const script = "scripts/release/stage-discrepancies.ts";
  const manifest = JSON.stringify({ release_id: "r1" });
  const file = (releaseId: string) => JSON.stringify({ schema_version: 1, release_id: releaseId, discrepancies: [] });

  it("copies the knowledge graph's file when it is for this release", async () => {
    const root = folderWith({
      "public/omics/manifest.json": manifest,
      "public/kg/discrepancies.json": file("r1"),
      "public/omics/discrepancies/old.json": "{}",
    });
    const run = await runScript(script, { cwd: root });
    expect(run.error).toBeNull();
    expect(run.out).toBe("public/omics/discrepancies/r1.json: 0 discrepancies staged for packaging.");
    expect(fs.readdirSync(path.join(root, "public/omics/discrepancies"))).toEqual(["r1.json"]);
    expect(ran.calls).toEqual([]);
  });

  it("derives the file from the store when the graph's is for another release, and checks its release", async () => {
    const root = folderWith({ "public/omics/manifest.json": manifest, "public/kg/discrepancies.json": file("r0") });
    ran.write = (args) => fs.writeFileSync(path.join(root, args[args.indexOf("--out") + 1]), file("r1"));
    const run = await runScript(script, { cwd: root });
    expect(run.error).toBeNull();
    expect(ran.calls[0].args).toEqual(["kb/discrepancies.py", "--db", "kb/build/kb.sqlite", "--release", "r1", "--out", "public/omics/discrepancies/r1.json"]);

    fs.rmSync(path.join(root, "public/kg"), { recursive: true });
    ran.write = (args) => fs.writeFileSync(path.join(root, args[args.indexOf("--out") + 1]), file("r0"));
    const wrong = await runScript(script, { cwd: root });
    expect(String(wrong.error)).toContain("names release r0, expected r1");
  });
});

describe("enrich/validate.ts", () => {
  const script = "scripts/enrich/validate.ts";

  it("refuses a batch without a plan file", async () => {
    const run = await runScript(script, { cwd: folderWith({}), args: ["b"] });
    expect(String(run.error)).toContain("data/omics/b has no models.json or benchmarks.json");
  });

  it("names each entry whose profile or run guide does not parse", async () => {
    const plan = { "model-a": { profile: { nonsense: true }, run_guide: null }, "model-b": { profile: 3, run_guide: { x: 1 } } };
    const root = folderWith({ "data/omics/b/benchmarks.json": JSON.stringify(plan) });
    const run = await runScript(script, { cwd: root, args: ["b"] });
    expect(run.code).toBe(1);
    expect(run.out).toContain("model-a [");
    expect(run.out).toContain("2 checked, 2 failed");
  });

  it("passes an empty plan", async () => {
    const root = folderWith({ "data/omics/b/models.json": "{}" });
    const run = await runScript(script, { cwd: root, args: ["b"] });
    expect(run.code).toBe(0);
    expect(run.out).toBe("0 checked, 0 failed");
  });
});
