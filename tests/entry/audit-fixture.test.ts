import fs from "node:fs";
import path from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { folderWith, runScript } from "../helpers/run-script";

/** The release builder, the audit reader and both serving builders are stood in: these tests
 * cover which checks the fixture takes, the files it hands each builder and its exit code. */
const m = vi.hoisted(() => ({ audits: null as any, bundle: null as any, built: null as any, ran: [] as string[][], differ: false }));
vi.mock("node:child_process", async (original) => ({
  ...(await original<typeof import("node:child_process")>()),
  execFileSync: (command: string, args: string[]) => {
    m.ran.push([command, ...args]);
    if (args[0] === "kb/serving.py") fs.writeFileSync(args[args.indexOf("--out") + 1], "kb file");
    if (args[0] === "kb/tools/compare_serving.py" && m.differ) throw new Error("files differ");
    return "";
  },
}));
vi.mock("../../scripts/omics/release", () => ({ buildRelease: () => ({ snapshot: { release_id: "r1", records: [] } }) }));
vi.mock("../../scripts/omics/audit/release", () => ({
  loadAudits: () => m.audits,
  auditFiles: (bundle: unknown) => {
    m.bundle = bundle;
    return { files: { "audit-index.json": "[]", "audit-runs.json": "[]", "audit-resolutions.json": "[]", "audit-checks-000001.json": '[{"id":"c"}]', "notes.txt": "" } };
  },
}));
vi.mock("../../scripts/serving/sqlite", () => ({
  buildPreparedCatalogue: (input: any) => {
    m.built = input;
    fs.writeFileSync(input.file, "typescript file");
  },
}));

const script = "scripts/serving/audit-fixture.ts";
const check = (id: string, run_id: string, prior_check_ids: string[] = [], record_id = "rec") => ({ id, run_id, prior_check_ids, record_id });

beforeEach(() => {
  m.ran = [];
  m.differ = false;
  m.audits = {
    runs: [{ id: "audit-local-runs-2026-09-20", check_count: 99, record_count: 99 }, { id: "resolutions-run", check_count: 99, record_count: 99 }, { id: "unused-run" }],
    checks: [
      check("whole-1", "audit-local-runs-2026-09-20", ["earlier"]),
      check("whole-2", "audit-local-runs-2026-09-20", [], "rec2"),
      check("earlier", "resolutions-run"),
      check("resolved", "resolutions-run", ["before-resolved"]),
      check("before-resolved", "resolutions-run"),
      check("followup", "resolutions-run"),
      check("left-out", "unused-run"),
    ],
    resolutions: [{ check_ids: ["resolved", "whole-1"], followup_check_ids: ["followup"] }],
  };
});

describe("serving/audit-fixture.ts", () => {
  it("needs an empty directory", async () => {
    expect(String((await runScript(script, { cwd: folderWith({}) })).error)).toContain("Usage: npx tsx scripts/serving/audit-fixture.ts <directory>");
    const full = folderWith({ "out/file": "" });
    expect(String((await runScript(script, { cwd: full, args: ["out"] })).error)).toContain("out is not empty");
  });

  it("takes the whole runs, every resolution's checks and their earlier checks, and builds the file both ways", async () => {
    const root = folderWith({ "out/.keep-out": "" });
    fs.rmSync(path.join(root, "out/.keep-out"));
    const run = await runScript(script, { cwd: root, args: ["out"] });
    expect(run.error).toBeNull();
    expect(run.code).toBeNull();
    expect(m.bundle.checks.map((c: { id: string }) => c.id)).toEqual(["whole-1", "whole-2", "earlier", "resolved", "before-resolved", "followup"]);
    expect(m.bundle.runs).toEqual([
      { id: "audit-local-runs-2026-09-20", check_count: 2, record_count: 2 },
      { id: "resolutions-run", check_count: 4, record_count: 1 },
    ]);
    expect([...m.built.audit.chunks.keys()]).toEqual(["000001"]);
    expect(m.built.file).toBe(path.join("out", "typescript.sqlite"));
    expect(fs.existsSync(path.join(root, "out/release/catalogue.json"))).toBe(true);
    expect(m.ran.map((call) => call[1] === "-c" ? "store" : call[1])).toEqual(["store", "kb/serving.py", "kb/tools/compare_serving.py"]);
    expect(m.ran[2].slice(-2)).toEqual([path.join("out", "typescript.sqlite"), path.join("out", "catalogue-r1.sqlite")]);
    expect(run.out).toMatch(/^Fixture r1: 2 runs, 6 checks, 1 resolutions, 1 check chunks; files [0-9a-f]{12} \(typescript\) and [0-9a-f]{12} \(kb\)$/);
  });

  it("fails when the two files differ", async () => {
    m.differ = true;
    const run = await runScript(script, { cwd: folderWith({}), args: ["new"] });
    expect(run.code).toBe(1);
  });
});
