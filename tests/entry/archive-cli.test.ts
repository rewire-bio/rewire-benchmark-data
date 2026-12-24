import { beforeEach, describe, expect, it, vi } from "vitest";
import { folderWith, runScript } from "../helpers/run-script";

/** Every module the command hands work to, replaced by a recorder, so these tests cover the
 * command's own part: reading options, passing them on, printing the summary and the exit code. */
const m = vi.hoisted(() => ({
  calls: {} as Record<string, any>,
  answers: {} as Record<string, any>,
  licenceMap: "/nonexistent/licence-map.json",
}));
const record = (name: string) => async (options: unknown) => {
  m.calls[name] = options;
  return m.answers[name];
};
vi.mock("../../scripts/archive/fetch", () => ({ runFetch: record("fetch"), fetchUrlOnce: record("fetchUrl"), adoptFileRecord: record("adopt") }));
vi.mock("../../scripts/archive/upload", () => ({ uploadObjects: record("upload") }));
vi.mock("../../scripts/archive/pull", () => ({ pullObjects: record("pull") }));
vi.mock("../../scripts/archive/publish", () => ({ publishObjects: record("publish") }));
vi.mock("../../scripts/archive/reclassify", () => ({ reclassifyObjects: record("reclassify") }));
vi.mock("../../scripts/archive/manifest", () => ({ verifyObjects: () => m.answers.verify, readManifest: () => m.answers.manifest }));
vi.mock("../../scripts/archive/objects", () => ({ cacheContents: () => m.answers.cache, hasObject: (sha: string) => m.answers.held.includes(sha) }));
vi.mock("../../scripts/archive/receipts", () => ({ readReceipts: () => m.answers.receipts, latestBySource: (rows: any[]) => new Map(rows.map((row) => [row.source_id, row])) }));
vi.mock("../../shared/archive/worklist", () => ({ summarise: () => m.answers.summary, readWorkList: () => m.answers.worklist }));
vi.mock("../../scripts/licence/map", () => ({ licenceMapPath: () => m.licenceMap, licenceClassifier: () => "classifier" }));

const script = "scripts/archive/cli.ts";
const archive = (...args: string[]) => runScript(script, { args });

beforeEach(() => {
  m.calls = {};
  m.answers = {};
  m.licenceMap = "/nonexistent/licence-map.json";
});

describe("archive worklist, verify, upload and usage", () => {
  const hosts = Object.fromEntries(Array.from({ length: 27 }, (_, i) => [`host${i}.org`, 27 - i]));
  const summary = { sources: 9, with_url: 6, doi_only: 2, neither: 1, distinct_urls: 5, shared_urls: 1, with_doi: 4, by_class: { paper: 9 }, by_host: hosts };

  it("prints the work list as text, naming 25 hosts and counting the rest, or as JSON", async () => {
    m.answers.summary = summary;
    const text = await archive("worklist");
    expect(text.code).toBeNull();
    expect(text.out).toContain("distinct URLs           5 (1 carried by more than one source)");
    expect(text.out).toContain("     27  host0.org");
    expect(text.out).not.toContain("host25.org");
    expect(text.out).toContain("      2  further hosts");
    m.answers.summary = { ...summary, by_host: { "a.org": 1 } };
    expect((await archive("worklist")).out).not.toContain("further hosts");
    expect(JSON.parse((await archive("worklist", "--json")).out).sources).toBe(9);
  });

  it("verify fails when anything is missing, corrupt, unlisted or otherwise wrong", async () => {
    const clean = { missing: [], corrupt: [], unlisted: [], problems: [] };
    m.answers.verify = clean;
    expect((await archive("verify")).code).toBeNull();
    for (const key of Object.keys(clean)) {
      m.answers.verify = { ...clean, [key]: ["x"] };
      expect((await archive("verify")).code).toBe(1);
    }
  });

  it("upload passes the root and the dry-run flag", async () => {
    m.answers.upload = { uploaded: 0 };
    await archive("upload", "--root", "r", "--dry-run");
    expect(m.calls.upload).toEqual({ root: "r", dryRun: true });
    await archive("upload");
    expect(m.calls.upload).toEqual({ root: ".", dryRun: false });
  });

  it("prints the usage, failing only for an unknown command", async () => {
    expect((await archive()).code).toBeNull();
    const unknown = await archive("nothing");
    expect(unknown.code).toBe(1);
    expect(unknown.out).toContain("Usage: npm run archive --");
  });
});

