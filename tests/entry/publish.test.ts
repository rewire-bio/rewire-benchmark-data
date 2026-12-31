import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { folderWith, runScript } from "../helpers/run-script";

/** Stands in for gh and uvx: records each call and lets a test say what a call does. */
const shell = vi.hoisted(() => ({
  calls: [] as string[][],
  on: (() => "") as (args: string[]) => string,
}));
vi.mock("node:child_process", async (original) => ({
  ...(await original<typeof import("node:child_process")>()),
  execFileSync: (command: string, args: string[]) => {
    shell.calls.push([command, ...args]);
    return shell.on([command, ...args]);
  },
}));
const pack = vi.hoisted(() => ({ manifest: { release_id: "r1" }, assets: [] as { name: string; entry: { source: string; sha256: string; bytes: number } }[], verified: 0, expanded: [] as string[] }));
vi.mock("../../scripts/release/files", () => ({
  readManifest: () => pack.manifest,
  verifyPackage: () => void pack.verified++,
  packageAssets: () => pack.assets,
  expand: (_bytes: Buffer, _sha: string, label: string) => void pack.expanded.push(label),
}));

const sha = (text: string) => crypto.createHash("sha256").update(text).digest("hex");
const after = (args: string[], flag: string) => args[args.indexOf(flag) + 1];
const called = (...start: string[]) => shell.calls.filter((call) => start.every((part, i) => call[i] === part));

beforeEach(() => {
  shell.calls.length = 0;
  shell.on = () => "";
  pack.manifest = { release_id: "r1" };
  pack.assets = [];
  pack.verified = 0;
  pack.expanded = [];
  delete process.env.RELEASE_TARGET_SHA;
});

