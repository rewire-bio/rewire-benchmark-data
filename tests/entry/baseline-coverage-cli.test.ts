import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { gzipSync } from "node:zlib";
import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import { writeBaselineAudit } from "../../scripts/omics/baseline-coverage";
import { runScript } from "../helpers/run-script";

/** The audit of a small catalogue, written to a temporary folder: what the command writes, what it
 * refuses, and that it never overwrites an audit already published. */
const script = path.resolve("scripts/omics/baseline-coverage.ts");
const catalogue = (releaseId = "2026-09-20-b2596bdf5206") =>
  Buffer.from(
    JSON.stringify({
      schema_version: "1.1",
      release_id: releaseId,
      released_at: "2026-09-20T14:44:11Z",
      coverage: {},
      records: [
        { id: "prot", kind: "protocol", name: "prot", description: "", status: "source_checked", facets: {}, source_ids: ["source"], links: [], attributes: {} },
        { id: "source", kind: "source", name: "source", description: "", status: "source_checked", facets: {}, source_ids: [], links: [], attributes: { url: "https://example.org/source" } },
      ],
    }),
  );
const folder = () => fs.mkdtempSync(path.join(os.tmpdir(), "baseline-audit-"));
const sha = (bytes: Buffer) => createHash("sha256").update(bytes).digest("hex");

describe("writeBaselineAudit", () => {
  it("writes the audit files under the release id and returns the manifest", () => {
    const dir = folder();
    fs.writeFileSync(path.join(dir, "catalogue.json"), catalogue());
    const manifest = writeBaselineAudit(path.join(dir, "catalogue.json"), path.join(dir, "out"), "prospective_review", sha(catalogue()));
    expect(manifest).toMatchObject({ release_id: "2026-09-20-b2596bdf5206", publication_status: "prospective_review", catalogue_sha256: sha(catalogue()) });
    const written = fs.readdirSync(path.join(dir, "out/2026-09-20-b2596bdf5206")).sort();
    expect(written).toEqual(["coverage.json", "manifest.json", "model-evaluation-matrix.csv", "protocol-baselines.csv", "sources.csv", "sources.json", "suite-coverage.csv"]);
    expect(JSON.parse(fs.readFileSync(path.join(dir, "out/2026-09-20-b2596bdf5206/manifest.json"), "utf8"))).toEqual(manifest);
  });

  it("reads a gzipped catalogue, and writing the same audit twice changes nothing", () => {
    const dir = folder();
    fs.writeFileSync(path.join(dir, "catalogue.json.gz"), gzipSync(catalogue()));
    const first = writeBaselineAudit(path.join(dir, "catalogue.json.gz"), path.join(dir, "out"));
    const again = writeBaselineAudit(path.join(dir, "catalogue.json.gz"), path.join(dir, "out"));
    expect(first.publication_status).toBe("published_release");
    expect(again).toEqual(first);
  });

  it("refuses a catalogue with another checksum, a release id of the wrong form, and a change to a written audit", () => {
    const dir = folder();
    fs.writeFileSync(path.join(dir, "catalogue.json"), catalogue());
    expect(() => writeBaselineAudit(path.join(dir, "catalogue.json"), path.join(dir, "out"), "published_release", "0".repeat(64))).toThrow("Catalogue checksum mismatch");
    fs.writeFileSync(path.join(dir, "odd.json"), catalogue("next"));
    expect(() => writeBaselineAudit(path.join(dir, "odd.json"), path.join(dir, "out"))).toThrow("Invalid release ID");
    writeBaselineAudit(path.join(dir, "catalogue.json"), path.join(dir, "out"));
    fs.writeFileSync(path.join(dir, "out/2026-09-20-b2596bdf5206/sources.csv"), "edited\n");
    expect(() => writeBaselineAudit(path.join(dir, "catalogue.json"), path.join(dir, "out"))).toThrow(/Audit conflict: .*sources\.csv; change the audit version\/output location/);
  });
});

describe("the baseline coverage command", () => {
  it("prints the manifest of the audit it wrote", async () => {
    const dir = folder();
    fs.writeFileSync(path.join(dir, "catalogue.json"), catalogue());
    const run = await runScript(script, { args: ["--source", path.join(dir, "catalogue.json"), "--output", path.join(dir, "out"), "--publication-status", "prospective_review", "--sha256", sha(catalogue())] });
    expect(run.error).toBeNull();
    expect(JSON.parse(run.out)).toMatchObject({ release_id: "2026-09-20-b2596bdf5206", publication_status: "prospective_review" });
    const published = await runScript(script, { args: ["--source", path.join(dir, "catalogue.json"), "--output", path.join(dir, "published")] });
    expect(JSON.parse(published.out).publication_status).toBe("published_release");
  });

  it("refuses an option it does not have, an option without a value, and a status it does not know", async () => {
    const usage = "Use --source FILE --output DIR --publication-status published_release|prospective_review --sha256 EXPECTED";
    expect(String((await runScript(script, { args: ["--to", "x"] })).error)).toContain(usage);
    expect(String((await runScript(script, { args: ["--source"] })).error)).toContain(usage);
    expect(String((await runScript(script, { args: ["--publication-status", "draft"] })).error)).toContain("Invalid publication status");
  });
});
