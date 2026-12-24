import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BOT_LOGIN, LIMITS, VERDICT_MARKER, changeRows, earlierPasses, githubClient, main, mechanicalProblems, possibleDuplicates, revisionCloses, storeDiff, tieStoreDiff, verdictMarker } from "../../scripts/agents/reviewer.mjs";
import { runScript } from "../helpers/run-script";

/** The reviewer agent on the paths tests/agents-reviewer.test.ts leaves out: its GitHub calls, a
 * model that declines or pauses, pull requests it skips, slow checks, and the files it writes. */
const m = vi.hoisted(() => ({ built: [] as unknown[], client: null as unknown }));
vi.mock("@anthropic-ai/sdk", () => ({
  default: class {
    constructor(options: unknown) {
      m.built.push(options);
      return m.client as object;
    }
  },
}));

const FIXTURES = "tests/agents-reviewer-fixtures";
const UPDATE = `${FIXTURES}/update`;
const now = () => new Date("2026-11-19T12:00:00Z");
const quiet = () => {};
const read = (file: string) => JSON.parse(fs.readFileSync(file, "utf8"));
const lines = (file: string) => fs.readFileSync(file, "utf8").trim().split("\n").map((line) => JSON.parse(line));
const batch = lines(`${FIXTURES}/batch.jsonl`);
const pull = read(`${FIXTURES}/pull.json`);
const fixtureReview = read(`${FIXTURES}/review.json`);
const allPass = {
  records: batch.filter((record) => record.kind !== "source").map((record) => ({
    id: record.id,
    fields: ["name", "description", "areas", "entity_level", "version", "access", "licence", "training_data", "task", "scope_note", "species", "repository", "limitations", "source_ids"].map((field) => ({ field, verdict: "pass", problem: "", evidence: "README" })),
  })),
  unopened: [],
};
const env = { ANTHROPIC_API_KEY: "k", GITHUB_REPOSITORY: "rewire-bio/rewire-benchmark-data" };

type Check = { name: string; status: string; conclusion?: string };
function fakes(options: { review?: unknown; checks?: Check[][]; pullOver?: object; refuse?: number; merge?: { ok: boolean; output: string }; stream?: object[]; structured?: object } = {}) {
  const posted: { event: string; body: string; by: string }[] = [];
  const comments: string[] = [];
  const commands: string[] = [];
  const rounds = [...(options.checks ?? [[{ name: "checks (store)", status: "completed", conclusion: "success" }]])];
  const client = (by: string) => ({
    getPull: async () => ({ ...pull, ...options.pullOver }),
    files: async () => pull.files,
    reviews: async () => [],
    checkRuns: async () => (rounds.length > 1 ? rounds.shift()! : rounds[0]),
    review: async (_repo: string, _n: number, review: { event: string; body: string }) => {
      if (by === "bot" && review.event !== "COMMENT") throw Object.assign(new Error("refused"), { status: options.refuse ?? 422 });
      posted.push({ event: review.event, body: review.body, by });
    },
    comment: async (_repo: string, _n: number, body: string) => void comments.push(body),
  });
  const streamed = [...(options.stream ?? [{ stop_reason: "end_turn", content: [{ type: "text", text: "notes" }] }])];
  const requests: { messages: unknown[] }[] = [];
  const anthropic = {
    beta: { messages: { stream: (request: { model: string; messages: unknown[] }) => ({ finalMessage: async () => {
      requests.push({ messages: [...request.messages] });
      return { model: request.model, usage: { input_tokens: 2000, output_tokens: 500 }, ...(streamed.length > 1 ? streamed.shift() : streamed[0]) };
    } }) } },
    messages: { create: async () => options.structured ?? { stop_reason: "end_turn", content: [{ type: "text", text: JSON.stringify(options.review ?? fixtureReview) }], usage: { input_tokens: 500, output_tokens: 500 } } },
  };
  const fetches = read(`${FIXTURES}/fetches.json`);
  const fetchImpl = async (url: string) => new Response(`bytes ${url}`, { status: fetches[url] ? 200 : 404, headers: { "content-type": "text/html" } });
  const run = (cmd: string, args: string[]) => (commands.push([cmd, ...args].join(" ")), options.merge ?? { ok: true, output: "" });
  return { posted, comments, commands, requests, anthropic, deps: { github: client("bot"), approver: client("approver"), anthropic, fetch: fetchImpl, run, now, log: quiet, sleep: async () => {} } };
}
function rootWithBatch(): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "reviewer-"));
  fs.mkdirSync(path.join(dir, "data/omics/intake-250-20261119"), { recursive: true });
  fs.copyFileSync(`${FIXTURES}/batch.jsonl`, path.join(dir, "data/omics/intake-250-20261119/batch.jsonl"));
  fs.mkdirSync(path.join(dir, "data/entities"), { recursive: true });
  return dir;
}
const review = (mode: string, f: ReturnType<typeof fakes>, more: Record<string, string> = {}, extra: string[] = []) =>
  main(["--pr", "296", "--mode", mode, "--root", rootWithBatch(), ...extra], { ...env, ...more }, f.deps);

