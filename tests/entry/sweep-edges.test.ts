import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";

/** The monthly sweep at its edges: answers from GitHub it cannot read, sources that pin more than
 * one commit, a model call that fails, an issue list it cannot read, the client it makes for
 * itself, and the command line. */
const made = vi.hoisted(() => ({ options: [] as unknown[] }));
vi.mock("@anthropic-ai/sdk", () => ({
  default: class {
    constructor(options: unknown) {
      made.options.push(options);
    }
    messages = { create: async () => { throw Object.assign(new Error("Overloaded\nwith a second line"), { status: 529 }); } };
    beta = { messages: { create: async () => { throw new Error("socket closed"); } } };
  },
}));

import { candidatesFor, fixtureFetch, githubFacts, main } from "../../scripts/agents/sweep.mjs";
import { runScript } from "../helpers/run-script";

const FIXTURES = "tests/agents-sweep-fixtures";
const http = JSON.parse(readFileSync(`${FIXTURES}/http.json`, "utf8"));
const issues = JSON.parse(readFileSync(`${FIXTURES}/issues.json`, "utf8"));
const env = { ANTHROPIC_API_KEY: "key-one", GITHUB_REPOSITORY: "rewire-bio/rewire-benchmark-data", APP_TOKEN: "true", RUN_URL: "https://run/1" };
const args = ["--store-dir", `${FIXTURES}/entities`];
const at = (iso: string) => () => new Date(iso);
const github = { listIssues: async () => issues, ensureLabels: async () => {}, createIssue: async () => ({ html_url: "https://github.com/rewire-bio/rewire-benchmark-data/issues/601" }) };

describe("GitHub answers the sweep cannot read", () => {
  it("counts a repository answer that is not JSON as blocked", async () => {
    const facts = await githubFacts({ owner: "o", repo: "r" }, { fetchImpl: fixtureFetch({ "https://api.github.com/repos/o/r": { text: "<html>busy</html>" } }) as unknown as typeof fetch });
    expect(facts).toEqual({ state: "blocked", detail: "HTTP 200" });
  });

  it("records a tag list it could not read", async () => {
    const facts = await githubFacts({ owner: "o", repo: "r", tagPins: ["abc123"] }, { fetchImpl: fixtureFetch({
      "https://api.github.com/repos/o/r": { json: { full_name: "o/r", html_url: "https://github.com/o/r" } },
      "https://api.github.com/repos/o/r/releases?per_page=10": { json: [] },
      "https://api.github.com/repos/o/r/tags?per_page=100&page=1": { status: 500, json: { message: "server error" } },
    }) as unknown as typeof fetch });
    expect(facts).toMatchObject({ state: "ok", tags_at: {}, tags_error: "HTTP 500" });
  });
});

describe("a record whose sources pin commits", () => {
  const fresh = { tag: "v2.0.0", published_at: "2026-10-01T00:00:00Z", url: "https://github.com/o/tool/releases/v2.0.0" };
  const record = { id: "r", kind: "model", name: "Tool", attributes: { depth_tier: 1, entity_level: "checkpoint", missing_metadata: { version: { reason: "unextracted" } } } };
  const ref = { host: "github", owner: "o", repo: "tool", name: "tool", own: true, exact: true, baseline: "2026-09-16T00:00:00Z", urls: ["https://github.com/o/tool"] };
  const facts = (extra: object) => new Map([["github:o/tool", { state: "ok", archived: false, licence: null, html_url: "https://github.com/o/tool", releases: [fresh], ...extra }]]);

  it("is only noted when they pin more than one, or when the tags could not be read", () => {
    const two = candidatesFor(record, { repos: [{ ...ref, pins: ["1111111122", "2222222233"] }], pages: [] }, { facts: facts({}) });
    expect(two.candidates).toEqual([]);
    expect(two.look).toEqual([expect.objectContaining({ type: "version", detail: expect.stringContaining("the sources pin 2 different commits (11111111, 22222222)") })]);
    const unread = candidatesFor(record, { repos: [{ ...ref, pins: ["1111111122"] }], pages: [] }, { facts: facts({ tags_error: "HTTP 500" }) });
    expect(unread.candidates).toEqual([]);
    expect(unread.look).toEqual([expect.objectContaining({ type: "version", detail: expect.stringContaining("the sources pin 11111111; the tag list was not read (HTTP 500)") })]);
  });
});

describe("a sweep with no client handed to it", () => {
  it("makes its own from the key, and files nothing when every model call fails", async () => {
    made.options.length = 0;
    const lines: string[] = [];
    const created: unknown[] = [];
    const deps = { github: { ...github, createIssue: async (_repo: string, issue: { labels: string[] }) => (created.push(issue.labels), { html_url: "u" }) }, fetch: fixtureFetch(http), now: at("2026-12-01T05:00:00Z"), log: (line: string) => lines.push(line) };
    const run = await main([...args, "--report-only"], env, deps);
    expect(made.options).toEqual([{ apiKey: "key-one", maxRetries: 3, timeout: 300_000 }]);
    expect(lines).toContain("model call failed: Overloaded");
    expect(lines).toContain("model call failed: socket closed");
    expect(run.unconfirmed.length).toBeGreaterThan(0);
    expect(run.unconfirmed.every((u: { reason: string }) => u.reason.includes("call failed ("))).toBe(true);
    expect(created).toEqual([]);
  });
});

describe("an issue list the sweep cannot read", () => {
  const deps = () => ({ github: { ...github, listIssues: async () => { throw new Error("GitHub is down"); } }, fetch: fixtureFetch(http), now: at("2026-12-01T05:00:00Z"), log: () => {} });

  it("is noted in a report, whose plan is then not deduplicated", async () => {
    const run = await main([...args, "--report-only"], env, deps());
    expect(run.summary).toContain("Could not read the existing issues, so the plan is not deduplicated (GitHub is down).");
  });

  it("stops a run that would file issues", async () => {
    await expect(main(args, env, deps())).rejects.toThrow("GitHub is down");
  });
});

describe("the command line", () => {
  it("refuses an argument it does not know", async () => {
    await expect(main(["--dry-run", "--everything"], {}, { now: at("2026-12-01T05:00:00Z"), log: () => {} })).rejects.toThrow("unknown argument --everything");
  });

  it("runs the sweep when started as a command, and exits with 1 when it fails", async () => {
    const script = path.resolve("scripts/agents/sweep.mjs");
    const dry = await runScript(script, { args: ["--dry-run"], env: { GITHUB_STEP_SUMMARY: undefined, GITHUB_REPOSITORY: undefined }, until: (seen) => /dry run/.test(seen.out) });
    expect(dry.error).toBeNull();
    expect(dry.out).toContain("dry run");
    const failed = await runScript(script, { args: ["--everything"], until: (seen) => seen.code !== null });
    expect(failed.code).toBe(1);
    expect(failed.err).toContain("unknown argument --everything");
  });
});
