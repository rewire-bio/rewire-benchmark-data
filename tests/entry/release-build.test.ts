import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fixture } from "../fixtures/catalogue";
import { fixture as useCaseFixture, reviewedInputs } from "../fixtures/use-case";
import { folderWith, runScript } from "../helpers/run-script";

/** The store, the research inputs and the reviewed use cases are stood in, so these tests cover
 * the release command: what it reads from the working folder, what it declares in the coverage,
 * and the files it writes. The release itself is built by the real builder. */
const m = vi.hoisted(() => ({
  records: [] as any[],
  research: undefined as any,
  useCases: undefined as any,
  copies: [] as unknown[],
  baseline: 0,
  validated: [] as any[],
  lenient: false,
  budget: 0,
}));
// Two fixtures here are smaller than a record the schema accepts (a stand-in profile, a bare
// evaluation), so the record rules are switched off for the tests that use them.
vi.mock("../../scripts/omics/schema", async (original) => {
  const real = await original<typeof import("../../scripts/omics/schema")>();
  return { ...real, validateRecords: (records: any) => (m.lenient ? undefined : real.validateRecords(records)) };
});
vi.mock("../../shared/omics/use-cases", async (original) => {
  const real = await original<typeof import("../../shared/omics/use-cases")>();
  return { ...real, get MAX_USE_CASE_BYTES() { return m.budget || real.MAX_USE_CASE_BYTES; } };
});
vi.mock("../../scripts/omics/records", () => ({
  loadRecords: () => m.records,
  storeDigests: () => [{ file: "data/entities/models.jsonl", sha256: "0".repeat(64) }],
}));
vi.mock("../../scripts/omics/research-release", async (original) => ({
  ...(await original<typeof import("../../scripts/omics/research-release")>()),
  loadResearchInputs: () => m.research,
  researchInputFiles: ["data/research/manifests.json", "data/research/absent.json"],
}));
vi.mock("../../scripts/omics/use-cases", async (original) => ({
  ...(await original<typeof import("../../scripts/omics/use-cases")>()),
  loadUseCases: () => m.useCases,
  useCaseInputFiles: () => ["data/omics/use-cases/review.json"],
  writeUseCaseSourceCopies: (files: unknown) => m.copies.push(files),
}));
vi.mock("../../scripts/omics/baseline-coverage", () => ({ writeBaselineAudit: () => (m.baseline += 1) }));
vi.mock("../../shared/omics/validation", () => ({ validateSnapshot: (snapshot: unknown) => m.validated.push(snapshot) }));
vi.mock("../../scripts/omics/audit-benchmark-evidence", () => ({
  benchmarkCoverage: () => [{ results: 2, charts: 1 }, { results: 0, charts: 0 }],
}));
vi.mock("../../shared/omics/benchmark-coverage", () => ({ benchmarkCoverage: (snapshot: any) => ({ release: snapshot.release_id }) }));

const SOURCE = "# A reviewed source\n";
const SOURCE_NAME = `use-case-source-${crypto.createHash("sha256").update(SOURCE).digest("hex")}.md`;
const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const GENERATORS = [
  "shared/omics/research.ts",
  "shared/omics/research-integrity.ts",
  "scripts/omics/research-release.ts",
  "scripts/kg/contradictions.py",
  "data/ontology/discrepancy-rules.json",
  "shared/omics/evidence-table.ts",
  "shared/omics/run-recipe.ts",
  "shared/omics/profile-schema.ts",
  "shared/omics/private-fields.ts",
];

/** A working folder holding the release config and the generator files the command digests. */
function folder(more: Record<string, string> = {}): string {
  return folderWith({
    "data/omics/release-config.json": JSON.stringify({ released_at: "2026-12-23T00:00:00Z", changelog: ["A note"] }),
    "public/omics/.keep": "",
    ...Object.fromEntries(GENERATORS.map((file) => [file, fs.readFileSync(path.join(repo, file), "utf8")])),
    ...more,
  });
}

const build = (cwd: string) => runScript(path.join(repo, "scripts/omics/release.ts"), { cwd });

beforeEach(() => {
  m.records = fixture().records;
  m.research = undefined;
  m.useCases = undefined;
  m.copies = [];
  m.baseline = 0;
  m.validated = [];
  m.lenient = false;
  m.budget = 0;
});

describe("the release builder's use-case rules", () => {
  it("wants the reviewed inputs with any source bytes, and the declared digests to match", async () => {
    const { buildRelease } = await import("../../scripts/omics/release");
    const records = fixture().records;
    const at = "2026-12-23T00:00:00Z";
    expect(() => buildRelease(records, at, {}, false, undefined, { "use-cases/a.md": "a" })).toThrow("Use-case sources require declared use cases");
    expect(() => buildRelease(records, at, { use_case_sources: {} })).toThrow("Declared use-case sources require reviewed bytes");
    expect(() => buildRelease(records, at, { use_cases: {} })).toThrow("Declared use cases require reviewed inputs");

    const { snapshot, useCase, draftMapping } = useCaseFixture();
    const inputs = reviewedInputs(snapshot, [useCase], [draftMapping]);
    const v11 = { entity_schema_version: "1.1" };
    const sources = { [SOURCE_NAME]: SOURCE };
    expect(() => buildRelease(snapshot.records, at, { ...v11, use_case_sources: [{ file: SOURCE_NAME, sha256: "0".repeat(64) }] }, false, inputs, sources)).toThrow(
      "Use-case source declaration does not match reviewed bytes",
    );
    m.lenient = true;
    m.budget = 10;
    expect(() => buildRelease(snapshot.records, at, v11, false, inputs)).toThrow("Use-case artifact exceeds serving byte budget");
  });
});