afterEach(() => void vi.restoreAllMocks());

describe("githubClient", () => {
  type Reply = { status?: number; json?: unknown; text?: string };
  function client(answer: (url: string, method: string) => Reply) {
    const requests: { url: string; method: string; body?: string; headers: Record<string, string> }[] = [];
    const fetchImpl = (async (url: string, init: { method: string; body?: string; headers: Record<string, string> }) => {
      requests.push({ url, method: init.method, body: init.body, headers: init.headers });
      const reply = answer(url, init.method);
      const status = reply.status ?? 200;
      return { ok: status < 400, status, json: async () => reply.json, text: async () => reply.text ?? "" };
    }) as unknown as typeof fetch;
    return { gh: githubClient("secret", fetchImpl), requests };
  }
  const repo = "rewire-bio/rewire-benchmark-data";
  const hundred = (make: (n: number) => object) => Array.from({ length: 100 }, (_, n) => make(n));

  it("reads a pull request, every page of its files and reviews, and a commit's check runs", async () => {
    const { gh, requests } = client((url) => {
      if (url.includes("/files")) return { json: url.endsWith("page=1") ? hundred((n) => ({ filename: `f${n}`, status: "added", patch: "+x", sha: "ignored" })) : [{ filename: "last", status: "modified" }] };
      if (url.includes("/reviews")) return { json: url.endsWith("page=1") ? hundred((n) => ({ id: n, user: { login: "someone" }, state: "COMMENTED", commit_id: "c", body: "b" })) : [{ id: 100 }] };
      if (url.includes("/check-runs")) return { json: { check_runs: [{ name: "kb", status: "completed", conclusion: "success", id: 1 }] } };
      return { json: { number: 7, title: "Add records", user: { login: "rewire-bot[bot]" }, state: "open", head: { sha: "abc" }, html_url: "https://github.com/x/7", body: "ignored" } };
    });
    expect(await gh.getPull(repo, 7)).toEqual({ number: 7, title: "Add records", author: "rewire-bot[bot]", state: "open", head_sha: "abc", html_url: "https://github.com/x/7" });
    expect(requests[0].headers.authorization).toBe("Bearer secret");
    const files = await gh.files(repo, 7);
    expect(files).toHaveLength(101);
    expect(files[0]).toEqual({ filename: "f0", status: "added", patch: "+x" });
    const reviews = await gh.reviews(repo, 7);
    expect(reviews).toHaveLength(101);
    expect(reviews[0]).toEqual({ id: 0, user: "someone", state: "COMMENTED", commit_id: "c", body: "b" });
    expect(reviews[100]).toEqual({ id: 100, user: undefined, state: undefined, commit_id: undefined, body: undefined });
    expect(await gh.checkRuns(repo, "abc")).toEqual([{ name: "kb", status: "completed", conclusion: "success" }]);
  });

  it("posts a review and a comment, and puts the status on a failure", async () => {
    const { gh, requests } = client((_url, method) => (method === "POST" ? { status: 201, json: { id: 1 } } : { status: 204 }));
    await gh.review(repo, 7, { body: "Looks right.", event: "COMMENT", commit_id: "abc" });
    await gh.comment(repo, 7, "A note.");
    expect(requests.map((request) => [request.url.replace("https://api.github.com", ""), request.body])).toEqual([
      [`/repos/${repo}/pulls/7/reviews`, '{"body":"Looks right.","event":"COMMENT","commit_id":"abc"}'],
      [`/repos/${repo}/issues/7/comments`, '{"body":"A note."}'],
    ]);
    await expect(client(() => ({ status: 422, text: "Unprocessable" })).gh.review(repo, 7, { body: "b", event: "APPROVE", commit_id: "abc" })).rejects.toMatchObject({ status: 422, message: `POST /repos/${repo}/pulls/7/reviews: 422 Unprocessable` });
  });
});

