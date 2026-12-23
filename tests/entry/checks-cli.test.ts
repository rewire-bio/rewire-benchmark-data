import fs from "node:fs";
import path from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { folderWith, runScript } from "../helpers/run-script";

/** The store's records are stood in by a handful, so these tests cover the command: the report it
 * writes, the baseline it writes, and what it says against a baseline. The checks are the real ones
 * and read the committed vocabularies. */
const m = vi.hoisted(() => ({ records: [] as any[] }));
vi.mock("../../scripts/omics/records", () => ({ readKind: (kind: string) => m.records.filter((record) => record.kind === kind) }));

const repo = path.resolve(".");
const source = (id: string, url: string) => ({ id, kind: "source", name: id, status: "source_checked", source_ids: [], links: [], attributes: { url, artifact_sha256: "a".repeat(64) } });

/** A working folder with the vocabularies the checks read. */
function folder(files: Record<string, string> = {}): string {
  const root = folderWith({ "data/omics/.keep": "", ...files });
  fs.symlinkSync(path.join(repo, "data/vocab"), path.join(root, "data/vocab"));
  return root;
}
const checks = (cwd: string, args: string[], env: Record<string, string | undefined> = {}) =>
  runScript(path.join(repo, "scripts/omics/checks/cli.ts"), { cwd, args, env: { CHECKS_BASELINE: undefined, CHECKS_RATCHET: undefined, ...env } });

beforeEach(() => {
  // Two sources holding the same artifact at the same address: one finding of the duplicate check.
  m.records = [source("source-a", "https://example.org/paper.pdf"), source("source-b", "https://example.org/paper.pdf")];
});

describe("npm run checks", () => {
  it("refuses a ratchet mode it does not have", async () => {
    const { ratchetMode } = await import("../../scripts/omics/checks/cli");
    expect(() => ratchetMode({ CHECKS_RATCHET: "strict" })).toThrow('CHECKS_RATCHET must be "selective", "report", or "blocking", not "strict".');
    expect(ratchetMode({ CHECKS_RATCHET: "" })).toBe("selective");
    expect(ratchetMode({ CHECKS_RATCHET: "report" })).toBe("report");
  });

  it("writes one row per finding and says there is no baseline yet", async () => {
    const cwd = folder();
    const run = await checks(cwd, ["report", "--date", "2026-12-23"]);
    const report = fs.readFileSync(path.join(cwd, "maintenance/reports/checks-2026-12-23.tsv"), "utf8").trim().split("\n");
    expect(run.out).toContain(`total findings: ${report.length - 1}`);
    expect(run.out).toMatch(new RegExp(`${report.length - 1} findings written to maintenance/reports/checks-2026-12-23\\.tsv in \\d+\\.\\d s`));
    expect(run.out).toContain("No data/omics/checks-baseline.json yet; run npm run checks -- baseline to write one.");
    expect(run.out).toMatch(/^C1 .*: \d+$/m);
    expect(run.out).toMatch(/^ {4}\S+: \d+$/m);
    expect(run.out).toMatch(/^ {4}\(\S+: \d+\)$/m);
  });

  it("writes the baseline, then finds a run equal to it, below it and above it", async () => {
    const cwd = folder();
    const written = await checks(cwd, ["baseline", "--date", "2026-12-23", "--commit", "abc123"]);
    expect(written.out).toContain("Wrote data/omics/checks-baseline.json.");
    const baseline = JSON.parse(fs.readFileSync(path.join(cwd, "data/omics/checks-baseline.json"), "utf8"));
    expect(baseline).toMatchObject({ commit: "abc123", run_date: "2026-12-23", store: { records: 2, sources: 2, results: 0 } });
    expect(baseline.total_findings).toBeGreaterThan(0);
    expect(baseline.note).toContain("Advisory counts");

    const equal = await checks(cwd, ["report"]);
    expect(equal.out).toContain("No count above data/omics/checks-baseline.json (ratchet mode: selective).");
    expect(equal.out).toContain("Counts equal data/omics/checks-baseline.json.");
    expect(fs.readdirSync(path.join(cwd, "maintenance/reports")).some((name) => /^checks-\d{4}-\d{2}-\d{2}\.tsv$/.test(name))).toBe(true);

    m.records = [m.records[0]];
    const below = await checks(cwd, ["report"]);
    expect(below.out).toMatch(/Below data\/omics\/checks-baseline\.json on \d+ counts; lower the baseline in the same PR\./);

    // A second pair at another address is a second group, so the count rises.
    m.records = ["a", "b"].map((id) => source(`source-${id}`, "https://example.org/paper.pdf")).concat(["c", "d"].map((id) => source(`source-${id}`, "https://example.org/other.pdf")));
    const above = await checks(cwd, ["report"]);
    expect(above.out).toMatch(/\d+ counts? above data\/omics\/checks-baseline\.json \(ratchet mode: selective\)\./);
    expect(above.out).not.toContain("Counts equal");
  });

  it("writes the baseline where it is told to, with the blocking wording in blocking mode, and no commit where none is given", async () => {
    const cwd = folder();
    const run = await checks(cwd, ["baseline"], { CHECKS_BASELINE: "elsewhere/baseline.json", CHECKS_RATCHET: "blocking" });
    expect(run.out).toContain("Wrote elsewhere/baseline.json.");
    const baseline = JSON.parse(fs.readFileSync(path.join(cwd, "elsewhere/baseline.json"), "utf8"));
    expect(baseline.commit).toBe("");
    expect(baseline.note).toContain("Two ways forward");
  });

  it("prints its usage for anything else", async () => {
    const run = await checks(folder(), ["tidy"]);
    expect(run.err).toBe("Usage: npm run checks -- report [--date YYYY-MM-DD] | baseline [--date YYYY-MM-DD] [--commit <sha>]");
    expect(run.code).toBe(1);
  });
});