describe("archive fetch, fetch-url and adopt", () => {
  it("fetch passes its limits on, logs unless quiet, and classifies only when the licence map exists", async () => {
    m.answers.fetch = { fetched: 1 };
    const run = await archive("fetch", "--concurrency", "2", "--delay-ms", "5", "--max-bytes", "10", "--timeout-ms", "7", "--limit", "3", "--source", "a", "--source", "b", "--retry-failed", "--dry-run");
    expect(JSON.parse(run.out)).toEqual({ fetched: 1 });
    expect(m.calls.fetch).toMatchObject({ root: ".", concurrency: 2, delayMs: 5, maxBytes: 10, requestTimeoutMs: 7, limit: 3, sources: ["a", "b"], retryFailed: true, dryRun: true, classify: undefined });
    m.calls.fetch.log("progress");
    m.licenceMap = folderWith({ "map.json": "{}" }) + "/map.json";
    await archive("fetch", "--quiet");
    expect(m.calls.fetch).toMatchObject({ retryFailed: false, dryRun: false, classify: "classifier", log: undefined, limit: undefined });
  });

  it("refuses a limit that is not a positive number", async () => {
    const run = await archive("fetch", "--limit", "0");
    expect(run.code).toBe(1);
    expect(run.err).toBe("--limit must be a positive number");
  });

  it("fetch-url defaults to the direct route", async () => {
    m.answers.fetchUrl = { outcome: "stored" };
    await archive("fetch-url", "--url", "https://x.org/a.pdf");
    expect(m.calls.fetchUrl).toMatchObject({ route: "direct", url: "https://x.org/a.pdf", doi: null, hasDoi: undefined });
    await archive("fetch-url", "--route", "unpaywall", "--doi", "10.1/x", "--has-doi");
    expect(m.calls.fetchUrl).toMatchObject({ route: "unpaywall", doi: "10.1/x", hasDoi: true });
  });

  it("adopt needs a file, a source and an origin, and writes a receipt only when asked", async () => {
    const missing = await archive("adopt", "--file", "f.pdf");
    expect(missing.code).toBe(1);
    expect(missing.err).toBe("adopt requires --file, --source-id, and --origin");
    m.answers.adopt = { sha256: "s" };
    const base = ["adopt", "--file", "f.pdf", "--source-id", "src", "--origin", "manual"];
    await archive(...base);
    expect(m.calls.adopt).toMatchObject({ file: "f.pdf", sourceId: "src", origin: "manual", requestedUrl: null, removeSource: false, receipt: undefined });
    await archive(...base, "--receipt", "--http-status", "200", "--content-type", "application/pdf", "--route", "browser", "--outcome", "not_artifact", "--reason", "landing_page", "--remove-source", "--requested-url", "https://x.org", "--media-type", "application/pdf");
    expect(m.calls.adopt).toMatchObject({ removeSource: true, requestedUrl: "https://x.org", mediaType: "application/pdf", receipt: { httpStatus: 200, contentType: "application/pdf", route: "browser", outcome: "not_artifact", reason: "landing_page" } });
    await archive(...base, "--receipt", "--http-status", "many");
    expect(m.calls.adopt.receipt).toEqual({ httpStatus: null, contentType: null, route: "direct", outcome: "stored", reason: null });
    await archive(...base, "--receipt");
    expect(m.calls.adopt.receipt.httpStatus).toBeNull();
  });
});

describe("archive status", () => {
  function state() {
    m.answers.worklist = { items: ["held", "lost", "page", "page2", "down", "down2", "new"].map((source_id) => ({ source_id })), withoutUrl: [{}, {}] };
    m.answers.receipts = [
      { source_id: "held", outcome: "stored", sha256: "h1" },
      { source_id: "lost", outcome: "stored", sha256: "gone" },
      { source_id: "page", outcome: "not_artifact", reason: "landing_page" },
      { source_id: "page2", outcome: "not_artifact", reason: null },
      { source_id: "down", outcome: "failed", reason: "timeout" },
      { source_id: "down2", outcome: "failed" },
    ];
    m.answers.held = ["h1"];
    m.answers.manifest = new Map([["h1", { bytes: 2 * 1024 * 1024 }]]);
    m.answers.cache = { keys: ["h1", "unlisted"], compressed_bytes: 1024 * 1024 };
  }

  it("counts a source by its latest receipt and by whether its bytes are still held", async () => {
    state();
    const summary = JSON.parse((await archive("status", "--json")).out);
    expect(summary).toMatchObject({
      sources: 9, with_url: 7, stored: 1, stored_but_bytes_missing: 1, not_artifact: 2, failed: 2, no_attempt_yet: 1,
      not_artifact_by_reason: { landing_page: 1, http_error: 1 }, failures_by_reason: { timeout: 1, http_error: 1 },
      manifest_rows: 1, objects_in_cache: 2, expanded_bytes: 2 * 1024 * 1024,
    });
  });

  it("prints the same as text", async () => {
    state();
    const run = await archive("status");
    expect(run.out).toContain("sources            9 (7 with a fetchable URL)");
    expect(run.out).toContain("      1  landing_page");
    expect(run.out).toContain("bytes held         2.0 MiB expanded, 1.0 MiB on disk");
  });
});