describe("reading the store diff", () => {
  it("reports an added or removed line that is not a record", () => {
    const diff = storeDiff([{ filename: "data/entities/models.jsonl", status: "modified", patch: '@@ -1 +1,2 @@\n+not json at all\n-{"name":"no id"}\n+\n {"id":"context"}' }]);
    expect(diff.problems).toEqual([
      "data/entities/models.jsonl: a added line is not a record: not json at all",
      'data/entities/models.jsonl: a removed line is not a record: {"name":"no id"}',
    ]);
  });

  it("leaves a replaced line it cannot parse to the hash checks", () => {
    const change = { id: "model-a", base_sha256: "0".repeat(64), sha256: "1".repeat(64), record: { id: "model-a" } };
    const diff = { records: new Map([["model-a", { added: ['{"id":"model-a"}'], removed: ["{broken"] }]]), provenance: new Set(["model-a"]), problems: [] };
    const tie = tieStoreDiff(diff as never, { batch: [], changes: [change] });
    expect(tie.before.has("model-a")).toBe(false);
    expect(tie.problems.some((problem: { text: string }) => problem.text.includes("not the base_sha256"))).toBe(true);
  });

  it("fails a change whose committed record could not be read, and one that changes nothing", () => {
    const record = { id: "model-a", kind: "model", name: "A", source_ids: ["source-a"] };
    const unread = changeRows([{ ...record, change: {} }], { records: [] }, []);
    expect(unread).toEqual([expect.objectContaining({ id: "model-a", field: "change", sources: "source-a", verdict: "fail" })]);
    expect(changeRows([{ id: "model-a", kind: "model", name: "A", change: {} }], { records: [] }, [])[0].sources).toBe("");
    const same = changeRows([{ ...record, change: { fields: [] } }], { records: [] }, []);
    expect(same).toEqual([expect.objectContaining({ field: "change", verdict: "fail", note: "changes.jsonl holds the record unchanged" })]);
  });
});

describe("earlierPasses", () => {
  const body = (payload: string) => `A review.\n<!-- ${VERDICT_MARKER}: ${payload} -->`;
  it("carries nothing over from a marker it cannot read", () => {
    expect(earlierPasses([{ user: BOT_LOGIN, body: body("{not json}") }])).toBeNull();
    expect(earlierPasses([{ user: BOT_LOGIN, body: body('{"head_sha":"abc"}') }])).toBeNull();
    expect(earlierPasses([{ user: "someone-else", body: body('{"passed":{}}') }, { user: BOT_LOGIN, body: "no marker" }])).toBeNull();
    expect(earlierPasses(undefined as never)).toBeNull();
  });
});

