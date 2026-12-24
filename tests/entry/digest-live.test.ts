import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { Usage } from "../../scripts/agents/discovery.mjs";
import { LIMITS, MODELS, digestMarker, fixtureSource, githubClient, liveSource, main, writeSummary } from "../../scripts/agents/digest.mjs";
import { runScript } from "../helpers/run-script";

/** The weekly digest against a stand-in for GitHub and the site: what it asks for, how it reads
 * the answers, and the paths of `main` the fixture run in tests/agents-digest.test.ts leaves out. */
const quiet = { log: () => {} };
const env = { GITHUB_REPOSITORY: "rewire-bio/rewire-benchmark-data" };
const fixtures = () => fixtureSource("tests/agents-digest-fixtures");
const marker = (since: string, until: string) => `text\n<!-- weekly-digest: ${JSON.stringify({ since, until })} -->`;

type Reply = { status?: number; json?: unknown; bytes?: Buffer; text?: string };
/** A fetch that answers from the first route whose text the URL contains, and records each request. */
function fakeFetch(routes: [string, Reply | (() => Reply)][]) {
  const requests: { url: string; method: string; headers: Record<string, string>; body?: string }[] = [];
  const fetchImpl = (async (url: string, init: { method?: string; headers?: Record<string, string>; body?: string } = {}) => {
    requests.push({ url, method: init.method ?? "GET", headers: init.headers ?? {}, body: init.body });
    const found = routes.find(([part]) => url.includes(part));
    if (!found) throw new Error(`no route for ${url}`);
    const reply = typeof found[1] === "function" ? found[1]() : found[1];
    const status = reply.status ?? 200;
    return {
      ok: status < 400,
      status,
      json: async () => reply.json,
      text: async () => reply.text ?? "",
      arrayBuffer: async () => reply.bytes ?? Buffer.alloc(0),
    };
  }) as unknown as typeof fetch;
  return { fetchImpl, requests };
}

/** A zip holding one stored file, as the artifact download gives it. */
function zipOf(name: string, text: string): Buffer {
  const data = Buffer.from(text);
  const file = Buffer.from(name);
  const crc = crc32(data);
  const local = Buffer.alloc(30);
  local.writeUInt32LE(0x04034b50, 0);
  local.writeUInt16LE(20, 4);
  local.writeUInt32LE(crc, 14);
  local.writeUInt32LE(data.length, 18);
  local.writeUInt32LE(data.length, 22);
  local.writeUInt16LE(file.length, 26);
  const central = Buffer.alloc(46);
  central.writeUInt32LE(0x02014b50, 0);
  central.writeUInt16LE(20, 4);
  central.writeUInt16LE(20, 6);
  central.writeUInt32LE(crc, 16);
  central.writeUInt32LE(data.length, 20);
  central.writeUInt32LE(data.length, 24);
  central.writeUInt16LE(file.length, 28);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(1, 8);
  end.writeUInt16LE(1, 10);
  end.writeUInt32LE(46 + file.length, 12);
  end.writeUInt32LE(30 + file.length + data.length, 16);
  return Buffer.concat([local, file, data, central, file, end]);
}
function crc32(bytes: Buffer): number {
  let crc = ~0;
  for (const byte of bytes) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1));
  }
  return ~crc >>> 0;
}

describe("digestMarker", () => {
  it("reads the window a digest issue carries, and nothing from a body without a whole one", () => {
    expect(digestMarker(marker("a", "b"))).toEqual({ since: "a", until: "b" });
    expect(digestMarker("<!-- weekly-digest: {not json} -->")).toBeNull();
    expect(digestMarker('<!-- weekly-digest: {"since":"a"} -->')).toBeNull();
    expect(digestMarker(undefined)).toBeNull();
  });
});

