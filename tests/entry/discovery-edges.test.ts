import path from "node:path";
import { describe, expect, it, vi } from "vitest";

/** The discovery scan at its edges: its GitHub client against a stand-in for GitHub, what it
 * notes when rewire.it or the blog cannot be read, the model client it makes for itself, and the
 * command line. */
const made = vi.hoisted(() => ({ options: [] as unknown[] }));
vi.mock("@anthropic-ai/sdk", () => {
  const reply = (text: string) => ({ content: [{ type: "text", text }], stop_reason: "end_turn", stop_details: null, usage: { input_tokens: 10, output_tokens: 10 } });
  return {
    default: class {
      constructor(options: unknown) {
        made.options.push(options);
      }
      beta = { messages: { stream: (params: { model: string }) => ({ finalMessage: async () => ({ ...reply("scan notes: nothing new"), model: params.model }) }) } };
      messages = { create: async () => reply(JSON.stringify({ candidates: [] })) };
    },
  };
});

import { githubClient, main } from "../../scripts/agents/discovery.mjs";
import { runScript } from "../helpers/run-script";

const FIXTURES = "tests/agents-discovery-fixtures";
const now = new Date("2026-11-17T08:00:00Z");
const quiet = () => {};
const env = { ANTHROPIC_API_KEY: "test", GITHUB_REPOSITORY: "rewire-bio/rewire-benchmark-data" };
const args = ["--store-dir", `${FIXTURES}/entities`, "--report-only"];
const blog = async () => ({ ok: true, status: 200, text: async () => "" });
const noIssues = { listIssues: async () => [], ensureLabels: async () => {}, createIssue: async () => ({}), updateIssue: async () => ({}) };

describe("the GitHub client of the scan", () => {
  type Reply = { status?: number; json?: unknown; text?: string; link?: string };
  function client(answer: (method: string, path: string) => Reply) {
    const requests: { method: string; path: string; body?: string; auth: string }[] = [];
    const fetchImpl = (async (url: string, init: { method: string; headers: Record<string, string>; body?: string }) => {
      const pathOf = url.replace("https://api.github.com", "");
      requests.push({ method: init.method, path: pathOf, body: init.body, auth: init.headers.authorization });
      const reply = answer(init.method, pathOf);
      const status = reply.status ?? 200;
      return { ok: status < 400, status, json: async () => reply.json, text: async () => reply.text ?? "", headers: { get: () => reply.link ?? null } };
    }) as unknown as typeof fetch;
    return { gh: githubClient("token-one", fetchImpl), requests };
  }

  it("reads every page of issues and leaves pull requests out", async () => {
    const { gh, requests } = client((_method, p) =>
      p.endsWith("page=1")
        ? { json: [{ number: 1, title: "One", body: null, html_url: "u1", state: "open", labels: [{ name: "entity-request" }, "tier-1"] }, { number: 2, pull_request: {} }], link: '<x>; rel="next"' }
        : { json: [{ number: 3, title: "Three", body: "text", html_url: "u3", state: "closed" }] },
    );
    const issues = await gh.listIssues("rewire-bio/data");
    expect(issues.map((issue: { number: number; body: string; labels: string[] }) => [issue.number, issue.body, issue.labels])).toEqual([[1, "", ["entity-request", "tier-1"]], [3, "text", []]]);
    expect(requests.map((request) => request.path)).toEqual(["/repos/rewire-bio/data/issues?state=all&per_page=100&page=1", "/repos/rewire-bio/data/issues?state=all&per_page=100&page=2"]);
    expect(requests[0].auth).toBe("Bearer token-one");
  });

  it("creates only the labels the repository lacks, and fails on any other answer", async () => {
    const { gh, requests } = client((method, p) => (method === "GET" && p.endsWith("/labels/tier-1") ? { status: 404, text: "Not Found" } : { json: {} }));
    await gh.ensureLabels("rewire-bio/data", ["entity-request", "tier-1"]);
    expect(requests.filter((request) => request.method === "POST").map((request) => JSON.parse(request.body!).name)).toEqual(["tier-1"]);

    const refused = client(() => ({ status: 403, text: "Resource not accessible" }));
    await expect(refused.gh.ensureLabels("rewire-bio/data", ["tier-1"])).rejects.toThrow("GET /repos/rewire-bio/data/labels/tier-1: 403 Resource not accessible");
    expect(refused.requests).toHaveLength(1);
  });

  it("files and edits an issue, and reads an empty answer as nothing", async () => {
    const { gh, requests } = client((method) => (method === "PATCH" ? { status: 204 } : { json: { number: 9 } }));
    expect(await gh.createIssue("rewire-bio/data", { title: "New" })).toEqual({ number: 9 });
    expect(await gh.updateIssue("rewire-bio/data", 9, { body: "Changed" })).toBeNull();
    expect(requests.map((request) => [request.method, request.path, request.body])).toEqual([
      ["POST", "/repos/rewire-bio/data/issues", '{"title":"New"}'],
      ["PATCH", "/repos/rewire-bio/data/issues/9", '{"body":"Changed"}'],
    ]);
  });
});

describe("a scan that cannot read rewire.it or the blog", () => {
  it("says so in the summary and carries on", async () => {
    const articleGithub = { ...noIssues, listIssues: async () => { throw new Error("403 forbidden"); } };
    const fetchImpl = async () => { throw new Error("network down"); };
    const { summary, planned } = await main(args, { ...env, ARTICLE_TOKEN: "t" }, { now, log: quiet, github: noIssues, articleGithub, fetch: fetchImpl });
    expect(planned).toEqual([]);
    expect(summary).toContain("Could not read rewire-bio/rewire.it issues (403 forbidden); article requests go into the data issues.");
    expect(summary).toContain("Blog index could not be read (network down); published articles were not checked.");
  });
});

describe("a scan with no client handed to it", () => {
  it("makes its own from the key, with retries and a ten minute limit", async () => {
    made.options.length = 0;
    const { planned } = await main(args, { ...env, ANTHROPIC_API_KEY: "key-one" }, { now, log: quiet, github: noIssues, fetch: blog });
    expect(planned).toEqual([]);
    expect(made.options).toEqual([{ apiKey: "key-one", maxRetries: 3, timeout: 600_000 }]);
  });
});

describe("the command line", () => {
  it("refuses an argument it does not know", async () => {
    await expect(main(["--dry-run", "--everything"], {}, { now, log: quiet })).rejects.toThrow("unknown argument --everything");
  });

  it("runs the scan when started as a command, and exits with 1 when it fails", async () => {
    const script = path.resolve("scripts/agents/discovery.mjs");
    const dry = await runScript(script, { args: ["--dry-run", "--fixtures", FIXTURES], env: { GITHUB_STEP_SUMMARY: undefined }, until: (seen) => seen.out.includes("## Discovery scan") });
    expect(dry.error).toBeNull();
    expect(dry.out).toContain("(dry run)");
    const failed = await runScript(script, { args: ["--everything"], until: (seen) => seen.code !== null });
    expect(failed.code).toBe(1);
    expect(failed.err).toContain("unknown argument --everything");
  });
});
