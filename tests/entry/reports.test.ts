import fs from "node:fs";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";
import { modelEvaluationAudit } from "../../scripts/omics/audit-model-evaluations";
import { fixture } from "../fixtures/catalogue";
import { folderWith, runScript } from "../helpers/run-script";

const files = vi.hoisted(() => ({ fetched: [] as string[] }));
vi.mock("../../scripts/release/files", () => ({
  verifyPackage: () => ({ sources: 3, releaseId: "r1" }),
  newestPublished: async () => "newest",
  fetchRelease: async (id: string) => {
    files.fetched.push(id);
    if (id === "gone") throw new Error("no such release");
    return { assets: 1, tar: 2, kept: 3 };
  },
}));

describe("audit-model-evaluations.ts", () => {
  it("says for each model whether results reach it", () => {
    const audit = modelEvaluationAudit(fixture());
    const row = audit.rows.find((r) => r.record_id === "model-one")!;
    expect(row.coverage_status).toBe("linked_evaluations");
    expect(row.metric_rows).toBe(1);
    expect(row.source_ids).toEqual(["source-one"]);
    expect(audit.counts.model.with_evaluations).toBeGreaterThan(0);
  });

  it("writes the two tables and a summary naming the catalogue it read", async () => {
    const root = folderWith({ "catalogue.json": JSON.stringify(fixture()) });
    const run = await runScript("scripts/omics/audit-model-evaluations.ts", { cwd: root, args: ["catalogue.json", "out"] });
    expect(run.error).toBeNull();
    expect(JSON.parse(run.out).model.records).toBeGreaterThan(0);
    expect(fs.readdirSync(path.join(root, "out")).sort()).toEqual(["all-model-entities.csv", "model-pages.csv", "summary.json"]);
    const summary = JSON.parse(fs.readFileSync(path.join(root, "out/summary.json"), "utf8"));
    expect(summary.catalogue_sha256).toMatch(/^[0-9a-f]{64}$/);
    expect(summary.rows).toBeUndefined();
  });
});

describe("licence/counts.ts", () => {
  it("prints every figure from the store, the tiers adding up to the sources", async () => {
    const run = await runScript("scripts/licence/counts.ts");
    expect(run.error).toBeNull();
    const figure = (label: string) => Number(run.out.split("\n").find((line) => line.startsWith(label))!.slice(label.length).trim().split(/\s+/)[0]);
    const sources = figure("source records");
    expect(sources).toBeGreaterThan(1000);
    expect(figure("carrying a licence string") + figure("carrying none")).toBe(sources);
    const tiers = run.out.split("sources by tier\n")[1].split("\n  publication resting")[0].split("\n");
    expect(tiers.reduce((total, line) => total + Number(line.trim().split(/\s+/)[1]), 0)).toBe(sources);
    expect(run.out).toContain("licence triage queue");
  });
});

describe("release/files-cli.ts", () => {
  const script = "scripts/release/files-cli.ts";

  it("verifies the package", async () => {
    const run = await runScript(script, { args: ["verify"] });
    expect(run.out).toContain("Verified 3 release files for r1");
  });

  it("fetches the named release, or the newest published one", async () => {
    const named = await runScript(script, { args: ["fetch", "r9"] });
    expect(named.out).toContain("Release r9 files in data/omics/releases/r9/: 1 from release assets, 2 from its tar, 3 already present.");
    await runScript(script, { args: ["fetch"] });
    expect(files.fetched).toEqual(["r9", "newest"]);
  });

  it("prints the reason and fails on an unknown command or a failed fetch", async () => {
    const unknown = await runScript(script, { args: ["nothing"] });
    expect(unknown.code).toBe(1);
    expect(unknown.err).toContain("Usage: tsx scripts/release/files-cli.ts verify | fetch [release-id]");
    const failed = await runScript(script, { args: ["fetch", "gone"] });
    expect(failed.code).toBe(1);
    expect(failed.err).toBe("no such release");
  });
});