describe("kg/publish.ts", () => {
  const script = "scripts/kg/publish.ts";
  const manifest = { release_id: "r1", files: { "asserted.nq": { quads: 5 }, "inferred.nq": { quads: 7 } }, derived: { discrepancies: 2 } };
  const bundle = () => folderWith({ "public/kg/manifest.json": JSON.stringify(manifest), "public/kg/discrepancies.json": "[]" });
  /** uvx pack writes the archive; gh answers as `release` says. */
  function answers(release: { exists: boolean; archive?: string; discrepancies?: string | null }) {
    shell.on = (args) => {
      if (args[0] === "uvx" && args.includes("pack")) fs.writeFileSync(after(args, "-o"), "packed");
      if (args[0] === "gh" && args[2] === "view" && !release.exists) throw new Error("release not found");
      if (args[0] === "gh" && args[2] === "download") {
        const pattern = after(args, "--pattern");
        fs.mkdirSync(after(args, "--dir"), { recursive: true });
        if (pattern === "discrepancies.json") {
          if (release.discrepancies == null) throw new Error("no asset");
          fs.writeFileSync(path.join(after(args, "--dir"), pattern), release.discrepancies);
        } else fs.writeFileSync(path.join(after(args, "--dir"), pattern), release.archive ?? "packed");
      }
      return "";
    };
  }

  it("refuses a bundle that is missing, has no inferred graph or has no discrepancies", async () => {
    expect(String((await runScript(script, { cwd: folderWith({}) })).error)).toContain("No knowledge-graph bundle found");
    const bare = folderWith({ "public/kg/manifest.json": JSON.stringify({ release_id: "r1", files: {} }) });
    expect(String((await runScript(script, { cwd: bare })).error)).toContain("no inferred graph");
    const half = folderWith({ "public/kg/manifest.json": JSON.stringify(manifest) });
    expect(String((await runScript(script, { cwd: half })).error)).toContain("No discrepancies.json found");
  });

  it("creates the release with the archive, the manifest and the discrepancies", async () => {
    answers({ exists: false });
    const run = await runScript(script, { cwd: bundle(), env: { RELEASE_TARGET_SHA: "abc" } });
    expect(run.error).toBeNull();
    const refCall = called("gh", "api", "repos/rewire-bio/rewire-benchmark-data/git/refs")[0];
    expect(refCall).toContain("ref=refs/tags/kg/r1");
    expect(refCall).toContain("sha=abc");
    const create = called("gh", "release", "create")[0];
    expect(create[3]).toBe("kg/r1");
    expect(create).not.toContain("--target");
    expect(create).toContain("public/kg/discrepancies.json");
    expect(after(create, "--notes")).toContain("5 asserted and 7 inferred statements, SHACL validated; 2 discrepancies");
    expect(run.out).toContain(`Published kg/r1: kg-r1.tar.gz (${sha("packed")}).`);
    expect(run.out).toContain("URL: https://github.com/rewire-bio/rewire-benchmark-data/releases/download/kg/r1/kg-r1.tar.gz");
  });

  it("fails when the target tag already points to another commit", async () => {
    answers({ exists: false });
    const prev = shell.on;
    shell.on = (args) => {
      if (args[0] === "gh" && args[1] === "api" && args[2].includes("/git/ref/tags/"))
        return JSON.stringify({ object: { sha: "other" } });
      return prev(args);
    };
    const run = await runScript(script, { cwd: bundle(), env: { RELEASE_TARGET_SHA: "abc" } });
    expect(String(run.error)).toContain("already points to other, expected abc");
  });

  it("reuses an existing tag pointing to the target commit", async () => {
    answers({ exists: false });
    const prev = shell.on;
    shell.on = (args) => {
      if (args[0] === "gh" && args[1] === "api" && args[2].includes("/git/ref/tags/"))
        return JSON.stringify({ object: { sha: "abc" } });
      return prev(args);
    };
    const run = await runScript(script, { cwd: bundle(), env: { RELEASE_TARGET_SHA: "abc" } });
    expect(run.error).toBeNull();
    expect(called("gh", "api", "repos/rewire-bio/rewire-benchmark-data/git/refs")).toEqual([]);
  });

  it("creates it on the default branch when no commit is named, and counts no discrepancies when none are derived", async () => {
    answers({ exists: false });
    const root = folderWith({ "public/kg/manifest.json": JSON.stringify({ ...manifest, derived: undefined }), "public/kg/discrepancies.json": "[]" });
    await runScript(script, { cwd: root });
    const create = called("gh", "release", "create")[0];
    expect(create).not.toContain("--target");
    expect(after(create, "--notes")).toContain("; 0 discrepancies");
  });

  it("only checks: an unpublished release fails, a byte-identical one passes", async () => {
    answers({ exists: false });
    expect(String((await runScript(script, { cwd: bundle(), args: ["--check"] })).error)).toContain("kg/r1 is not published");
    answers({ exists: true, discrepancies: "[]" });
    const run = await runScript(script, { cwd: bundle(), args: ["--check"] });
    expect(run.out).toContain("kg/r1 already published and byte-identical");
    expect(called("gh", "release", "create")).toEqual([]);
  });

  it("never replaces a published archive or discrepancies file that differs", async () => {
    answers({ exists: true, archive: "other bytes" });
    expect(String((await runScript(script, { cwd: bundle() })).error)).toContain("releases are immutable");
    answers({ exists: true, discrepancies: "[1]" });
    expect(String((await runScript(script, { cwd: bundle() })).error)).toContain("Published discrepancies.json differs");
    answers({ exists: true, discrepancies: null });
    expect((await runScript(script, { cwd: bundle() })).error).toBeNull();
  });
});

