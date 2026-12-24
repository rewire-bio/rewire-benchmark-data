import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { RefreshStore, digest } from "../scripts/refresh/store";

/** The refresh store at its edges: the lock, receipts edited by hand, the explicit use-case
 * re-review, and the published update list. */
let root: string, store: RefreshStore, now: string;
const baseline = "2026-09-30-aaaaaaaaaaaa";
const scope = ["genomics", "existing-sources", "use-cases"];
const review = JSON.parse(fs.readFileSync("data/omics/use-cases/review.json", "utf8")) as { reviewed_at: string };

function report() {
  return {
    summary: "Bounded fixture sweep",
    coverage: { checked_ids: scope, gaps: [] as string[] },
    checks: scope.map((scope_id) => ({
      scope_id,
      query: "Inspect primary source",
      checked_at: now,
      url: "https://example.org/source",
      decision: "unchanged",
      reason: "No eligible changes in the declared scope",
      record_ids: [],
    })),
    use_case_review: { reviewed_ids: ["case-a"], fingerprint_policy: "preserved", review_receipt: null as string | null },
    limitations: ["Synthetic test evidence"],
  };
}
function finish(runId: string, r = report(), outcome: "no_change" | "review_required" = "no_change") {
  store.write("maintenance/test-report.json", r);
  return store.finish(runId, "maintenance/test-report.json", "completed", outcome);
}
/** A published update of `release`, with the proof it cites. */
function publish(release: string, publishedAt: string, runId: string | null = null) {
  store.write(`data/omics/releases/${release}.json`, { release_id: release });
  const manifestSha = digest(fs.readFileSync(store.file(`data/omics/releases/${release}.json`)));
  const commit = "a".repeat(40);
  const proof = { observed_at: publishedAt, deployment: { release_id: release, commit, manifest_sha256: manifestSha }, manifest_sha256: manifestSha };
  const proofSha = digest(JSON.stringify(proof, null, 2) + "\n");
  store.write(`maintenance/publication-proofs/${proofSha}.json`, proof);
  store.write(`maintenance/updates/${release}.json`, {
    release_id: release, manifest_sha256: manifestSha, commit, published_at: publishedAt, time_basis: "observed",
    maintenance_run_id: runId, summary: ["A release"], links: [], receipt_url: "https://example.org/deployment.json", proof_sha256: proofSha,
  });
}

beforeEach(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), "refresh-edges-"));
  now = "2026-10-01T08:00:00.000Z";
  store = new RefreshStore(root, () => now);
  store.write("maintenance/schedule.json", {
    status: "active", timezone: "Europe/London", description: "Monthly first day, 09:00 London", configured_at: now, next_due_at: now,
    maintainer: "operator", scientific_reviewer: null, overlap_days: 14, max_attempts: 3, max_minutes: 120, max_queries: 60, required_scope: scope,
  });
  store.write(`data/omics/releases/${baseline}.json`, { release_id: baseline });
  fs.mkdirSync(store.file("data/entities"), { recursive: true });
  fs.writeFileSync(store.file("data/entities/use-cases.jsonl"), `${JSON.stringify({ id: "case-a" })}\n`);
});
afterEach(() => fs.rmSync(root, { recursive: true, force: true }));

describe("the refresh lock", () => {
  it("refuses a second holder", () => {
    store.locked(() => expect(() => store.locked(() => 1)).toThrow("Refresh store locked; inspect/resume before an explicit unlock"));
  });

  it("is released by hand only with a reason, on its own host, once its owner has gone", () => {
    const gone = spawnSync(process.execPath, ["-e", ""]).pid;
    const lock = store.file("maintenance/.refresh.lock");
    store.write("maintenance/.refresh.lock", { pid: gone, host: "another-host", at: now });
    expect(() => store.unlock(" ")).toThrow("Unlock requires a reason");
    expect(() => store.unlock("stale")).toThrow("Lock belongs to another host; recover on that host");
    store.write("maintenance/.refresh.lock", { pid: gone, host: os.hostname(), at: now });
    store.unlock("the run was killed");
    expect(fs.existsSync(lock)).toBe(false);
    const [recovery] = fs.readdirSync(store.file("maintenance/recoveries"));
    expect(store.read(`maintenance/recoveries/${recovery}`)).toEqual({ pid: gone, host: os.hostname(), at: now, reason: "the run was killed", recovered_at: now });
  });
});