describe("githubClient", () => {
  it("sends the token, reads JSON, bytes and an empty answer, and puts the status on a failure", async () => {
    const { fetchImpl, requests } = fakeFetch([
      ["/gone", { status: 404, text: "Not Found" }],
      ["/empty", { status: 204 }],
      ["/bytes", { bytes: Buffer.from("raw") }],
      ["/thing", { json: { ok: true } }],
    ]);
    const gh = githubClient("secret", fetchImpl);
    expect(await gh.call("POST", "/thing", { a: 1 })).toEqual({ ok: true });
    expect(requests[0]).toMatchObject({ url: "https://api.github.com/thing", method: "POST", body: '{"a":1}' });
    expect(requests[0].headers.authorization).toBe("Bearer secret");
    expect(await gh.call("DELETE", "/empty")).toBeNull();
    expect((await gh.call("GET", "https://uploads.example/bytes", undefined, { raw: true, accept: "application/octet-stream" })).toString()).toBe("raw");
    expect(requests[2]).toMatchObject({ url: "https://uploads.example/bytes" });
    expect(requests[2].headers.accept).toBe("application/octet-stream");
    await expect(gh.call("GET", "/gone")).rejects.toMatchObject({ message: "GET /gone: 404 Not Found", status: 404 });
    await githubClient("", fetchImpl).call("GET", "/thing");
    expect(requests.at(-1)!.headers).not.toHaveProperty("authorization");
  });
});

