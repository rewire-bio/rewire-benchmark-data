import { describe, expect, it } from "vitest";
import { githubClient } from "../../scripts/agents/intake.mjs";

/** The intake agent's GitHub calls against a stand-in: the address each one asks for, what it
 * sends, and what it keeps of the answer. */
type Reply = { status?: number; json?: unknown; text?: string };
function client(answer: (url: string, method: string) => Reply) {
  const requests: { path: string; method: string; body?: string; headers: Record<string, string> }[] = [];
  const fetchImpl = (async (url: string, init: { method: string; body?: string; headers: Record<string, string> }) => {
    requests.push({ path: url.replace("https://api.github.com", ""), method: init.method, body: init.body, headers: init.headers });
    const reply = answer(url, init.method);
    const status = reply.status ?? 200;
    return { ok: status < 400, status, json: async () => reply.json, text: async () => reply.text ?? "" };
  }) as unknown as typeof fetch;
  return { gh: githubClient("secret", fetchImpl), requests };
}
const repo = "rewire-bio/rewire-benchmark-data";
/** Two pages: a full one, then `last`. */
const paged = (make: (n: number) => object, last: object[]) => (url: string) => ({ json: /[?&]page=1$/.test(url) ? Array.from({ length: 100 }, (_, n) => make(n)) : last });