describe("links and duplicates", () => {
  const model = (over: object = {}) => ({ id: "model-a", kind: "model", name: "Alpha Net", facets: { areas: [] }, source_ids: ["source-a"], links: [], attributes: {}, ...over });
  const store = { storeNames: new Map<string, string>(), storeSourceIds: new Set(["source-a"]), storeKinds: new Map([["family-a", "model"], ["dataset-a", "dataset"]]) };
  const texts = (problems: { field: string; text: string }[], field: string) => problems.filter((problem) => problem.field === field).map((problem) => problem.text);

  it("fails a link to nowhere, a link the kinds do not allow, and a link kg.json gives no locator for", () => {
    const links = [{ relation: "family", target_id: "nowhere" }, { relation: "uses_data", target_id: "dataset-a" }, { relation: "variant_of", target_id: "family-a" }];
    const receipt = { links: [{ from: "model-a", relation: "variant_of", to: "family-a", locator: "README, Models" }, { from: "model-a", relation: "uses_data", to: "dataset-a", locator: " " }] };
    expect(texts(mechanicalProblems([model({ links })], { ...store, receipt }), "links")).toEqual([
      "family nowhere: the target is neither in this pull request nor in the store",
      "family nowhere has no locator in kg.json",
      "uses_data cannot link a model to a dataset (dataset-a), or the intake agent does not write it",
      "uses_data dataset-a has no locator in kg.json",
    ]);
  });

  it("fails a possible duplicate without a ruling, and a record ruled the same as a stored one", () => {
    const kgDuplicates = new Map([["model-a", [{ id: "stored-1", kind: "model", label: "Alpha Net" }, { id: "stored-2", kind: "model", label: "AlphaNet" }]]]);
    const receipt = { duplicate_rulings: [{ entity: "alpha net", id: "stored-2", ruling: "same" }, { entity: "Other", id: "stored-1", ruling: "different" }] };
    expect(texts(mechanicalProblems([model()], { ...store, receipt, kgDuplicates }), "duplicates")).toEqual([
      'possible duplicate stored-1 ("Alpha Net") in the store has no ruling in kg.json',
      "ruled the same as stored-2, so it should not have been added",
    ]);
  });

  it("searches the graph for each new entity and keeps the name matches that need a ruling", async () => {
    const hit = (id: string, label: string, matched: string[], types = ["rb:Model"]) => ({ iri: `iri:${id}`, label, matched, types });
    const asked: unknown[] = [];
    const kg = {
      search: async (name: string, options: unknown) => {
        asked.push([name, options]);
        if (name === "Broken") throw new Error("search timed out");
        if (name === "Quiet") return {};
        return { results: [hit("stored-1", "Alpha Net", ["label"]), hit("stored-1", "Alpha Net", ["label"]), hit("stored-2", "Alpha Net", ["description"]), hit("model-a", "Alpha Net", ["label"]), hit("stored-3", "Alpha Net", ["label"], ["rb:Unknown"]), { iri: "iri:stored-4", label: "Alpha Net" }] };
      },
      idOf: (iri: string) => iri.slice(4),
      kindOfClass: (type: string) => (type === "rb:Model" ? "model" : undefined),
    };
    const failures: { step: string; entity?: string; error: string }[] = [];
    const records = [model(), model({ id: "bench-a", kind: "benchmark", name: "Broken" }), model({ id: "data-a", kind: "dataset", name: "Quiet" }), { id: "source-a", kind: "source", name: "Source" }];
    const found = await possibleDuplicates(records, { kg, failures });
    expect(found.get("model-a")).toEqual([{ id: "stored-1", kind: "model", label: "Alpha Net", match: "search" }]);
    expect(found.get("bench-a")).toEqual([]);
    expect(found.get("data-a")).toEqual([]);
    expect(found.has("source-a")).toBe(false);
    expect(asked[0]).toEqual(["Alpha Net", { kinds: ["model", "method"], limit: 10 }]);
    expect(asked[1]).toEqual(["Broken", { kinds: ["benchmark"], limit: 10 }]);
    expect(failures).toEqual([{ step: "reviewer_duplicate_search", entity: "Broken", error: "search timed out" }]);
  });
});

