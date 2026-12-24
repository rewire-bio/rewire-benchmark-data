import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { buildRelease } from "../../scripts/omics/release";
import { auditFiles } from "../../scripts/omics/audit/release";
import { auditTarget, type AuditCheck } from "../../shared/omics/audit";
import { mappingEvidenceHash, type UseCaseInputs } from "../../shared/omics/use-cases";
import type { RecordEntry } from "../../scripts/omics/schema";
import { folderWith, runScript } from "../helpers/run-script";
import { openPreparedCatalogue } from "../../shared/omics/prepared-catalogue";

/** `npm run serving:build` on a two-record release in a temporary folder: the prepared file and
 * its receipt, with and without the use cases, audit history and discrepancies of the release. */
const { DatabaseSync } = process.getBuiltinModule("node:sqlite");
const repo = path.resolve(".");
const script = path.join(repo, "scripts/serving/sqlite.ts");

function release() {
  const base = { description: "Synthetic release fixture", status: "source_checked" as const, facets: {}, source_ids: [], links: [], attributes: {} };
  const records: RecordEntry[] = [
    { ...base, id: "test-source", kind: "source", name: "Source", attributes: { url: "https://example.org/source", retrieved_at: "2026-09-25T00:00:00Z", version: "1" } },
    { ...base, id: "test-protocol", kind: "protocol", name: "Protocol", source_ids: ["test-source"] },
  ];
  const review = { method: "automated_source_review" as const, actor: "Test fixture", reviewed_at: "2026-09-25T00:00:00Z", note: "Synthetic evidence; no scientific claim." };
  const inputs: UseCaseInputs = {
    schema_version: "1.0",
    use_cases: [{
      id: "test-case", slug: "test-case", title: "Fixture", question: "Which evidence exists?",
      area: "test", contexts: ["research"], search_terms: [], intended_users: ["Test"],
      decision: "Inspect evidence", inputs: ["Public fixture"], output: "Scope", setting: "Synthetic",
      exclusions: [], clinical_scope: "No clinical evidence", evidence_gaps: ["No measurements"],
      citations: [{ source_id: "test-source", locator: "Scope" }], review, planned_work: [],
    }],
    mappings: [{
      id: "test-mapping", use_case_id: "test-case", lifecycle: "active", revision: 1,
      reason: "Initial review", protocol_id: "test-protocol", evaluation_ids: [], endpoint: "Test endpoint",
      relevance: "proxy", rationale: "Synthetic scope", constraints: [], limitations: ["No measurements"],
      citations: [{ source_id: "test-source", locator: "Scope" }], review, evidence_sha256: "0".repeat(64),
    }],
  };
  const snapshot = { schema_version: "1.1", release_id: "2026-09-25-000000000000", released_at: "2026-09-25T00:00:00Z", coverage: {}, records };
  inputs.mappings[0].evidence_sha256 = mappingEvidenceHash(snapshot, inputs.use_cases[0], inputs.mappings[0]);
  return buildRelease(records, "2026-09-25T00:00:00Z", { entity_schema_version: "1.1" }, false, inputs);
}

function audit() {
  const record = { id: "test-protocol", attributes: {} };
  const check: AuditCheck = {
    id: "check-one", run_id: "run-one", record_id: record.id, record_kind: "protocol", record_name: "Protocol",
    field_paths: ["$record"], target_sha256: auditTarget(record, ["$record"]), category: "structure", outcome: "supported",
    checked_at: "2026-09-25", source_ids: [], evidence_row_ids: [], source_locators: [], source_hashes: [], receipt_ids: [],
    explanation: "A bounded check", prior_check_ids: [],
  };
  return auditFiles({
    schema_version: "1.0",
    runs: [{
      id: "run-one", baseline_release_id: "release-one", inventory_sha256: "a".repeat(64), started_at: "2026-09-25", completed_at: "2026-09-25",
      reviewer: "test", review_method: "automated", verifier_revision: "test", scope: "test", limitations: [], record_count: 1, check_count: 1,
    }],
    checks: [check],
    resolutions: [],
  }).files;
}

/** A working folder holding the release as `release:fetch` leaves it, with the code beside it:
 * the command hashes its own source files by their path from the repository root. */
function folder(built: ReturnType<typeof release>, extra: Record<string, string> = {}): string {
  const cwd = folderWith({ "public/omics/catalogue.json": JSON.stringify(built.snapshot), ...extra });
  for (const name of ["scripts", "shared", "lib"]) fs.symlinkSync(path.join(repo, name), path.join(cwd, name));
  return cwd;
}
const prepared = (cwd: string, id: string) => {
  const db = new DatabaseSync(path.join(cwd, `public/serving/catalogue-${id}.sqlite`), { readOnly: true });
  const count = (table: string) => (db.prepare(`SELECT COUNT(*) AS n FROM ${table}`).get() as { n: number }).n;
  const counts = { use_cases: count("use_case_entries"), audit_checks: count("audit_checks") };
  db.close();
  return counts;
};