describe("receipts edited by hand", () => {
  it("reads a store without use cases as having none", () => {
    fs.rmSync(store.file("data/entities/use-cases.jsonl"));
    expect(store.cases()).toEqual([]);
  });

  it("refuses a completed run without an outcome", () => {
    const run = store.begin("2026-10", scope, baseline);
    finish(run.id);
    const file = `maintenance/runs/${run.id}.json`;
    store.write(file, { ...store.read(file), outcome: null });
    expect(() => store.get(run.id)).toThrow("Only completed runs have an outcome");
  });

  it("refuses a retained report whose check was made outside the attempt", () => {
    const run = store.begin("2026-10", scope, baseline);
    finish(run.id);
    const receipt = store.read(`maintenance/runs/${run.id}.json`);
    const kept = store.read(`maintenance/reports/${run.id}/${receipt.report_sha256}.json`);
    kept.checks[0].checked_at = "2020-01-01T00:00:00.000Z";
    const bytes = JSON.stringify(kept, null, 2) + "\n";
    store.write(`maintenance/reports/${run.id}/${digest(bytes)}.json`, kept);
    store.write(`maintenance/runs/${run.id}.json`, { ...receipt, report_sha256: digest(bytes) });
    expect(() => store.publicData()).toThrow("Retained check scope or retrieval time outside attempt");
  });
});

describe("an explicit use-case re-review", () => {
  const explicit = () => {
    const data = report();
    Object.assign(data.use_case_review, { fingerprint_policy: "explicitly_reviewed", review_receipt: "data/omics/use-cases/review.json" });
    return data;
  };

  it("needs the native receipt, dated within the attempt", () => {
    now = new Date(Date.parse(review.reviewed_at) - 3_600_000).toISOString();
    const run = store.begin("2026-10", scope, baseline);
    now = new Date(Date.parse(review.reviewed_at) + 3_600_000).toISOString();
    expect(() => finish(run.id, explicit())).toThrow("Explicit re-review must be dated within this attempt");
    fs.cpSync("data/omics/use-cases", store.file("data/omics/use-cases"), { recursive: true });
    finish(run.id, explicit());
    expect(store.get(run.id)).toMatchObject({ status: "completed", outcome: "no_change" });
  });

  it("refuses a receipt dated before the attempt began", () => {
    fs.cpSync("data/omics/use-cases", store.file("data/omics/use-cases"), { recursive: true });
    now = new Date(Date.parse(review.reviewed_at) + 3_600_000).toISOString();
    const run = store.begin("2026-10", scope, baseline);
    expect(() => finish(run.id, explicit())).toThrow("Explicit re-review must be dated within this attempt");
  });
});

describe("the published update list", () => {
  it("lists updates oldest first, and by release for the same time", () => {
    publish("2026-10-03-cccccccccccc", "2026-10-03T00:00:00.000Z");
    publish("2026-10-02-bbbbbbbbbbbb", "2026-10-02T00:00:00.000Z");
    publish("2026-10-02-aaaaaaaaaaaa", "2026-10-02T00:00:00.000Z");
    expect(store.publicData().updates.map((update) => update.release_id)).toEqual(["2026-10-02-aaaaaaaaaaaa", "2026-10-02-bbbbbbbbbbbb", "2026-10-03-cccccccccccc"]);
  });

  it("refuses an update credited to a run that did not end in a review", () => {
    const run = store.begin("2026-10", scope, baseline);
    finish(run.id);
    publish("2026-10-02-bbbbbbbbbbbb", "2026-10-02T00:00:00.000Z", run.id);
    expect(() => store.publicData()).toThrow("Invalid publication run attribution");
    publish("2026-10-02-bbbbbbbbbbbb", "2026-10-02T00:00:00.000Z", "2026-10-attempt-9");
    expect(() => store.publicData()).toThrow("Invalid publication run attribution");
  });
});