describe("the verdict marker", () => {
  const row = (n: number, verdict: string, note = "") => ({ id: `model-${n}`, kind: "model", field: "name", value: `Model ${n}`, sources: "source-a", verdict, note });
  const parse = (marker: string) => JSON.parse(marker.slice(`<!-- ${VERDICT_MARKER}: `.length, -" -->".length));

  it("drops the passes when they alone make it too long", () => {
    const rows = [row(0, "fail", "wrong name"), ...Array.from({ length: 1500 }, (_, n) => row(n + 1, "pass"))];
    const marker = verdictMarker({ rows, verdict: "request changes", headSha: "abc" });
    expect(marker.length).toBeLessThanOrEqual(30000);
    expect(parse(marker)).toMatchObject({ head_sha: "abc", problems: [{ id: "model-0", field: "name", verdict: "fail", note: "" }] });
    expect(parse(marker)).not.toHaveProperty("passed");
  });

  it("lists fewer rows, and says how many it left out, when the failures alone are too long", () => {
    const rows = Array.from({ length: 1200 }, (_, n) => row(n, "fail", "wrong"));
    const marker = verdictMarker({ rows, verdict: "request changes" });
    const read = parse(marker);
    expect(marker.length).toBeLessThanOrEqual(30000);
    expect(read.problems.length).toBeLessThan(1200);
    expect(read.truncated).toBe(1200 - read.problems.length);
  });
});

describe("revisionCloses", () => {
  it("lists each record the revision removed as the same as a stored one, with the links that moved", () => {
    const revision = {
      fields: [
        { action: "close", id: "model-new", same_as: "model-stored", closed_record: { kind: "model", name: "Alpha Net", description: "A model." }, store_record: { name: "Alpha Net (stored)" }, shared: ["https://example.org/alpha"], report_on: "family-a" },
        { action: "close", id: "model-bare" },
        { action: "amend", id: "model-other" },
      ],
      derived: [{ field: "links", id: "variant-a", moved: [{ from: "model-new", to: "model-stored", relation: "family" }, { from: "elsewhere", to: "x", relation: "family" }] }, { field: "links", id: "variant-b" }, { field: "name", id: "variant-c" }],
    };
    const closes = revisionCloses(revision);
    expect(closes).toHaveLength(2);
    expect(closes[0]).toMatchObject({ removed_record: { id: "model-new", kind: "model", name: "Alpha Net", description: "A model." }, addresses_in_common: ["https://example.org/alpha"], report_on: "family-a" });
    expect(closes[0].moved_links).toEqual([expect.objectContaining({ id: "variant-a", relation: "family" })]);
    expect(closes[1]).toMatchObject({ removed_record: { id: "model-bare" }, addresses_in_common: [], moved_links: [], report_on: "" });
    expect(revisionCloses(null)).toEqual([]);
  });
});

