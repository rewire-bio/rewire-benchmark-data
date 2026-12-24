import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { main, watcherGithub } from "../../scripts/agents/watcher.mjs";
import { runScript } from "../helpers/run-script";

/** The disagreement watcher on the paths tests/agents-watcher.test.ts leaves out: a model that
 * declines or fails, the overflow issue, the files it writes, and its GitHub calls. */
const m = vi.hoisted(() => ({ built: [] as unknown[], reply: null as unknown }));
vi.mock("@anthropic-ai/sdk", () => ({
  default: class {
    beta = { messages: { create: async () => m.reply } };
    constructor(options: unknown) {
      m.built.push(options);
    }
  },
}));

const FIXTURES = "tests/agents-watcher-fixtures";
const NEW1 = "discrepancy-0311356983b743d6";
const NEW2 = "discrepancy-44e5640b79522964";
const args = ["--previous", `${FIXTURES}/previous.json`, "--current", `${FIXTURES}/current.json`, "--records", `${FIXTURES}/records.jsonl`];
const env = { GITHUB_REPOSITORY: "rewire-bio/rewire-benchmark-data" };
const quiet = () => {};
const issues = JSON.parse(fs.readFileSync(`${FIXTURES}/issues.json`, "utf8"));
const good = { model: "claude-sonnet-5-5", stop_reason: "end_turn", content: [{ type: "text", text: "The studies use different metrics. Check the metric definitions first." }], usage: { input_tokens: 300, output_tokens: 40 } };

function fakes() {
  const created: { title: string; body: string }[] = [];
  const posted: number[] = [];
  const github = {
    listIssues: async () => issues,
    ensureLabels: async () => {},
    createIssue: async (_repo: string, issue: { title: string; body: string }) => (created.push(issue), { html_url: `https://github.com/rewire-bio/x/issues/${900 + created.length}` }),
    commentBodies: async () => [] as string[],
    comment: async (_repo: string, number: number) => void posted.push(number),
  };
  return { github, created, posted };
}
const anthropic = (create: () => unknown) => ({ beta: { messages: { create: async () => create() } } });
/** The fixture's current release with one finding changed. */
function currentWith(change: (finding: Record<string, unknown>) => void, id = NEW1): string {
  const current = JSON.parse(fs.readFileSync(`${FIXTURES}/current.json`, "utf8"));
  change(current.discrepancies.find((finding: { id: string }) => finding.id === id));
  const file = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "watcher-")), "current.json");
  fs.writeFileSync(file, JSON.stringify(current));
  return file;
}

beforeEach(() => {
  m.built = [];
  m.reply = good;
});

describe("the explanation", () => {
  it("is left out, with the reason, when the model declines or the call fails", async () => {
    const declined = await main([...args, "--report-only"], env, { github: fakes().github, anthropic: anthropic(() => ({ ...good, stop_reason: "refusal" })), log: quiet });
    expect(declined.filed[0].explanationNote).toBe("No explanation: the model declined (no category).");
    const named = await main([...args, "--report-only"], env, { github: fakes().github, anthropic: anthropic(() => ({ ...good, stop_reason: "refusal", stop_details: { category: "bio" } })), log: quiet });
    expect(named.filed[0].explanationNote).toBe("No explanation: the model declined (bio).");
    const said: string[] = [];
    const failing = anthropic(() => {
      throw Object.assign(new Error("Overloaded\nretry later"), { status: 529 });
    });
    const failed = await main([...args, "--report-only"], env, { github: fakes().github, anthropic: failing, log: (line: string) => said.push(line) });
    expect(failed.filed[0].explanationNote).toBe("No explanation: the model call failed (529).");
    expect(said).toContain("explanation call failed: Overloaded");
    const odd = anthropic(() => {
      throw "socket closed";
    });
    expect((await main([...args, "--report-only"], env, { github: fakes().github, anthropic: odd, log: quiet })).filed[0].explanationNote).toBe("No explanation: the model call failed (error).");
  });

  it("comes from a client built with the key when the run is given none", async () => {
    const out = await main([...args, "--report-only"], { ...env, ANTHROPIC_API_KEY: "k" }, { github: fakes().github, log: quiet });
    expect(m.built).toEqual([{ apiKey: "k", maxRetries: 3, timeout: 300_000 }]);
    expect(out.filed[0].issue.body).toContain("The studies use different metrics.");
    const keyless = await main([...args, "--report-only"], env, { github: fakes().github, log: quiet });
    expect(keyless.summary).toContain("ANTHROPIC_API_KEY is not set; leads are filed without the explanation paragraph.");
    expect(keyless.filed[0].explanationNote).toBe("No explanation: ANTHROPIC_API_KEY is not set.");
  });
});

