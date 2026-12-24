import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { gzipSync } from "node:zlib";
import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import { auditHash, auditIndex, auditPage, auditTarget, type AuditBundle, type AuditCheck, type AuditResolution } from "../shared/omics/audit";
import { auditChecksPage, auditRecordsPage, auditRunsPage, type AuditTable } from "../shared/omics/audit-query";
import { auditFiles, auditInputFiles, loadAudits, publishedResolutionBindings } from "../scripts/omics/audit/release";

/** The audit history as the site pages it, and the release step that reads it from the store. */
const record = { id: "record-one", kind: "result", attributes: { score: "0.8" } };
const source = { id: "source-one", attributes: { sha256: "a".repeat(64) } };
function check(id: string, over: Partial<AuditCheck> = {}): AuditCheck {
  return {
    id,
    run_id: "run-one",
    record_id: record.id,
    record_kind: "result",
    record_name: "A result",
    field_paths: ["attributes.score"],
    target_sha256: auditTarget(record, ["attributes.score"]),
    category: "source_transcription",
    outcome: "contradicted",
    checked_at: "2026-09-19",
    source_ids: ["source-one"],
    source_fingerprints: { "source-one": auditHash(source) },
    evidence_row_ids: [],
    source_locators: ["Table 1"],
    source_hashes: ["a".repeat(64)],
    receipt_ids: [],
    explanation: "A bounded check",
    prior_check_ids: [],
    ...over,
  };
}
const run = (id: string, checks: AuditCheck[]) => ({
  id,
  baseline_release_id: "release-one",
  inventory_sha256: "a".repeat(64),
  started_at: "2026-09-19",
  completed_at: "2026-09-19",
  reviewer: "test",
  review_method: "automated" as const,
  verifier_revision: "test",
  scope: "test",
  limitations: [],
  record_count: new Set(checks.map((c) => c.record_id)).size,
  check_count: checks.length,
});
const resolution: AuditResolution = {
  id: "resolution-one",
  check_ids: ["check-one"],
  followup_check_ids: ["check-two"],
  published_release_id: "containing-release",
  resolved_at: "2026-09-20",
  explanation: "Corrected and checked again",
};
const first = check("check-one");
const second = check("check-two", { outcome: "supported", checked_at: "2026-09-20", prior_check_ids: ["check-one"] });
const other = check("check-three", { record_id: "record-two", record_name: "Another Result", record_kind: "evaluation", run_id: "run-two", category: "metadata", outcome: "supported", checked_at: "2026-10-01" });
const bundle = (): AuditBundle => ({ schema_version: "1.0", runs: [run("run-one", [first, second])], checks: [first, second], resolutions: [resolution] });