describe("liveSource", () => {
  const repo = "rewire-bio/rewire-benchmark-data";
  const hundred = Array.from({ length: 100 }, (_, n) => ({ tag_name: `serving/${n}`, published_at: "2026-11-20T00:00:00Z", html_url: `https://github.com/r/${n}`, assets: [] }));
  const routes = (): [string, Reply | (() => Reply)][] => [
    ["/repos/private/repo", { status: 404, text: "Not Found" }],
    ["/labels/digest", { json: { name: "digest" } }],
    ["/labels/missing", { status: 404 }],
    ["/labels/broken", { status: 500, text: "boom" }],
    ["/issues?state=all", { json: [{ number: 1 }, { number: 2, pull_request: {} }] }],
    ["/issues?state=open", { json: [{ number: 3 }, { number: 4, pull_request: {} }] }],
    ["/pulls/7/reviews", { json: [{ id: 70 }] }],
    ["/pulls?state=all", { json: [{ number: 7, updated_at: "2026-11-20T00:00:00Z" }, { number: 6, updated_at: "2026-11-01T00:00:00Z" }] }],
    ["/pulls?state=open", { json: [{ number: 7 }] }],
    ["/actions/workflows/intake.yml/runs", { json: { workflow_runs: [{ id: 900 }] } }],
    ["/actions/runs/900/jobs", { json: { jobs: [{ name: "agent" }] } }],
    ["/actions/artifacts", { json: { artifacts: [{ name: "new", created_at: "2026-11-20T00:00:00Z" }, { name: "old", created_at: "2026-11-01T00:00:00Z" }] } }],
    ["/artifact/good.zip", { bytes: zipOf("usage.json", '{"estimatedUsd":0.21}') }],
    ["/artifact/bad.zip", { bytes: Buffer.from("not a zip") }],
    ["/releases?per_page=100&page=", { json: hundred }],
    ["/assets/5", { bytes: Buffer.from('{"release_id":"r","discrepancies":[]}') }],
    ["/deployment.json", { json: { release_id: "2026-11-20-aaaa" } }],
    [`/repos/${repo}`, { json: { full_name: repo } }],
  ];
  const source = (over: Partial<Parameters<typeof liveSource>[0]> = {}, table = routes()) => {
    const said: string[] = [];
    const { fetchImpl, requests } = fakeFetch(table);
    const src = liveSource({ repo, token: "t", actionsToken: "actions", site: "https://site.example", root: os.tmpdir(), fetchImpl, log: (line: string) => said.push(line), ...over });
    return { src, requests, said };
  };

  it("says whether the token can read a repository", async () => {
    const { src } = source();
    expect(await src.readable(repo)).toEqual({ ok: true });
    expect(await src.readable("private/repo")).toEqual({ ok: false, reason: "404: the token cannot read it" });
    expect(await src.readable("nowhere/else")).toEqual({ ok: false, reason: "error: the token cannot read it" });
    expect(new Date(src.now).toISOString()).toBe(src.now);
  });

  it("lists issues without pull requests, pulls up to the window, reviews and open items", async () => {
    const { src, requests } = source();
    expect(await src.issues(repo, "2026-11-16")).toEqual([{ number: 1 }]);
    expect(requests.at(-1)!.url).toContain("since=2026-11-16");
    expect(await src.openIssues(repo)).toEqual([{ number: 3 }]);
    expect((await src.pulls(repo, "2026-11-16")).map((pull: { number: number }) => pull.number)).toEqual([7]);
    expect(await src.openPulls(repo)).toEqual([{ number: 7 }]);
    expect(await src.reviews(repo, 7)).toEqual([{ id: 70 }]);
  });

  it("tells a missing label from a failure to ask", async () => {
    const { src } = source();
    expect(await src.labelExists(repo, "digest")).toBe(true);
    expect(await src.labelExists(repo, "missing")).toBe(false);
    await expect(src.labelExists(repo, "broken")).rejects.toMatchObject({ status: 500 });
  });

  it("reads workflow runs, jobs and artifacts with the Actions token", async () => {
    const { src, requests } = source();
    expect(await src.runs("intake.yml", "2026-11-16")).toEqual([{ id: 900 }]);
    expect(requests.at(-1)!.headers.authorization).toBe("Bearer actions");
    expect(await src.jobs(900)).toEqual([{ name: "agent" }]);
    expect((await src.artifacts("2026-11-16")).map((artifact: { name: string }) => artifact.name)).toEqual(["new"]);
    const one = source({ actionsToken: "t" });
    await one.src.runs("intake.yml", "2026-11-16");
    expect(one.requests.at(-1)!.headers.authorization).toBe("Bearer t");
  });

  it("reads a run's recorded spend from its artifact, and says when it cannot", async () => {
    const { src, said } = source();
    expect(await src.usage({ name: "expired", expired: true })).toBeNull();
    expect(await src.usage({ name: "good", archive_download_url: "https://api.github.com/artifact/good.zip" })).toEqual({ estimatedUsd: 0.21 });
    expect(await src.usage({ name: "bad", archive_download_url: "https://api.github.com/artifact/bad.zip" })).toBeNull();
    expect(said).toEqual([expect.stringMatching(/^usage\.json not read from bad: /)]);
  });

  it("lists releases, and records a list that stopped at its page limit", async () => {
    const { src, said } = source();
    const releases = await src.releases();
    expect(releases).toHaveLength(300);
    expect(releases[0]).toEqual({ tagName: "serving/0", publishedAt: "2026-11-20T00:00:00Z", url: "https://github.com/r/0", assets: [] });
    expect(src.limits).toEqual([`/repos/${repo}/releases`]);
    expect(said).toEqual([`Page limit reached reading /repos/${repo}/releases`]);
  });

  it("reads the live deployment, or nothing when the site does not answer", async () => {
    expect(await source().src.deployment()).toEqual({ release_id: "2026-11-20-aaaa" });
    expect(await source({}, [["/deployment.json", { status: 503 }]]).src.deployment()).toBeNull();
    expect(await source({}, []).src.deployment()).toBeNull();
  });

  it("reads a release's discrepancies from its asset, and the store from the checkout", async () => {
    const { src, requests } = source();
    const releases = [{ tagName: "kg/a", assets: [{ name: "other.json" }, { name: "discrepancies.json", url: "https://api.github.com/assets/5" }] }, { tagName: "kg/b", assets: [] }];
    expect(await src.discrepancies("kg/a", releases)).toEqual({ release_id: "r", discrepancies: [] });
    expect(requests.at(-1)!.headers.accept).toBe("application/octet-stream");
    expect(await src.discrepancies("kg/b", releases)).toBeNull();
    expect(await src.discrepancies("kg/none", releases)).toBeNull();
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "digest-store-"));
    const store = await source({ root }).src.store();
    expect(store.batches).toEqual([]);
  });
});