describe("npm run omics:release", () => {
  it("builds the release from the store and writes it where the site reads it", async () => {
    const cwd = folder({ "data/omics/search-ledger.jsonl": '{"q":1}\n{"q":2}\n' });
    const run = await build(cwd);
    expect(String(run.error)).toBe("null");
    const manifest = JSON.parse(fs.readFileSync(path.join(cwd, "public/omics/manifest.json"), "utf8"));
    const id = manifest.release_id;
    expect(id).toMatch(/^2026-12-23-[0-9a-f]{12}$/);
    expect(run.out).toContain(`Omics ${id}: ${m.validated[0].records.length} public records; `);
    expect(manifest.changelog).toEqual(["A note"]);
    expect(manifest.coverage).toMatchObject({ entity_schema_version: "1.1", search_entries: 2, run_instructions: { guides: 0 } });
    expect(manifest.coverage.changelog).toBeUndefined();
    expect(manifest.coverage.profile_coverage).toBeUndefined();
    expect(manifest.coverage.research_generator_sha256).toBeUndefined();
    expect(manifest.coverage.source_inputs).toContainEqual({ file: "data/entities/models.jsonl", sha256: "0".repeat(64) });
    expect(manifest.coverage.source_inputs).toContainEqual({ file: "data/omics/use-cases/review.json", sha256: null });
    expect(manifest.coverage.source_inputs.find((entry: any) => entry.file === "data/omics/search-ledger.jsonl").sha256).toMatch(/^[0-9a-f]{64}$/);
    expect(manifest.coverage.source_inputs.some((entry: any) => entry.file === "data/research/absent.json")).toBe(false);

    const archive = path.join(cwd, "public/omics/releases", id);
    expect(fs.readdirSync(archive).sort()).toEqual(expect.arrayContaining(["catalogue.json", "manifest.json", "records.jsonl"]));
    expect(fs.readFileSync(path.join(cwd, "public/omics/catalogue.json"), "utf8")).toBe(fs.readFileSync(path.join(archive, "catalogue.json"), "utf8"));
    expect(JSON.parse(fs.readFileSync(path.join(cwd, `public/omics/coverage/${id}.json`), "utf8"))).toEqual({ release: id });
    expect(m.baseline).toBe(1);
    expect(m.copies).toEqual([]);

    // The same store builds the same release, and a release already written is left as it is.
    expect((await build(cwd)).error).toBeNull();
    fs.writeFileSync(path.join(archive, "records.jsonl"), "changed\n");
    expect(String((await build(cwd)).error)).toContain(`Attempt to overwrite immutable release ${path.join("public/omics/releases", id, "records.jsonl")}`);
  });

  it("counts the profiles it publishes, with no ledger and no notes", async () => {
    const cwd = folder({ "data/omics/release-config.json": JSON.stringify({ released_at: "2026-12-23T00:00:00Z" }) });
    const profile = (coverage: string, facts: object[]) => ({ coverage, facts });
    m.lenient = true;
    m.records[1].attributes.profile = profile("reviewed", [{ status: "source_checked" }, { status: "" }]);
    m.records[2].attributes.profile = profile("limited", [{ status: "unreported" }]);
    m.records[2].attributes.run_documentation = {};
    m.records[1].attributes.run_recipes = [{}, {}];
    const run = await build(cwd);
    expect(run.error).toBeNull();
    const manifest = JSON.parse(fs.readFileSync(path.join(cwd, "public/omics/manifest.json"), "utf8"));
    expect(manifest.changelog).toEqual([]);
    expect(manifest.coverage.search_entries).toBe(0);
    expect(manifest.coverage.profile_coverage).toMatchObject({ total: 2, reviewed: 1, limited: 1 });
    expect(manifest.coverage.profile_coverage.fact_status_counts).toMatchObject({ source_checked: 1, unreported: 1, unclassified: 1 });
    expect(manifest.coverage.benchmark_paper_review).toMatchObject({ date: "2026-12-23", top_level_benchmarks: 2, benchmark_pages_with_results: 1, published_comparison_figures: 1 });
    expect(manifest.coverage.run_recipe_coverage).toMatchObject({ recipes: 2, evaluations_with_verified_recipe_links: 0, official_documentation_or_gap: 1 });
  });

  it("publishes the reviewed use cases and their source copies with the release", async () => {
    const { snapshot, useCase, draftMapping } = useCaseFixture();
    m.records = snapshot.records;
    m.lenient = true;
    m.useCases = { inputs: reviewedInputs(snapshot, [useCase], [draftMapping]), sourceFiles: { [SOURCE_NAME]: SOURCE } };
    const cwd = folder();
    const run = await build(cwd);
    expect(run.error).toBeNull();
    const manifest = JSON.parse(fs.readFileSync(path.join(cwd, "public/omics/manifest.json"), "utf8"));
    expect(Object.keys(manifest.files)).toEqual(expect.arrayContaining(["use-cases.json", SOURCE_NAME]));
    expect(m.copies).toEqual([{ [SOURCE_NAME]: SOURCE }]);
  });

  it("declares the research generator when the release carries research", async () => {
    m.research = { schema_version: "1.0", manifests: [], investigations: [] };
    const cwd = folder();
    const run = await build(cwd);
    expect(run.error).toBeNull();
    const manifest = JSON.parse(fs.readFileSync(path.join(cwd, "public/omics/manifest.json"), "utf8"));
    expect(manifest.coverage.research_generator_sha256).toMatch(/^[0-9a-f]{64}$/);
    expect(manifest.coverage.research_schema_version).toBe("1.0");
  });

  it("refuses a store with no records", async () => {
    m.records = [];
    expect(String((await build(folder())).error)).toContain("No reviewed catalogue records");
  });
});