describe("pages of the audit history", () => {
  const checks = [first, second, other];
  const table: AuditTable = { index: auditIndex(checks), runs: [run("run-one", [first, second]), run("run-two", [other])], resolutions: [resolution] };

  it("pages rows, and refuses a cursor made for another query", () => {
    const rows = Array.from({ length: 130 }, (_, n) => n);
    const page = auditPage(rows, {}, { q: "a" });
    expect(page.items).toHaveLength(25);
    expect(page.total).toBe(130);
    const next = auditPage(rows, { cursor: page.next_cursor!, limit: 500 }, { q: "a" });
    expect(next.items[0]).toBe(25);
    expect(next.items).toHaveLength(100);
    expect(auditPage(rows, { cursor: next.next_cursor!, limit: 100 }, { q: "a" }).next_cursor).toBeNull();
    expect(auditPage(rows, { limit: -3 }, {}).items).toEqual([0]);
    expect(() => auditPage(rows, { cursor: page.next_cursor! }, { q: "b" })).toThrow("Audit cursor does not match this query");
    const forged = (start: unknown) => Buffer.from(JSON.stringify({ scope: auditHash({ q: "a" }), start })).toString("base64url");
    expect(() => auditPage(rows, { cursor: forged(1.5) }, { q: "a" })).toThrow("Audit cursor does not match this query");
    expect(() => auditPage(rows, { cursor: forged(-1) }, { q: "a" })).toThrow("Audit cursor does not match this query");
  });

  it("hashes the whole record for $record, and an absent value for a path that runs out", () => {
    expect(auditTarget(record, ["$record"])).not.toBe(auditTarget({ ...record, name: "changed" }, ["$record"]));
    expect(auditTarget(record, ["attributes.score.digits"])).toBe(auditTarget({ id: "bare" }, ["attributes.score.digits"]));
  });

  it("lists the runs of a release", () => {
    const page = auditRunsPage(table, { release_id: "release-one", limit: 1 });
    expect(page).toMatchObject({ release_id: "release-one", total: 2 });
    expect(page.items.map((item) => item.id)).toEqual(["run-one"]);
    expect(auditRunsPage(table, { release_id: "release-one", limit: 1, cursor: page.next_cursor! }).items.map((item) => item.id)).toEqual(["run-two"]);
  });

  it("filters audited records by run, outcome, category, date, kind and name, and leaves the chunk ids out", () => {
    const ids = (input: object) => auditRecordsPage(table, { release_id: "release-one", ...input }).items.map((row) => row.record_id);
    expect(ids({})).toEqual(["record-one", "record-two"]);
    expect(ids({ run_id: "run-two" })).toEqual(["record-two"]);
    expect(ids({ outcome: "contradicted" })).toEqual(["record-one"]);
    expect(ids({ category: "metadata" })).toEqual(["record-two"]);
    expect(ids({ date_from: "2026-09-20" })).toEqual(["record-one", "record-two"]);
    expect(ids({ date_from: "2026-09-21" })).toEqual(["record-two"]);
    expect(ids({ date_to: "2026-09-19" })).toEqual(["record-one"]);
    expect(ids({ kind: "evaluation" })).toEqual(["record-two"]);
    expect(ids({ q: "another" })).toEqual(["record-two"]);
    expect(ids({ q: "RECORD-ONE" })).toEqual(["record-one"]);
    expect(ids({ outcome: "contradicted", run_id: "run-two" })).toEqual([]);
    expect(auditRecordsPage(table, { release_id: "release-one" }).items[0]).not.toHaveProperty("chunk_ids");
  });

  it("marks which checks of a record still apply, with its links and resolutions", () => {
    const mine = [first, second];
    const sources = new Map<string, unknown>([["source-one", source], ["source-gone", undefined]]);
    const page = auditChecksPage(table, { release_id: "release-one", record_id: "record-one" }, mine, record, sources);
    expect(page.items.map((item) => [item.id, item.applies_to_current_record])).toEqual([["check-one", false], ["check-two", true]]);
    expect(page.record_url).toBe("/database/result/record-one/");
    expect(page.source_urls).toEqual({ "source-one": "/database/source/source-one/", "source-gone": null });
    expect(page.resolutions).toEqual([resolution]);
    const only = (input: object) => auditChecksPage(table, { release_id: "release-one", record_id: "record-one", ...input }, mine, record, sources).items.map((item) => item.id);
    expect(only({ outcome: "supported" })).toEqual(["check-two"]);
    expect(only({ run_id: "run-two" })).toEqual([]);
    expect(only({ category: "source_transcription" })).toEqual(["check-one", "check-two"]);
    const gone = auditChecksPage(table, { release_id: "release-one", record_id: "record-one" }, [other], undefined, new Map());
    expect(gone.record_url).toBeNull();
    expect(gone.resolutions).toEqual([]);
    expect(gone.items[0].applies_to_current_record).toBe(false);
  });
});