describe("discrepancies in the digest", () => {
  it("says so when the newest graph release has no discrepancies file", async () => {
    const source = { ...fixtures(), discrepancies: async () => null };
    const { facts } = await main(["--report-only", "--no-summary"], env, { ...quiet, source });
    expect(facts.discrepancies).toBeNull();
    expect(facts.notes.some((note: string) => /^Could not read discrepancies\.json from kg\//.test(note))).toBe(true);
  });

  it("compares the graph release with itself when none was published in the window", async () => {
    const base = fixtures();
    const releases = (await base.releases()).filter((release: { tagName: string }) => release.tagName.startsWith("kg/")).slice(-1).map((release: object) => ({ ...release, publishedAt: "2026-01-01T00:00:00Z" }));
    const source = { ...base, releases: async () => releases };
    const { facts } = await main(["--report-only", "--no-summary"], env, { ...quiet, source });
    expect(facts.discrepancies.from).toBe(facts.discrepancies.to);
    expect(facts.discrepancies.added).toEqual([]);
    const silent = { ...source, discrepancies: async () => null };
    expect((await main(["--report-only", "--no-summary"], env, { ...quiet, source: silent })).facts.discrepancies).toBeNull();
  });
});

describe("the summary", () => {
  it("is skipped when its worst-case cost would pass the cap", async () => {
    const { facts } = await main(["--dry-run"], env, quiet);
    const said: string[] = [];
    const client = { messages: { create: async () => { throw new Error("must not be called"); } } };
    const result = await writeSummary(client, new Usage(), { system: "s".repeat(9_000_000), facts, log: (line: string) => said.push(line) });
    expect(result.text).toBe("");
    expect(result.reason).toMatch(new RegExp(`^its worst-case cost \\$\\d+\\.\\d{4} would pass the \\$${LIMITS.costUsd} cap$`));
    expect(said).toEqual([`Summary skipped: ${result.reason}.`]);
  });

  it("is noted as missing when the model call fails, returns nothing, or there is no key", async () => {
    const failing = { messages: { create: async () => { throw new Error("overloaded\nsecond line"); } } };
    const failed = await main(["--report-only"], { ...env, ANTHROPIC_API_KEY: "k" }, { ...quiet, source: fixtures(), anthropic: failing });
    expect(failed.body).toContain("- No summary: the model call failed (overloaded).");
    const empty = { messages: { create: async () => ({ stop_reason: "end_turn", usage: { input_tokens: 10, output_tokens: 1 }, content: [] }) } };
    const blank = await main(["--report-only"], { ...env, ANTHROPIC_API_KEY: "k" }, { ...quiet, source: fixtures(), anthropic: empty });
    expect(blank.body).toContain("- No summary: the model returned no text.");
    expect(blank.body).toMatch(/This digest cost an estimated \$\d+\.\d{4} \(summary only\)\./);
    expect(blank.usage.byModel[MODELS.summary]).toBeDefined();
    const keyless = await main(["--report-only"], env, { ...quiet, source: fixtures() });
    expect(keyless.body).toContain("- No summary: ANTHROPIC_API_KEY is not set.");
  });
});

describe("posting the digest", () => {
  const github = (existing: object[], labelStatus?: number) => {
    const calls: [string, string, unknown][] = [];
    return {
      calls,
      call: async (method: string, where: string, body?: unknown) => {
        calls.push([method, where, body]);
        if (method === "GET" && where.includes("/labels/") && labelStatus) throw Object.assign(new Error("label"), { status: labelStatus });
        return { number: 41, html_url: "https://github.com/x/41" };
      },
      all: async () => existing,
    };
  };

  it("updates this week's digest in place and creates the label when the repository has none", async () => {
    const thisWeek = { number: 40, body: marker("2026-11-16T06:30:00.000Z", "2026-11-23T05:00:00.000Z") };
    const gh = github([thisWeek, { number: 39, pull_request: {} }], 404);
    const out = await main(["--no-summary"], { ...env, GH_TOKEN: "t" }, { ...quiet, source: fixtures(), github: gh });
    expect(out.action).toBe("updated");
    expect(out.url).toBe("https://github.com/x/41");
    expect(gh.calls).toContainEqual(["POST", "/repos/rewire-bio/rewire-benchmark-data/labels", { name: "digest", color: "0e8a16", description: "Weekly digest of agent activity" }]);
    expect(gh.calls.find(([method]) => method === "PATCH")![1]).toBe("/repos/rewire-bio/rewire-benchmark-data/issues/40");
    expect(gh.calls.some(([method, where]) => method === "POST" && where.endsWith("/issues"))).toBe(false);
  });

  it("stops when it cannot ask about the label", async () => {
    await expect(main(["--no-summary"], { ...env, GH_TOKEN: "t" }, { ...quiet, source: fixtures(), github: github([], 500) })).rejects.toMatchObject({ status: 500 });
  });

  it("says which window it covers when there is no digest to continue from", async () => {
    const said: string[] = [];
    await main(["--no-summary", "--days", "3"], { ...env, GITHUB_TOKEN: "t" }, { log: (line: string) => said.push(line), source: fixtures(), github: github([]) });
    expect(said).toContain("No digest to continue from; covering the last 3 days.");
    expect(said.some((line) => line.startsWith("opened https://github.com/x/41; closed nothing."))).toBe(true);
  });
});

describe("where the digest is written", () => {
  it("writes the digest, its facts and its token use to --out, and the report to the step summary", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "digest-out-"));
    const summary = path.join(dir, "summary.md");
    const said: string[] = [];
    await main(["--dry-run", "--out", path.join(dir, "out"), "--fixtures", "tests/agents-digest-fixtures", "--root", dir], { ...env, GITHUB_STEP_SUMMARY: summary, DIGEST_REPOS: " rewire-bio/rewire.it , ,rewire-bio/rewire-benchmark-data", DIGEST_SITE: "https://site.example/", GITHUB_SERVER_URL: "https://ghe.example" }, { log: (line: string) => said.push(line) });
    expect(fs.readdirSync(path.join(dir, "out")).sort()).toEqual(["digest.md", "facts.json", "usage.json"]);
    expect(fs.readFileSync(path.join(dir, "out/digest.md"), "utf8")).toMatch(/^# Weekly digest: 2026-11-16 to 2026-11-23\n/);
    const facts = JSON.parse(fs.readFileSync(path.join(dir, "out/facts.json"), "utf8"));
    expect(facts).toMatchObject({ site: "https://site.example", server: "https://ghe.example" });
    expect(JSON.parse(fs.readFileSync(path.join(dir, "out/usage.json"), "utf8"))).toEqual({ byModel: {}, estimatedUsd: 0 });
    expect(fs.readFileSync(summary, "utf8")).toContain("## Weekly digest: 2026-11-16 to 2026-11-23 (dry run)");
    expect(said.some((line) => line.includes("### Token usage"))).toBe(false);
  });

  it("prints the report when it has nowhere else to put it, and with only a step summary prints nothing more", async () => {
    const said: string[] = [];
    await main(["--dry-run"], env, { log: (line: string) => said.push(line) });
    expect(said.at(-1)).toContain("Not posted.");
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "digest-out-"));
    const only: string[] = [];
    await main(["--dry-run"], { ...env, GITHUB_STEP_SUMMARY: path.join(dir, "summary.md") }, { log: (line: string) => only.push(line) });
    expect(only.some((line) => line.includes("Not posted."))).toBe(false);
  });

  it("refuses an argument it does not have", async () => {
    await expect(main(["--weekly"], env, quiet)).rejects.toThrow("unknown argument --weekly");
  });
});

describe("node scripts/agents/digest.mjs", () => {
  const script = path.resolve("scripts/agents/digest.mjs");
  it("prints the fixture digest on a dry run", async () => {
    const run = await runScript(script, { args: ["--dry-run"], env: { GITHUB_STEP_SUMMARY: undefined, GITHUB_REPOSITORY: env.GITHUB_REPOSITORY }, until: (seen) => seen.out.includes("### Token usage") });
    expect(run.error).toBeNull();
    expect(run.out).toContain("## Weekly digest: 2026-11-16 to 2026-11-23 (dry run)");
  });

  it("prints the failure and exits 1", async () => {
    const run = await runScript(script, { args: ["--weekly"], until: (seen) => seen.code !== null });
    expect(run.err).toContain("unknown argument --weekly");
    expect(run.code).toBe(1);
  });
});