describe("the intake agent's GitHub client", () => {
  it("reads an issue, with its labels by name and whether it is a pull request", async () => {
    const { gh, requests } = client(() => ({ json: { number: 5, title: "Add Alpha", body: null, state: "open", labels: [{ name: "entity-request" }], pull_request: {}, html_url: "https://github.com/x/5", user: { login: "someone" } } }));
    expect(await gh.getIssue(repo, 5)).toEqual({ number: 5, title: "Add Alpha", body: "", state: "open", labels: ["entity-request"], pull_request: true, html_url: "https://github.com/x/5" });
    expect(requests[0]).toMatchObject({ path: `/repos/${repo}/issues/5`, method: "GET" });
    expect(requests[0].headers).toMatchObject({ authorization: "Bearer secret", "user-agent": "rewire-intake" });
    const bare = client(() => ({ json: { number: 6, title: "Bare", state: "closed" } }));
    expect(await bare.gh.getIssue(repo, 6)).toMatchObject({ body: "", labels: [], pull_request: false });
  });

  it("finds, opens, updates and labels pull requests, and comments", async () => {
    const { gh, requests } = client((_url, method) => (method === "GET" ? { json: [{ number: 9 }] } : { status: 201, json: { number: 9 } }));
    expect(await gh.pullsFor(repo, "intake/issue-5")).toEqual([{ number: 9 }]);
    await gh.createPull(repo, { title: "Add Alpha", head: "intake/issue-5", base: "main", body: "b" });
    await gh.comment(repo, 5, "Opened #9.");
    await gh.updatePull(repo, 9, { body: "new" });
    await gh.addLabels(repo, 9, ["needs-tim"]);
    expect(requests.map((request) => [request.method, request.path, request.body])).toEqual([
      ["GET", `/repos/${repo}/pulls?state=all&head=rewire-bio%3Aintake%2Fissue-5`, undefined],
      ["POST", `/repos/${repo}/pulls`, '{"title":"Add Alpha","head":"intake/issue-5","base":"main","body":"b"}'],
      ["POST", `/repos/${repo}/issues/5/comments`, '{"body":"Opened #9."}'],
      ["PATCH", `/repos/${repo}/pulls/9`, '{"body":"new"}'],
      ["POST", `/repos/${repo}/issues/9/labels`, '{"labels":["needs-tim"]}'],
    ]);
  });

  it("reads a pull request, keeping unknown mergeability apart from a conflict", async () => {
    const full = { number: 9, title: "Add Alpha", body: "text", state: "open", user: { login: "rewire-bot[bot]" }, head: { ref: "intake/issue-5", sha: "abc", repo: { full_name: repo } }, commits: 2, labels: [{ name: "intake" }], html_url: "https://github.com/x/9", mergeable: false, base: { ref: "main" } };
    expect(await client(() => ({ json: full })).gh.pull(repo, 9)).toEqual({ number: 9, title: "Add Alpha", body: "text", state: "open", author: "rewire-bot[bot]", head_ref: "intake/issue-5", head_sha: "abc", head_repo: repo, commits: 2, labels: ["intake"], html_url: "https://github.com/x/9", mergeable: false, base_ref: "main" });
    expect(await client(() => ({ json: { number: 9, state: "open" } })).gh.pull(repo, 9)).toMatchObject({ body: "", author: undefined, head_repo: "", labels: [], mergeable: null, base_ref: "" });
  });

  it("reads every page of a pull request's files and reviews, an issue's comments and the open pull requests", async () => {
    const files = client(paged((n) => ({ filename: `f${n}`, status: "added", patch: "+x" }), [{ filename: "last", status: "modified" }]));
    expect(await files.gh.pullFiles(repo, 9)).toHaveLength(101);
    expect((await files.gh.pullFiles(repo, 9))[0]).toEqual({ filename: "f0", status: "added" });
    expect(files.requests[1].path).toBe(`/repos/${repo}/pulls/9/files?per_page=100&page=2`);

    const reviews = await client(paged((n) => ({ id: n, user: { login: "rewire-reviewer[bot]" }, state: "COMMENTED", commit_id: "abc", body: "b", html_url: "u" }), [{ id: 100 }])).gh.reviews(repo, 9);
    expect(reviews[0]).toEqual({ id: 0, user: "rewire-reviewer[bot]", state: "COMMENTED", commit_id: "abc", body: "b", html_url: "u" });
    expect(reviews[100]).toMatchObject({ id: 100, user: undefined, body: "" });

    const comments = await client(paged((n) => ({ user: { login: "timini" }, body: `c${n}`, created_at: "2026-11-19T00:00:00Z" }), [{}])).gh.comments(repo, 5);
    expect(comments[0]).toEqual({ user: "timini", body: "c0", created_at: "2026-11-19T00:00:00Z" });
    expect(comments[100]).toEqual({ user: undefined, body: "", created_at: undefined });

    const pulls = await client(paged((n) => ({ number: n, user: { login: "rewire-bot[bot]" }, head: { ref: `intake/issue-${n}`, repo: { full_name: repo } } }), [{ number: 100 }])).gh.openPulls(repo);
    expect(pulls[0]).toEqual({ number: 0, author: "rewire-bot[bot]", head_ref: "intake/issue-0", head_repo: repo });
    expect(pulls[100]).toEqual({ number: 100, author: undefined, head_ref: undefined, head_repo: "" });
  });

  it("lists the open issues with a label, without pull requests", async () => {
    const { gh, requests } = client(paged((n) => (n % 2 ? { number: n, pull_request: {} } : { number: n, title: "kept out of the answer" }), [{ number: 200 }]));
    const issues = await gh.labelledIssues(repo, "entity request");
    expect(issues).toHaveLength(51);
    expect(issues[0]).toEqual({ number: 0 });
    expect(requests[0].path).toBe(`/repos/${repo}/issues?state=open&labels=entity%20request&per_page=100&page=1`);
  });

  it("finds when an intake label was last added, and the commit two commits share", async () => {
    const label = (await import("../../scripts/agents/intake.mjs")).LABEL;
    const events = [
      { event: "labeled", label: { name: label }, created_at: "2026-11-18T00:00:00Z" },
      { event: "labeled", label: { name: label }, created_at: "2026-11-19T00:00:00Z" },
      { event: "labeled", label: { name: "bug" }, created_at: "2026-11-20T00:00:00Z" },
      { event: "unlabeled", label: { name: label }, created_at: "2026-11-21T00:00:00Z" },
      { event: "labeled", label: { name: label } },
      { event: "closed" },
    ];
    expect(await client(paged(() => ({ event: "commented" }), events)).gh.labelledAt(repo, 5)).toBe("2026-11-19T00:00:00Z");
    expect(await client(() => ({ json: [] })).gh.labelledAt(repo, 5)).toBe("");
    const compare = client(() => ({ json: { merge_base_commit: { sha: "base123" } } }));
    expect(await compare.gh.compare(repo, "main", "abc")).toEqual({ merge_base: "base123" });
    expect(compare.requests[0].path).toBe(`/repos/${repo}/compare/main...abc?per_page=1`);
    expect(await client(() => ({ json: {} })).gh.compare(repo, "main", "abc")).toEqual({ merge_base: "" });
  });

  it("puts the status on a failure and reads an empty answer as nothing", async () => {
    await expect(client(() => ({ status: 404, text: "Not Found" })).gh.getIssue(repo, 5)).rejects.toMatchObject({ status: 404, message: `GET /repos/${repo}/issues/5: 404 Not Found` });
    expect(await client(() => ({ status: 204 })).gh.addLabels(repo, 9, [])).toBeNull();
  });
});