describe("archive publish, reclassify and pull", () => {
  const published = (over: object = {}) => ({
    dry_run: true, manifest_rows: 4, public_rows: 2, public_by_tier: { "t0-public": 2 }, public_bytes: 0, public_compressed_bytes: 0,
    refused: 2, refused_by_tier: { "t4-private": 2 }, public_not_in_cache: 0, considered: 2, already_present: 1, urls: ["u"], uploaded: 0,
    tags_present: [], tags_created: [], marked: 0, failed: [], ...over,
  });

  it("publish is retired: only a dry run runs", async () => {
    const run = await archive("publish");
    expect(run.code).toBe(1);
    expect(run.err).toContain("archive publish is retired");
    expect(m.calls.publish).toBeUndefined();
  });

  it("a publish dry run prints what would go, and fails when anything failed", async () => {
    m.answers.publish = published();
    const run = await archive("publish", "--dry-run", "--limit", "5");
    expect(run.code).toBeNull();
    expect(m.calls.publish).toMatchObject({ limit: 5, dryRun: true, mark: true });
    m.calls.publish.log("progress");
    expect(run.out).toContain("dry run: nothing was created or uploaded");
    expect(run.out).toContain("would upload          1");
    expect(run.out).toContain("tags to create        none");
    m.answers.publish = published({ dry_run: false, uploaded: 1, tags_present: ["a"], tags_created: ["b"], failed: [{ key: "k", message: "refused" }] });
    const failed = await archive("publish", "--dry-run", "--no-mark", "--quiet");
    expect(failed.code).toBe(1);
    expect(m.calls.publish).toMatchObject({ mark: false, log: undefined });
    expect(failed.out).toContain("uploaded              1");
    expect(failed.out).toContain("tags created          b");
    expect(failed.out).toContain("  k refused");
    expect(JSON.parse((await archive("publish", "--dry-run", "--json")).out).failed).toHaveLength(1);
  });

  const reclassified = (over: object = {}) => ({
    dry_run: false, manifest_rows: 3, skipped_removed: 0, unevidenced: 1, before: { "t4-private": 3 }, after: { "t0-public": 1, "t4-private": 2 },
    publishable_before: 0, publishable_after: 1, moves: [{}], moves_by_tier: { "t4-private to t0-public": 1 }, written: 1, tightening: [], restrictive: [], ...over,
  });

  it("reclassify prints the moves and fails only when a public row would become restricted", async () => {
    m.answers.reclassify = reclassified();
    const run = await archive("reclassify");
    expect(run.code).toBeNull();
    expect(run.out).toContain("rows moving           1");
    expect(run.out).not.toContain("Not a takedown");
    m.calls.reclassify.log("progress");
    const move = { sha256: "s", from: "t0-public", to: "t4-private", store: "r2", source_ids: ["a", "b"] };
    m.answers.reclassify = reclassified({ dry_run: true, tightening: [move], restrictive: [move] });
    const takedown = await archive("reclassify", "--dry-run", "--quiet");
    expect(takedown.code).toBe(1);
    expect(m.calls.reclassify).toMatchObject({ dryRun: true, log: undefined });
    expect(takedown.out).toContain("dry run: no manifest row was written");
    expect(takedown.out).toContain("  s t0-public to t4-private, store r2, sources a b");
    expect(JSON.parse((await archive("reclassify", "--json")).out).written).toBe(1);
  });

  const pulled = (over: object = {}) => ({
    dry_run: false, manifest_rows: 5, matched: 4, removed: 0, selected: 4, selected_restricted: 1, selected_public: 3, already_held: 1,
    already_in_the_bucket: 0, no_remote_copy: 0, held_back_by_limit: 1, downloaded: 2, expanded_bytes: 0, compressed_bytes: 0, failed: [], ...over,
  });

  it("pull selects by key, by source and by a file of sources, from the bucket by default", async () => {
    m.answers.pull = pulled();
    const list = folderWith({ "sources.txt": "# wanted\nb\n\n c \n" }) + "/sources.txt";
    const run = await archive("pull", "--key", "k1", "--source", "a", "--source", "b", "--sources-from", list, "--limit", "2");
    expect(run.code).toBeNull();
    expect(m.calls.pull).toMatchObject({ from: "r2", keys: ["k1"], sources: ["a", "b", "c"], limit: 2, dryRun: false });
    m.calls.pull.log("progress");
    expect(run.out).toContain("downloaded            2");
    expect(run.out).not.toContain("no release");
    await archive("pull", "--quiet");
    expect(m.calls.pull).toMatchObject({ sources: [], log: undefined });
  });

  it("pull from a release says what has no release, a dry run says what it would fetch, and a failure fails", async () => {
    m.answers.pull = pulled({ dry_run: true, already_in_the_bucket: 1, failed: [{ key: "k", status: 404, message: "gone" }, { key: "j", message: "reset" }] });
    const run = await archive("pull", "--from", "release", "--dry-run");
    expect(run.code).toBe(1);
    expect(run.out).toContain("no release, already in R2 1");
    expect(run.out).toContain("would fetch           1");
    expect(run.out).not.toContain("bytes written");
    expect(run.out).toContain("  k 404 gone");
    expect(run.out).toContain("  j no status reset");
    expect(JSON.parse((await archive("pull", "--json")).out).matched).toBe(4);
    const wrong = await archive("pull", "--from", "elsewhere");
    expect(wrong.err).toBe("--from takes r2 or release, not elsewhere");
  });
});