describe("npm run serving:build", () => {
  const built = release();
  const id = built.snapshot.release_id;

  it("prepares a release that has no use cases, audit history or discrepancies, and says it serves none", async () => {
    const cwd = folder(built);
    const run = await runScript(script, { cwd });
    expect(run.error).toBeNull();
    expect(run.err).toBe(`No discrepancies for ${id}; the prepared file will serve none`);
    const receipt = JSON.parse(fs.readFileSync(path.join(cwd, `public/serving/catalogue-${id}.json`), "utf8"));
    const bytes = fs.readFileSync(path.join(cwd, `public/serving/catalogue-${id}.sqlite`));
    expect(receipt).toMatchObject({ release_id: id, file: `catalogue-${id}.sqlite`, bytes: bytes.length });
    expect(receipt.sha256).toMatch(/^[a-f0-9]{64}$/);
    expect(receipt.generator_sha256).toMatch(/^[a-f0-9]{64}$/);
    expect(receipt).not.toHaveProperty("discrepancies_sha256");
    expect(run.out).toMatch(new RegExp(`^Prepared ${id}: \\d+ MB in \\d+ s, sha256 ${receipt.sha256}$`));
    expect(prepared(cwd, id)).toEqual({ use_cases: 0, audit_checks: 0 });
  });

  it("carries the release's use cases, audit history and discrepancies into the prepared file", async () => {
    const findings = JSON.stringify({ release_id: id, schema_version: 4, discrepancies: [] });
    const releaseFiles = Object.fromEntries(
      Object.entries({ "use-cases.json": built.files["use-cases.json"], ...audit() }).map(([name, text]) => [`public/omics/releases/${id}/${name}`, text]),
    );
    const cwd = folder(built, { ...releaseFiles, "public/kg/discrepancies.json": findings });
    const run = await runScript(script, { cwd, args: ["--require-discrepancies"] });
    expect(run.error).toBeNull();
    expect(run.err).toBe("");
    const receipt = JSON.parse(fs.readFileSync(path.join(cwd, `public/serving/catalogue-${id}.json`), "utf8"));
    expect(receipt.discrepancies_sha256).toMatch(/^[a-f0-9]{64}$/);
    expect(receipt.counts.use_case_entries).toBeGreaterThan(0);
    const counts = prepared(cwd, id);
    expect(counts.use_cases).toBe(receipt.counts.use_case_entries);
    expect(counts.audit_checks).toBe(1);

    // npm run serving:parity on the same folder: the prepared file answers as the live engine
    // does, use cases and discrepancies included.
    const parity = await runScript(path.join(repo, "scripts/serving/parity.ts"), { cwd });
    expect(parity.error).toBeNull();
    expect(parity.out).toMatch(/^Prepared release matches the live query engine: \d+ checks\.\nPrepared discrepancies match the knowledge-graph build: \d+ checks\.$/);
  });

  it("answers the summaries, kind lists, audit checks and use case results from the prepared file", async () => {
    const releaseFiles = Object.fromEntries(
      Object.entries({ "use-cases.json": built.files["use-cases.json"], ...audit() }).map(([name, text]) => [`public/omics/releases/${id}/${name}`, text]),
    );
    const cwd = folder(built, releaseFiles);
    expect((await runScript(script, { cwd })).error).toBeNull();
    const catalogue = openPreparedCatalogue(path.join(cwd, `public/serving/catalogue-${id}.sqlite`));
    expect(catalogue.homeSummary()).toMatchObject({ records: 2 });
    expect(catalogue.baselineAudit()).toBeTruthy();
    expect(catalogue.evidenceSummary()).toMatchObject({ rows: expect.any(Number) });
    expect(catalogue.recordsOfKind("protocol").map((record) => record.id)).toEqual(["test-protocol"]);
    expect(JSON.stringify(catalogue.evidence({ id: "no-such-record" } as never))).toContain("[]");
    expect(catalogue.verifiedAssociation("test-protocol", "evaluates", "test-source")).toBe(false);
    const checks = catalogue.auditChecks({ release_id: id, record_id: "test-protocol" });
    expect(JSON.stringify(checks)).toContain("check-one");
    expect(JSON.stringify(catalogue.auditChecks({ release_id: id, record_id: "test-source" }))).not.toContain("check-one");
    const cases = catalogue.useCases();
    expect(cases.get({ slug: "no-such-case" } as never)).toBeNull();
    expect(JSON.stringify(cases.evaluationResults({ mapping_id: "test-mapping", evaluation_id: "none" } as never))).not.toContain("result_id");
    catalogue.close();
  });

  it("checks a prepared file that has no use cases or discrepancies against the live engine alone", async () => {
    const cwd = folder(built);
    expect((await runScript(script, { cwd })).error).toBeNull();
    const parity = await runScript(path.join(repo, "scripts/serving/parity.ts"), { cwd });
    expect(parity.error).toBeNull();
    expect(parity.out).toMatch(/^Prepared release matches the live query engine: \d+ checks\.$/);
  });

  it("refuses to build without this release's discrepancies when they are required", async () => {
    const other = JSON.stringify({ release_id: "2026-01-01-aaaaaaaaaaaa", schema_version: 4, discrepancies: [] });
    for (const extra of [{}, { "public/kg/discrepancies.json": other }] as Record<string, string>[]) {
      const run = await runScript(script, { cwd: folder(built, extra), args: ["--require-discrepancies"] });
      expect(String(run.error)).toContain(`No discrepancies for ${id} in public/kg/discrepancies.json; run npm run kg:bundle first`);
    }
  });

  it("leaves the use cases out when the release names none", async () => {
    const plain = buildRelease(built.snapshot.records as RecordEntry[], "2026-09-25T00:00:00Z", { entity_schema_version: "1.1" });
    const cwd = folder(plain, { [`public/omics/releases/${plain.snapshot.release_id}/use-cases.json`]: built.files["use-cases.json"] });
    expect((await runScript(script, { cwd })).error).toBeNull();
    expect(prepared(cwd, plain.snapshot.release_id).use_cases).toBe(0);
  });
});
