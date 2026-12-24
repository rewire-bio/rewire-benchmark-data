import { asProcess, runScript } from "./helpers/run-script";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { fixture, reviewedInputs } from "./fixtures/use-case";
import { buildUseCaseArtifact, useCaseDeclaration } from "../shared/omics/use-cases";
import { auditUseCaseCoverage, loadCoverageAudit } from "../scripts/omics/audit-amp-coverage";

describe("use-case coverage audit", () => {
  it("flags a live mapping whose evaluations have no numeric result", () => {
    const { snapshot, useCase, draftMapping } = fixture();
    const audits = auditFixture(snapshot, [useCase], [draftMapping]);
    expect(audits[0].mappings[0].evaluation_ids).toEqual(["eval-1"]);
    expect(audits[0].mappings[0].missing_numeric_evidence).toBe(true);
    expect(audits[0].missing_numeric_evidence).toBe(true);
  });

  it.each(["direct", "proxy"])("flags an active %s mapping with no evaluations", (relevance) => {
    const { snapshot, useCase, draftMapping } = fixture();
    const audits = auditFixture(snapshot, [useCase], [{ ...draftMapping, relevance, evaluation_ids: [] }]);
    expect(audits[0].mappings[0].lifecycle).toBe("active");
    expect(audits[0].mappings[0].evaluation_ids).toEqual([]);
    expect(audits[0].mappings[0].missing_numeric_evidence).toBe(true);
    expect(audits[0].missing_numeric_evidence).toBe(true);
  });

  it("flags an entirely unmapped declared case", () => {
    const { snapshot, useCase } = fixture();
    const audits = auditFixture(snapshot, [useCase], []);
    expect(audits[0].mappings).toEqual([]);
    expect(audits[0].missing_numeric_evidence).toBe(true);
  });

  it("withholds stale evidence and flags the case despite a numeric source result", () => {
    const { snapshot, useCase, draftMapping } = fixture();
    snapshot.records.find((r: any) => r.id === "result-1").attributes.numeric_value = 42;
    const inputs = reviewedInputs(snapshot, [useCase], [draftMapping]);
    snapshot.records.find((r: any) => r.id === "protocol-1").name = "Changed protocol";
    const audits = auditUseCaseCoverage(snapshot, buildUseCaseArtifact(snapshot, inputs), useCaseDeclaration(inputs));
    expect(audits[0].stale_mappings).toBe(1);
    expect(audits[0].mappings[0].evaluation_ids).toEqual([]);
    expect(audits[0].mappings[0].result_ids).toEqual([]);
    expect(audits[0].mappings[0].missing_numeric_evidence).toBe(false);
    expect(audits[0].missing_numeric_evidence).toBe(true);
  });

  it("recognizes active numeric evidence at case level", () => {
    const { snapshot, useCase, draftMapping } = fixture();
    snapshot.records.find((r: any) => r.id === "result-1").attributes.numeric_value = 0;
    const audits = auditFixture(snapshot, [useCase], [draftMapping]);
    expect(audits[0].mappings[0].numeric_result_count).toBe(1);
    expect(audits[0].missing_numeric_evidence).toBe(false);
  });

  it("visits all 101 cases across pagination and accepts an empty declaration", () => {
    const { snapshot, useCase } = fixture();
    const cases = Array.from({ length: 101 }, (_, i) => ({ ...useCase, id: `uc-${i}`, slug: `case-${i}` }));
    const audits = auditFixture(snapshot, cases, []);
    expect(audits).toHaveLength(101);
    expect(new Set(audits.map((a) => a.use_case_id)).size).toBe(101);
    expect(audits.every((a) => a.missing_numeric_evidence)).toBe(true);
    expect(auditFixture(snapshot, [], [])).toEqual([]);
  });

  it("fails for missing build, declaration or declared artifact", async () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "amp-audit-"));
    try {
      expect(() => loadCoverageAudit(root)).toThrow("No built release found");
      fs.mkdirSync(path.join(root, "public/omics"), { recursive: true });
      fs.writeFileSync(path.join(root, "public/omics/catalogue.json"), JSON.stringify({ release_id: "release" }));
      const manifest = path.join(root, "public/omics/manifest.json");
      fs.writeFileSync(manifest, JSON.stringify({ release_id: "release", coverage: {} }));
      expect(() => loadCoverageAudit(root)).toThrow("declares no use-case coverage");
      fs.writeFileSync(manifest, JSON.stringify({ release_id: "release", coverage: { use_cases: {} } }));
      expect(() => loadCoverageAudit(root)).toThrow("Missing use-cases.json");
      const cli = asProcess(await runScript("scripts/omics/audit-amp-coverage.ts", { cwd: root, args: ["--json"] }));
      expect(cli.status).toBe(1);
      expect(cli.stderr).toContain("Missing use-cases.json");
      expect(cli.stdout).toBe("");
      const { snapshot, useCase } = fixture();
      const inputs = reviewedInputs(snapshot, [useCase], []);
      const artifact = buildUseCaseArtifact(snapshot, inputs);
      fs.writeFileSync(path.join(root, "public/omics/catalogue.json"), JSON.stringify(snapshot));
      fs.writeFileSync(manifest, JSON.stringify({ release_id: snapshot.release_id, coverage: { use_cases: useCaseDeclaration(inputs) } }));
      const artifactDir = path.join(root, "public/omics/releases", snapshot.release_id);
      fs.mkdirSync(artifactDir, { recursive: true });
      fs.writeFileSync(path.join(artifactDir, "use-cases.json"), JSON.stringify(artifact));
      const success = asProcess(await runScript("scripts/omics/audit-amp-coverage.ts", { cwd: root, args: ["--json"] }));
      expect(success.status).toBe(0);
      const report = JSON.parse(success.stdout);
      expect(report.release_id).toBe(snapshot.release_id);
      expect(report.audits[0].missing_numeric_evidence).toBe(true);
    } finally { fs.rmSync(root, { recursive: true, force: true }); }
  });

  it("prints one line a use case, and names each live mapping without a numeric result", async () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "amp-audit-text-"));
    try {
      const { snapshot, useCase, draftMapping } = fixture();
      const inputs = reviewedInputs(snapshot, [useCase], [draftMapping]);
      const artifactDir = path.join(root, "public/omics/releases", snapshot.release_id);
      fs.mkdirSync(artifactDir, { recursive: true });
      fs.writeFileSync(path.join(root, "public/omics/catalogue.json"), JSON.stringify(snapshot));
      fs.writeFileSync(path.join(root, "public/omics/manifest.json"), JSON.stringify({ release_id: snapshot.release_id, coverage: { use_cases: useCaseDeclaration(inputs) } }));
      fs.writeFileSync(path.join(artifactDir, "use-cases.json"), JSON.stringify(buildUseCaseArtifact(snapshot, inputs)));
      const run = asProcess(await runScript("scripts/omics/audit-amp-coverage.ts", { cwd: root }));
      expect(run.status).toBe(0);
      const lines = run.stdout.split("\n");
      expect(lines[0]).toBe(`Release ${snapshot.release_id}: 1 use cases`);
      expect(lines[1]).toContain(`${useCase.id} (${useCase.slug}): 1 active, 0 needs_review, 0 withdrawn`);
      expect(lines[2]).toBe(`  missing numeric evidence: ${draftMapping.id} (protocol protocol-1, evaluations eval-1)`);
      expect(lines[3]).toBe("1 active direct/proxy mappings and 1 use cases without numeric evidence.");
    } finally { fs.rmSync(root, { recursive: true, force: true }); }
  });
});

function auditFixture(snapshot: any, cases: any[], mappings: any[]) {
  const inputs = reviewedInputs(snapshot, cases, mappings);
  return auditUseCaseCoverage(snapshot, buildUseCaseArtifact(snapshot, inputs), useCaseDeclaration(inputs));
}
