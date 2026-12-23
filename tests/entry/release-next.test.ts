import fs from "node:fs";
import path from "node:path";
import zlib from "node:zlib";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { folderWith, runScript } from "../helpers/run-script";

const log = vi.hoisted(() => ({ since: "abc" as string | null, changelog: [{ number: 1 }] as unknown[] | null }));
vi.mock("../../scripts/release/changelog.mjs", () => ({
  previousSource: () => log.since,
  changelogSince: () => log.changelog,
  head: () => "headsha",
}));

const script = "scripts/release/next.mjs";
function write(root: string, name: string, bytes: string | Buffer) {
  fs.mkdirSync(path.dirname(path.join(root, name)), { recursive: true });
  fs.writeFileSync(path.join(root, name), bytes);
}

beforeEach(() => {
  log.since = "abc";
  log.changelog = [{ number: 1 }];
});

describe("release/next.mjs latest and prepare", () => {
  const files = () => ({
    "website/manifest.json": JSON.stringify({ release_id: "r1" }),
    "data/omics/release-config.json": JSON.stringify({ released_at: "old" }),
  });

  it("prints the release the website manifest names", async () => {
    const run = await runScript(script, { cwd: folderWith(files()), args: ["latest"] });
    expect(run.out).toBe("r1");
  });

  it("stamps the date, the commit and the changelog, and prints the current release", async () => {
    const root = folderWith(files());
    const run = await runScript(script, { cwd: root, args: ["prepare"] });
    expect(run.out).toBe("r1");
    const config = JSON.parse(fs.readFileSync(path.join(root, "data/omics/release-config.json"), "utf8"));
    expect(config.source_revision).toBe("headsha");
    expect(config.changelog).toEqual([{ number: 1 }]);
    expect(config.released_at).toMatch(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.000Z$/);
  });

  it("warns and leaves an empty changelog when the history cannot be read", async () => {
    for (const since of ["abc", null]) {
      log.since = since;
      log.changelog = null;
      const root = folderWith(files());
      const run = await runScript(script, { cwd: root, args: ["prepare"] });
      expect(run.err).toContain(`merged since ${since || "the current release"} in this clone`);
      expect(JSON.parse(fs.readFileSync(path.join(root, "data/omics/release-config.json"), "utf8")).changelog).toEqual([]);
    }
  });

  it("refuses an unknown command", async () => {
    const run = await runScript(script, { cwd: folderWith(files()), args: ["nothing"] });
    expect(String(run.error)).toContain("Usage: next.mjs prepare | latest");
  });
});

describe("release/next.mjs withheld", () => {
  const mapping = (id: string, lifecycle: string) => ({ id, lifecycle, reason: "stale" });
  function releases(before: unknown[] | null, after: unknown[] | null, claims: unknown[] = []) {
    const root = folderWith({ "data/evidence/claims/0.jsonl": claims.map((c) => JSON.stringify(c)).join("\n"), "data/evidence/claims/readme.txt": "" });
    for (const [id, mappings] of [["a", before], ["b", after]] as const) {
      fs.mkdirSync(path.join(root, "data/omics/releases", id), { recursive: true });
      if (mappings) write(root, `data/omics/releases/${id}/use-cases.json.gz`, zlib.gzipSync(JSON.stringify({ mappings })));
    }
    return root;
  }

  it("needs both release ids and both releases' files", async () => {
    expect(String((await runScript(script, { cwd: folderWith({}), args: ["withheld", "a"] })).error)).toContain("Usage: next.mjs withheld");
    const run = await runScript(script, { cwd: folderWith({}), args: ["withheld", "a", "b"] });
    expect(String(run.error)).toContain("run npm run release:fetch -- a");
  });

  it("passes when every served mapping is still served, or was withdrawn on purpose", async () => {
    const root = releases(
      [mapping("m1", "active"), mapping("m2", "active"), mapping("m3", "active"), mapping("m4", "needs_review")],
      [mapping("m1", "active"), mapping("m2", "withdrawn")],
      [{ id: "m3", status: "excluded" }, { id: "other", status: "source_checked" }],
    );
    const run = await runScript(script, { cwd: root, args: ["withheld", "a", "b"] });
    expect(run.code).toBeNull();
    expect(run.out).toBe("No use-case mapping that a serves is withheld or dropped by b.");
  });

  it("exits 4 naming a mapping now withheld and one dropped without a withdrawn judgement", async () => {
    const root = releases([mapping("m1", "active"), mapping("m2", "active")], [mapping("m1", "needs_review")]);
    const run = await runScript(script, { cwd: root, args: ["withheld", "a", "b"] });
    expect(run.code).toBe(4);
    expect(run.out).toContain("::error::b withholds 2 use-case mappings that a serves: m1 (stale); m2 (missing from the release without a withdrawn judgement)");
  });

  it("treats a release without use cases as serving none", async () => {
    const run = await runScript(script, { cwd: releases(null, null), args: ["withheld", "a", "b"] });
    expect(run.code).toBeNull();
  });
});

