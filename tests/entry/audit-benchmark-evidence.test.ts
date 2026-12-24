import fs from "node:fs";
import path from "node:path";
import { gunzipSync } from "node:zlib";
import { afterAll, describe, expect, it } from "vitest";
import { currentReleaseDir } from "../helpers/records";
import { folderWith, runScript } from "../helpers/run-script";

/** The benchmark evidence audit as a command: it reads the built catalogue and the floor from the
 * folder it is run in. Here the catalogue is the current release's. */
describe("scripts/omics/audit-benchmark-evidence.ts", () => {
  const catalogue = gunzipSync(fs.readFileSync(`${currentReleaseDir()}/catalogue.json.gz`)).toString();
  const floor = fs.readFileSync("data/omics/benchmark-evidence-floor.json", "utf8");
  const cwd = folderWith({ "public/omics/catalogue.json": catalogue, "data/omics/benchmark-evidence-floor.json": floor });
  afterAll(() => fs.rmSync(cwd, { recursive: true, force: true }));

  it("prints each benchmark's counts and how many have results, and passes the committed floor", async () => {
    const run = await runScript("scripts/omics/audit-benchmark-evidence.ts", { cwd });
    expect(run.error).toBeNull();
    const lines = run.out.split("\n");
    expect(lines[0]).toBe(`Release ${JSON.parse(catalogue).release_id}`);
    expect(lines[1]).toMatch(/^\S+: \d+ evaluations, \d+ metric rows, \d+ charts$/);
    const [, covered, all] = lines.at(-1)!.match(/^(\d+)\/(\d+) benchmarks have linked results\. Missing evidence is not a zero score\.$/)!;
    expect(Number(all)).toBe(lines.length - 2);
    expect(Number(covered)).toBeGreaterThanOrEqual(JSON.parse(floor).covered);
  }, 120_000);

  it("fails when fewer benchmarks have results than the floor says", async () => {
    fs.writeFileSync(path.join(cwd, "data/omics/benchmark-evidence-floor.json"), JSON.stringify({ covered: 100000 }));
    const run = await runScript("scripts/omics/audit-benchmark-evidence.ts", { cwd });
    expect(String(run.error)).toContain("Benchmark coverage regressed");
  }, 120_000);
});