describe("the model review", () => {
  it("is reported as failed when the model declines, and every field is then unverifiable", async () => {
    const said: string[] = [];
    const f = fakes({ stream: [{ stop_reason: "refusal", content: [] }] });
    const out = await main(["--pr", "296", "--mode", "report-only", "--root", rootWithBatch()], env, { ...f.deps, log: (line: string) => said.push(line) });
    expect(said).toContain("review refused (no category)");
    expect(out.body).toContain("The model review failed: the review call was refused. Every field it would have judged is unverifiable.");
    expect(out.verdict).not.toBe("approve");
    const named = fakes({ stream: [{ stop_reason: "refusal", stop_details: { category: "cyber" }, content: [] }] });
    const again: string[] = [];
    await main(["--pr", "296", "--mode", "report-only", "--root", rootWithBatch()], env, { ...named.deps, log: (line: string) => again.push(line) });
    expect(again).toContain("review refused (cyber)");
  });

  it("resumes a paused turn with what the model has said so far", async () => {
    const paused = { stop_reason: "pause_turn", content: [{ type: "text", text: "still reading" }] };
    const f = fakes({ review: allPass, stream: [paused, { stop_reason: "end_turn", content: [{ type: "text", text: "notes" }] }] });
    const out = await review("report-only", f);
    expect(f.requests).toHaveLength(2);
    expect(f.requests[1].messages.at(-1)).toEqual({ role: "assistant", content: paused.content });
    expect(out.verdict).toBe("approve");
  });

  it("is reported as failed when it never finishes, or its notes cannot be structured", async () => {
    const never = await review("report-only", fakes({ stream: [{ stop_reason: "pause_turn", content: [] }] }));
    expect(never.body).toContain("The model review failed: the review did not finish within its resumes.");
    const garbled = await review("report-only", fakes({ structured: { stop_reason: "end_turn", content: [{ type: "text", text: "not json" }], usage: { input_tokens: 1, output_tokens: 1 } } }));
    expect(garbled.body).toContain("The model review failed: could not parse the structured review.");
    const cut = await review("report-only", fakes({ structured: { stop_reason: "max_tokens", content: [], usage: { input_tokens: 1, output_tokens: 1 } } }));
    expect(cut.body).toContain("The model review failed: could not structure the review notes.");
  });

  it("names what the reviewer could not open", async () => {
    const out = await review("report-only", fakes({ review: { ...allPass, unopened: ["https://example.org/paywalled"] } }));
    expect(out.body).toContain("The reviewer could not open: https://example.org/paywalled");
  });

  it("uses a client built with the key when the run is given none", async () => {
    const f = fakes({ review: allPass });
    m.built = [];
    m.client = f.anthropic;
    const out = await main(["--pr", "296", "--mode", "report-only", "--root", rootWithBatch()], env, { ...f.deps, anthropic: undefined });
    expect(m.built).toEqual([{ apiKey: "k", maxRetries: 3, timeout: 600_000 }]);
    expect(out.verdict).toBe("approve");
  });
});

describe("pull requests the reviewer does not review", () => {
  it("skips without a key, and says so", async () => {
    const said: string[] = [];
    expect(await main(["--pr", "296"], { GITHUB_REPOSITORY: env.GITHUB_REPOSITORY }, { log: (line: string) => said.push(line), now })).toEqual({ outcome: "no key" });
    expect(said).toEqual(["## Reviewer, 2026-11-19\n\nSkipped: the ANTHROPIC_API_KEY secret is not set (docs/agents.md).\n"]);
    const summary = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "reviewer-")), "summary.md");
    await main(["--pr", "296"], { GITHUB_STEP_SUMMARY: summary }, { log: quiet, now });
    expect(fs.readFileSync(summary, "utf8")).toContain("Skipped: the ANTHROPIC_API_KEY secret is not set");
  });

  it("skips a pull request that is closed, or holds no batch", async () => {
    expect((await review("comment", fakes({ pullOver: { state: "closed" } }))).outcome).toBe("skipped: pull request is not open");
    const f = fakes();
    const none = await main(["--pr", "296", "--root", rootWithBatch()], env, { ...f.deps, github: { ...f.deps.github, files: async () => ["README.md", { filename: "docs/agents.md" }] } });
    expect(none.outcome).toBe("skipped: no batch.jsonl or changes.jsonl in the pull request");
  });

  it("reviews another author's pull request only when asked to", async () => {
    const f = fakes({ review: allPass, pullOver: { author: "timini" } });
    expect((await review("report-only", f)).outcome).toBe(`skipped: author is timini, not ${BOT_LOGIN}`);
    expect((await review("report-only", f, {}, ["--any-author"])).outcome).toBe("not posted (report-only): approve");
  });

  it("needs a pull request number, a mode it has and arguments it knows", async () => {
    await expect(main([], env, { log: quiet, now })).rejects.toThrow("--pr <n> is required outside --dry-run and --worktree");
    await expect(main(["--pr", "1", "--mode", "merge"], env, { log: quiet, now })).rejects.toThrow("unknown mode merge");
    await expect(main(["--fast"], env, { log: quiet, now })).rejects.toThrow("unknown argument --fast");
  });
});