describe("release/next.mjs pending", () => {
  function pair(nextRecords: string, receipts: Record<string, string> = {}) {
    const root = folderWith({
      "data/omics/releases/a.json": JSON.stringify({ released_at: "2026-01-01" }),
      "data/omics/releases/b.json": JSON.stringify({ released_at: "2026-02-02" }),
      "data/omics/releases/a/records.jsonl": '{"release":"a","at":"2026-01-01"}\n',
      "data/omics/releases/b/records.jsonl": nextRecords,
      ...receipts,
    });
    write(root, "data/omics/releases/a/catalogue.json.gz", zlib.gzipSync('{"release_id":"a"}\n'));
    write(root, "data/omics/releases/b/catalogue.json.gz", zlib.gzipSync('{"release_id":"b"}\n'));
    return root;
  }
  const renamed = '{"release":"b","at":"2026-02-02"}\n';

  it("needs both ids and both releases' files", async () => {
    expect(String((await runScript(script, { cwd: folderWith({}), args: ["pending"] })).error)).toContain("Usage: next.mjs pending");
    const root = pair(renamed);
    fs.rmSync(path.join(root, "data/omics/releases/a"), { recursive: true });
    expect(String((await runScript(script, { cwd: root, args: ["pending", "a", "b"] })).error)).toContain("The files of a are not in");
  });

  it("exits 3 for the same release under a new name and date", async () => {
    const run = await runScript(script, { cwd: pair(renamed), args: ["pending", "a", "b"] });
    expect(run.code).toBe(3);
    expect(run.out).toBe("Release b only renames a; nothing to release.");
  });

  it("names the files that changed", async () => {
    const run = await runScript(script, { cwd: pair('{"release":"b","at":"2026-02-02","new":1}\n'), args: ["pending", "a", "b"] });
    expect(run.code).toBeNull();
    expect(run.out).toBe("Release b changes 1 file(s) against a: records.jsonl");
  });

  it("releases unchanged records under a new serving contract, and not under the same one", async () => {
    const receipts = (built: number) => ({
      "published.json": JSON.stringify({ serving_contract_version: 1 }),
      "public/serving/catalogue-b.json": JSON.stringify({ serving_contract_version: built }),
    });
    const newer = await runScript(script, { cwd: pair(renamed, receipts(2)), args: ["pending", "a", "b", "published.json"] });
    expect(newer.code).toBeNull();
    expect(newer.out).toBe("Release b has the same records as a but serving contract 2 instead of 1.");
    const same = await runScript(script, { cwd: pair(renamed, receipts(1)), args: ["pending", "a", "b", "published.json"] });
    expect(same.code).toBe(3);
    const absent = await runScript(script, { cwd: pair(renamed), args: ["pending", "a", "b", "published.json"] });
    expect(absent.code).toBe(3);
  });
});