describe("what the watcher files", () => {
  it("lists the leads over the cap in one summary issue", async () => {
    const f = fakes();
    const out = await main([...args, "--max-issues", "1", "--run-url", "https://github.com/run/1"], env, { github: f.github, anthropic: anthropic(() => good), log: quiet });
    expect(out.plan.file).toHaveLength(1);
    expect(out.plan.overflow).toHaveLength(1);
    expect(out.filed.map((entry: { id: string }) => entry.id)).toEqual([out.plan.file[0].finding.id, "overflow"]);
    expect(out.filed[1].url).toBe("https://github.com/rewire-bio/x/issues/902");
    expect(out.summary).toContain(`Over the cap of`);
    const reported = await main([...args, "--max-issues", "1", "--report-only"], env, { github: fakes().github, anthropic: anthropic(() => good), log: quiet });
    expect(reported.filed[1].url).toBeUndefined();
    expect(reported.comments.every((comment: { status: string }) => comment.status === "would post")).toBe(true);
  });

  it("skips a finding already under review that has no lead issue", async () => {
    const current = currentWith((finding) => void (finding.review_state = "reported-upstream"));
    const out = await main(["--dry-run", "--current", current], {}, { log: quiet });
    expect(out.plan.skipped).toContainEqual({ id: NEW1, reason: "already under review (state reported-upstream) with no lead issue found" });
    expect(out.filed.map((entry: { id: string }) => entry.id)).toEqual([NEW2]);
  });

  it("gives the counts when a finding has no study breakdown", async () => {
    const counted = await main(["--dry-run", "--current", currentWith((finding) => void (finding.studies = []))], {}, { log: quiet });
    const body = counted.filed.find((entry: { id: string }) => entry.id === NEW1).issue.body;
    expect(body).toMatch(/This release's file has no per-study breakdown\. Counts: .+\./);
    const bare = await main(["--dry-run", "--current", currentWith((finding) => { delete finding.studies; delete finding.numbers; })], {}, { log: quiet });
    expect(bare.filed.find((entry: { id: string }) => entry.id === NEW1).issue.body).toContain("This release's file has no per-study breakdown. Counts: none.");
  });

  it("says so when both files are the same release", async () => {
    const same = ["--previous", `${FIXTURES}/current.json`, "--current", `${FIXTURES}/current.json`, "--records", `${FIXTURES}/records.jsonl`, "--report-only"];
    const out = await main(same, env, { github: fakes().github, log: quiet });
    expect(out.summary).toContain("The previous and current files are the same release; nothing can have changed.");
    expect(out.filed).toEqual([]);
  });
});

describe("where the watcher writes", () => {
  it("writes the summary, the plan, each issue, each comment and its token use to --out", async () => {
    const out = fs.mkdtempSync(path.join(os.tmpdir(), "watcher-out-"));
    const summary = path.join(out, "step.md");
    const said: string[] = [];
    const run = await main(["--dry-run", "--out", path.join(out, "files"), "--issues", `${FIXTURES}/issues.json`], { GITHUB_STEP_SUMMARY: summary }, { log: (line: string) => said.push(line) });
    const written = fs.readdirSync(path.join(out, "files")).sort();
    expect(written).toEqual([`1-${run.filed[0].id}.md`, `2-${run.filed[1].id}.md`, "comment-1-issue-210.md", "comment-2-issue-400.md", "plan.json", "summary.md", "usage.json"].sort());
    const plan = JSON.parse(fs.readFileSync(path.join(out, "files/plan.json"), "utf8"));
    expect(plan.mode).toBe("dry run");
    expect(plan.filed[0]).not.toHaveProperty("facts");
    expect(fs.readFileSync(path.join(out, "files", `1-${run.filed[0].id}.md`), "utf8")).toMatch(/^# .+\n\nLabels: .+; assignee: timini\n\n/);
    expect(fs.readFileSync(summary, "utf8")).toBe(`${run.summary}\n`);
    expect(said).toEqual(["Estimated cost of this run: $0.0000"]);
  });

  it("refuses a live run without its three files, and an argument it does not have", async () => {
    await expect(main(["--previous", "a.json"], env, { log: quiet })).rejects.toThrow("--previous, --current and --records are required outside a dry run");
    await expect(main(["--loud"], env, { log: quiet })).rejects.toThrow("unknown argument --loud");
  });
});

describe("watcherGithub", () => {
  type Reply = { status?: number; json?: unknown; text?: string };
  function client(answer: (url: string, method: string) => Reply) {
    const requests: { url: string; method: string; body?: string; headers: Record<string, string> }[] = [];
    const fetchImpl = (async (url: string, init: { method?: string; body?: string; headers?: Record<string, string> } = {}) => {
      const method = init.method ?? "GET";
      requests.push({ url, method, body: init.body, headers: init.headers ?? {} });
      const reply = answer(url, method);
      const status = reply.status ?? 200;
      return { ok: status < 400, status, json: async () => reply.json, text: async () => reply.text ?? "", headers: { get: () => null } };
    }) as unknown as typeof fetch;
    return { gh: watcherGithub("secret", fetchImpl), requests };
  }
  const repo = "rewire-bio/rewire-benchmark-data";

  it("reads every page of an issue's comments", async () => {
    const full = Array.from({ length: 100 }, (_, n) => ({ body: `comment ${n}` }));
    const { gh, requests } = client((url) => ({ json: url.endsWith("page=1") ? full : [{ body: "last" }, {}] }));
    const bodies = await gh.commentBodies(repo, 7);
    expect(bodies).toHaveLength(102);
    expect(bodies.slice(-2)).toEqual(["last", ""]);
    expect(requests.map((request) => request.url)).toEqual([1, 2].map((page) => `https://api.github.com/repos/${repo}/issues/7/comments?per_page=100&page=${page}`));
    expect(requests[0].headers.authorization).toBe("Bearer secret");
    await expect(client(() => ({ status: 403 })).gh.commentBodies(repo, 7)).rejects.toThrow("GET comments of #7: 403");
  });

  it("posts a comment, and says why when GitHub refuses it", async () => {
    const { gh, requests } = client(() => ({ status: 201, json: { id: 1 } }));
    expect(await gh.comment(repo, 7, "Severity rose.")).toEqual({ id: 1 });
    expect(requests[0]).toMatchObject({ url: `https://api.github.com/repos/${repo}/issues/7/comments`, method: "POST", body: '{"body":"Severity rose."}' });
    await expect(client(() => ({ status: 422, text: "Validation Failed" })).gh.comment(repo, 7, "x")).rejects.toThrow("POST comment on #7: 422 Validation Failed");
  });

  it("lists issues, makes sure of the labels and opens an issue through the shared client", async () => {
    const { gh, requests } = client((url, method) => {
      if (method === "POST") return { status: 201, json: { html_url: "https://github.com/x/1" } };
      if (url.includes("/labels/")) return { json: { name: "lead" } };
      return { json: [{ number: 1, title: "One", state: "open" }, { number: 2, pull_request: {} }] };
    });
    expect((await gh.listIssues(repo)).map((issue: { number: number }) => issue.number)).toEqual([1]);
    await gh.ensureLabels(repo, ["lead"]);
    expect(await gh.createIssue(repo, { title: "A lead", body: "b" })).toEqual({ html_url: "https://github.com/x/1" });
    expect(requests.map((request) => request.method)).toEqual(["GET", "GET", "POST"]);
  });
});

describe("node scripts/agents/watcher.mjs", () => {
  const script = path.resolve("scripts/agents/watcher.mjs");
  it("prints the plan for the fixtures on a dry run", async () => {
    const run = await runScript(script, { args: ["--dry-run"], env: { GITHUB_STEP_SUMMARY: undefined }, until: (seen) => seen.out.includes("Estimated cost of this run") });
    expect(run.error).toBeNull();
    expect(run.out).toContain("### Lead issues");
    expect(run.out).toContain("Estimated cost of this run: $0.0000");
  });

  it("prints the failure and exits 1", async () => {
    const run = await runScript(script, { args: ["--loud"], until: (seen) => seen.code !== null });
    expect(run.err).toContain("unknown argument --loud");
    expect(run.code).toBe(1);
  });
});