describe("approving", () => {
  it("waits for checks still running, then approves", async () => {
    const running = [{ name: "kb", status: "in_progress" }, { name: "review", status: "in_progress" }];
    const f = fakes({ review: allPass, checks: [running, [{ name: "kb", status: "completed", conclusion: "success" }]] });
    const naps: number[] = [];
    const out = await main(["--pr", "296", "--mode", "approve", "--root", rootWithBatch()], { ...env, APPROVER_TOKEN: "t" }, { ...f.deps, sleep: async (ms: number) => void naps.push(ms) });
    expect(naps).toEqual([30000]);
    expect(out.outcome).toBe("approved; auto-merge enabled");
  });

  it("comments instead when the checks are still running after the wait", async () => {
    const f = fakes({ review: allPass, checks: [[{ name: "kb", status: "in_progress" }]] });
    const start = Date.now();
    const clock = vi.spyOn(Date, "now").mockReturnValueOnce(start).mockReturnValue(start + (LIMITS.ciWaitMinutes + 1) * 60_000);
    const out = await review("approve", f, { APPROVER_TOKEN: "t" });
    clock.mockRestore();
    expect(out.outcome).toBe("not approved: CI pending");
    expect(f.posted).toEqual([expect.objectContaining({ event: "COMMENT", by: "approver" })]);
    expect(out.body).toContain(`CI is pending (1 checks still running after ${LIMITS.ciWaitMinutes} minutes).`);
  });

  it("says so, on the pull request too, when auto-merge cannot be enabled", async () => {
    const f = fakes({ review: allPass, merge: { ok: false, output: "auto-merge is not allowed for this repository" } });
    const out = await review("approve", f, { APPROVER_TOKEN: "t" });
    expect(out.outcome).toBe("approved; auto-merge failed");
    expect(f.comments).toEqual(["The reviewer agent approved this pull request but could not enable auto-merge: auto-merge is not allowed for this repository"]);
  });

  it("posts a refused request for changes as a comment, and stops on any other refusal", async () => {
    const f = fakes();
    const out = await review("approve", f);
    expect(out.outcome).toBe("requested changes");
    expect(f.posted).toHaveLength(1);
    expect(f.posted[0].event).toBe("COMMENT");
    expect(f.posted[0].body).toMatch(/\(Posted as a comment: GitHub refused REQUEST_CHANGES from this identity\.\)$/);
    await expect(review("approve", fakes({ refuse: 403 }))).rejects.toMatchObject({ status: 403 });
  });
});