describe("serving/publish.ts", () => {
  const script = "scripts/serving/publish.ts";
  const receipt = (over: object = {}) => ({ release_id: "r1", file: "catalogue-r1.sqlite", sha256: sha("db"), generator_sha256: "g1", serving_contract_version: 3, ...over });
  function prepared(over: object = {}) {
    const root = folderWith({
      "public/serving/catalogue-r1.json": JSON.stringify(receipt(over)),
      "public/serving/catalogue-r1.sqlite": "db",
      "website/a.json": "A",
      "website/b.json": "B",
    });
    pack.assets = ["a", "b"].map((name) => ({ name: `${name}.gz`, entry: { source: `website/${name}.json`, sha256: "s", bytes: 1 } }));
    return root;
  }
  function answers(release: null | { names: string[]; receipt: object }) {
    shell.on = (args) => {
      if (args[2] === "view") {
        if (!release) throw new Error("release not found");
        return JSON.stringify({ assets: release.names.map((name) => ({ name })) });
      }
      if (args[2] === "download") {
        const pattern = after(args, "--pattern");
        fs.writeFileSync(path.join(after(args, "--dir"), pattern), pattern.endsWith(".json") ? JSON.stringify(release!.receipt) : "gz");
      }
      return "";
    };
  }

  it("refuses when nothing is prepared, the file differs from its receipt, or the website files are for another release", async () => {
    expect(String((await runScript(script, { cwd: folderWith({ "public/serving/readme.txt": "" }) })).error)).toContain("No prepared release found");
    expect(String((await runScript(script, { cwd: prepared({ sha256: "x" }) })).error)).toContain("differs from its receipt");
    pack.manifest = { release_id: "r0" };
    expect(String((await runScript(script, { cwd: prepared() })).error)).toContain("website/manifest.json is for r0, not r1");
  });

  it("creates the release with the prepared file, its receipt and every website file under its asset name", async () => {
    answers(null);
    const run = await runScript(script, { cwd: prepared(), env: { RELEASE_TARGET_SHA: "abc" } });
    expect(run.error).toBeNull();
    expect(pack.verified).toBe(1);
    const refCall = called("gh", "api", "repos/rewire-bio/rewire-benchmark-data/git/refs")[0];
    expect(refCall).toContain("ref=refs/tags/serving/r1");
    expect(refCall).toContain("sha=abc");
    const create = called("gh", "release", "create")[0];
    expect(create[3]).toBe("serving/r1");
    expect(create).not.toContain("--target");
    expect(create.filter((part) => part.endsWith(".gz")).map((part) => path.basename(part))).toEqual(["a.gz", "b.gz"]);
    expect(run.out).toContain("Published serving/r1: catalogue-r1.sqlite");
    expect(run.out).toContain("URL: https://github.com/rewire-bio/rewire-benchmark-data/releases/download/serving/r1/catalogue-r1.sqlite");
  });

  it("only checks: an unpublished release fails and the package is not verified", async () => {
    answers(null);
    const run = await runScript(script, { cwd: prepared(), args: ["--check"] });
    expect(String(run.error)).toContain("serving/r1 is not published");
    expect(pack.verified).toBe(0);
  });

  it("leaves a byte-identical release alone and uploads the website files it lacks", async () => {
    answers({ names: ["a.gz"], receipt: receipt() });
    const run = await runScript(script, { cwd: prepared() });
    expect(run.error).toBeNull();
    expect(run.out).toContain("already published and byte-identical");
    expect(pack.expanded).toEqual(["Published asset a.gz"]);
    expect(called("gh", "release", "upload")[0].slice(-1).map((part) => path.basename(part))).toEqual(["b.gz"]);
    expect(run.out).toContain("Uploaded 1 website files that serving/r1 lacked.");
    expect(run.out).toContain("serving/r1 holds all 2 website files with the listed bytes.");
    expect(called("gh", "release", "create")).toEqual([]);
  });

  it("a check fails on a release that lacks website files and passes one that has them all", async () => {
    answers({ names: ["a.gz"], receipt: receipt() });
    expect(String((await runScript(script, { cwd: prepared(), args: ["--check"] })).error)).toContain("serving/r1 lacks 1 website files: b.gz");
    answers({ names: ["a.gz", "b.gz"], receipt: receipt() });
    const run = await runScript(script, { cwd: prepared(), args: ["--check"] });
    expect(run.error).toBeNull();
    expect(called("gh", "release", "upload")).toEqual([]);
  });

  it("fails when the same generator built other bytes, and keeps the asset of an earlier generator", async () => {
    answers({ names: ["a.gz", "b.gz"], receipt: receipt({ sha256: "other" }) });
    expect(String((await runScript(script, { cwd: prepared() })).error)).toContain("the build is not deterministic");
    answers({ names: ["a.gz", "b.gz"], receipt: receipt({ sha256: "other", generator_sha256: "g0" }) });
    const run = await runScript(script, { cwd: prepared() });
    expect(run.out).toContain("was published by generator g0; this build's generator g1 differs, so the published asset stays.");
  });
});