describe("the audit files of a release", () => {
  it("reads runs, checks and resolutions from the store's audit folder, gzipped or not, and nothing else", () => {
    const before = process.cwd();
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "audit-release-"));
    const dir = path.join(root, "data/omics/audits");
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, "audit-a.run.json"), JSON.stringify(run("run-one", [first, second])));
    fs.writeFileSync(path.join(dir, "audit-a.checks.jsonl.gz"), gzipSync(JSON.stringify(first) + "\n"));
    fs.writeFileSync(path.join(dir, "audit-b.checks.jsonl"), JSON.stringify(second) + "\n\n");
    fs.writeFileSync(path.join(dir, "audit-a.resolutions.jsonl"), JSON.stringify({ ...resolution, published_release_id: "release-two" }) + "\n");
    fs.writeFileSync(path.join(dir, "audit-a.inventory.json"), "{}");
    fs.writeFileSync(path.join(dir, "notes.txt"), "not read");
    process.chdir(root);
    try {
      expect(auditInputFiles().map((file) => path.basename(file))).toEqual(["audit-a.checks.jsonl.gz", "audit-a.inventory.json", "audit-a.resolutions.jsonl", "audit-a.run.json", "audit-b.checks.jsonl"]);
      const loaded = loadAudits();
      expect(loaded.runs.map((item) => item.id)).toEqual(["run-one"]);
      expect(loaded.checks.map((item) => item.id)).toEqual(["check-one", "check-two"]);
      expect(loaded.resolutions.map((item) => item.id)).toEqual(["resolution-one"]);
      fs.rmSync(path.join(root, "data"), { recursive: true });
      expect(auditInputFiles()).toEqual([]);
      expect(loadAudits()).toEqual({ schema_version: "1.0", runs: [], checks: [], resolutions: [] });
    } finally {
      process.chdir(before);
    }
  });

  it("names the release a resolution is first published in, and keeps the one an earlier release gave it", () => {
    const before = process.cwd();
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "audit-release-"));
    process.chdir(root);
    try {
      expect(JSON.parse(auditFiles(bundle(), "2026-12-23-aaaaaaaaaaaa").files["audit-resolutions.json"])[0].published_release_id).toBe("2026-12-23-aaaaaaaaaaaa");
      expect(JSON.parse(auditFiles(bundle()).files["audit-resolutions.json"])[0].published_release_id).toBe("containing-release");
      const fixed = { ...bundle(), resolutions: [{ ...resolution, published_release_id: "release-two" }] };
      expect(JSON.parse(auditFiles(fixed, "2026-12-23-aaaaaaaaaaaa").files["audit-resolutions.json"])[0].published_release_id).toBe("release-two");

      const earlier = "2026-09-19-0123456789ab";
      const bytes = Buffer.from(JSON.stringify([{ id: "resolution-one", published_release_id: earlier }]));
      const archive = path.join(root, "data/omics/releases");
      fs.mkdirSync(path.join(archive, earlier), { recursive: true });
      fs.writeFileSync(path.join(archive, earlier, "audit-resolutions.json.gz"), gzipSync(bytes));
      fs.writeFileSync(path.join(archive, `${earlier}.json`), JSON.stringify({ files: { "audit-resolutions.json": auditSha(bytes) } }));
      expect(JSON.parse(auditFiles(bundle(), "2026-12-23-aaaaaaaaaaaa").files["audit-resolutions.json"])[0].published_release_id).toBe(earlier);
    } finally {
      process.chdir(before);
    }
  });

  it("reads bindings only from release folders that hold resolutions, and refuses one that changed between releases", () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "audit-release-"));
    expect(publishedResolutionBindings(path.join(root, "missing")).size).toBe(0);
    const write = (id: string, published: string) => {
      const bytes = Buffer.from(JSON.stringify([{ id: "resolution-one", published_release_id: published }]));
      fs.mkdirSync(path.join(root, id), { recursive: true });
      fs.writeFileSync(path.join(root, id, "audit-resolutions.json.gz"), gzipSync(bytes));
      fs.writeFileSync(path.join(root, `${id}.json`), JSON.stringify({ files: { "audit-resolutions.json": auditSha(bytes) } }));
    };
    write("2026-09-19-0123456789ab", "2026-09-19-0123456789ab");
    write("2026-09-20-0123456789ab", "2026-09-19-0123456789ab");
    fs.mkdirSync(path.join(root, "2026-09-21-0123456789ab"));
    fs.mkdirSync(path.join(root, "drafts"));
    expect([...publishedResolutionBindings(root)]).toEqual([["resolution-one", "2026-09-19-0123456789ab"]]);
    write("2026-09-22-0123456789ab", "2026-09-22-0123456789ab");
    expect(() => publishedResolutionBindings(root)).toThrow("Historical resolution publication changed");
  });

  it("splits checks into chunks under the serving budget, and refuses one check over it", () => {
    const big = (id: string, size: number) => check(id, { explanation: "x".repeat(size) });
    const out = auditFiles({ schema_version: "1.0", runs: [run("run-one", [big("a", 1), big("b", 1), big("c", 1)])], checks: [big("check-a", 300_000), big("check-b", 300_000), big("check-c", 10)], resolutions: [] });
    expect(Object.keys(out.files).filter((name) => name.startsWith("audit-checks-")).sort()).toEqual(["audit-checks-000000.json", "audit-checks-000001.json"]);
    expect(JSON.parse(out.files["audit-index.json"])[0].chunk_ids).toEqual(["000000", "000001"]);
    expect(() => auditFiles({ schema_version: "1.0", runs: [run("run-one", [big("a", 1)])], checks: [big("check-a", 600_000)], resolutions: [] })).toThrow("Audit check exceeds serving budget");
  });
});

function auditSha(bytes: Buffer): string {
  return createHash("sha256").update(bytes).digest("hex");
}