describe("a change that cites a source already in the store", () => {
  function rootWithChange(): string {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "reviewer-"));
    fs.mkdirSync(path.join(dir, "data/omics/update-9998-20261119"), { recursive: true });
    fs.copyFileSync(`${UPDATE}/changes.jsonl`, path.join(dir, "data/omics/update-9998-20261119/changes.jsonl"));
    fs.mkdirSync(path.join(dir, "data/entities"), { recursive: true });
    fs.copyFileSync(`${UPDATE}/batch.jsonl`, path.join(dir, "data/entities/sources.jsonl"));
    return dir;
  }
  const upull = read(`${UPDATE}/pull.json`);
  const run = (status: number) => {
    const f = fakes({ review: read(`${UPDATE}/review.json`) });
    const github = { ...f.deps.github, getPull: async () => upull, files: async () => upull.files.filter((file: { filename: string }) => !file.filename.endsWith("/batch.jsonl")) };
    const fetchImpl = async (url: string) => new Response(`bytes ${url}`, { status, headers: { "content-type": "text/html" } });
    return main(["--pr", "9999", "--mode", "report-only", "--root", rootWithChange()], env, { ...f.deps, github, fetch: fetchImpl });
  };

  it("fetches that source for its text, or says it could not", async () => {
    expect((await run(200)).body).toMatch(/`update-9998-20261119-source-[a-z0-9-]+` https:\/\/github\.com\/Illumina\/SpliceAI: stored source the change cites, fetched for its text/);
    expect((await run(404)).body).toMatch(/https:\/\/github\.com\/Illumina\/SpliceAI \(stored source the change cites\): could not fetch \(/);
  });
});

describe("where the reviewer writes", () => {
  it("writes the result, the review, the model's notes and its token use to --out", async () => {
    const out = fs.mkdtempSync(path.join(os.tmpdir(), "reviewer-out-"));
    const summary = path.join(out, "summary.md");
    const result = await review("report-only", fakes({ review: allPass }), { GITHUB_STEP_SUMMARY: summary, GITHUB_RUN_ID: "77" }, ["--out", path.join(out, "files")]);
    expect(fs.readdirSync(path.join(out, "files")).sort()).toEqual(["result.json", "review-notes.md", "review.md", "usage.json"]);
    expect(read(path.join(out, "files/result.json"))).toMatchObject({ outcome: "not posted (report-only): approve", verdict: "approve" });
    expect(fs.readFileSync(path.join(out, "files/review-notes.md"), "utf8")).toBe("notes\n");
    expect(fs.readFileSync(path.join(out, "files/review.md"), "utf8")).toBe(`${result.body}\n`);
    expect(result.body).toContain("https://github.com/rewire-bio/rewire-benchmark-data/actions/runs/77");
    expect(fs.readFileSync(summary, "utf8")).toContain("## Reviewer, PR #296, 2026-11-19 (report-only)");
    const dry = fs.mkdtempSync(path.join(os.tmpdir(), "reviewer-out-"));
    await main(["--dry-run", "--out", dry], {}, { now, log: quiet });
    expect(fs.readdirSync(dry).sort()).toEqual(["result.json", "review.md", "usage.json"]);
  });
});

describe("the working tree", () => {
  let repo: string;
  beforeEach(() => {
    repo = fs.mkdtempSync(path.join(os.tmpdir(), "reviewer-tree-"));
  });
  const git = (...args: string[]) => execFileSync("git", args, { cwd: repo, stdio: "pipe" });

  it("is read with git, and a folder that is not a repository is refused", async () => {
    await expect(main(["--worktree", "--root", repo], env, { now, log: quiet })).rejects.toThrow(/^git diff /);
    git("init", "-q");
    git("-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-q", "--allow-empty", "-m", "start");
    const out = await main(["--worktree", "--root", repo], env, { now, log: quiet });
    expect(out.outcome).toBe("skipped: no batch.jsonl or changes.jsonl in the pull request");
  });
});

describe("node scripts/agents/reviewer.mjs", () => {
  const script = path.resolve("scripts/agents/reviewer.mjs");
  it("reviews the fixture batch on a dry run", async () => {
    const run = await runScript(script, { args: ["--dry-run"], env: { GITHUB_STEP_SUMMARY: undefined }, until: (seen) => seen.out.includes("Estimated cost of this review") });
    expect(run.error).toBeNull();
    expect(run.out).toContain("Outcome: not posted (dry-run): request changes");
  });

  it("prints the failure and exits 1", async () => {
    const run = await runScript(script, { args: ["--fast"], until: (seen) => seen.code !== null });
    expect(run.err).toContain("unknown argument --fast");
    expect(run.code).toBe(1);
  });
});
