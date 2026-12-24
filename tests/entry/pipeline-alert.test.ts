import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ASSIGNEE, LABEL, main, readState, renderBody } from "../../scripts/ops/pipeline-alert.mjs";
import { runScript } from "../helpers/run-script";

/** GitHub and the live site are stood in by one `fetch`, so these tests cover what the alert asks
 * for and what it writes: the issue it opens, updates or closes, and the comment it leaves. */
type Sent = { method: string; path: string; body: any; auth: string | undefined };
let sent: Sent[];
let said: string[];
let routes: Record<string, (sent: Sent) => unknown>;

const BASE = "https://api.github.com/repos/rewire-bio/data";
const reply = (value: unknown, status = 200) =>
  typeof value === "string" ? new Response(value, { status }) : status === 204 ? new Response(null, { status }) : new Response(JSON.stringify(value), { status });

beforeEach(() => {
  sent = [];
  said = [];
  routes = {};
  vi.spyOn(console, "log").mockImplementation((line: string) => void said.push(line));
  vi.stubGlobal("fetch", async (url: string, options: any = {}) => {
    const entry: Sent = {
      method: options.method ?? "GET",
      path: url.replace(BASE, ""),
      body: options.body ? JSON.parse(options.body) : undefined,
      auth: options.headers?.Authorization,
    };
    sent.push(entry);
    const key = Object.keys(routes).find((route) => `${entry.method} ${entry.path}`.startsWith(route));
    if (!key) return reply({ message: "no such route" }, 500);
    const answer = routes[key](entry);
    return answer instanceof Response ? answer : reply(answer);
  });
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const env = { GITHUB_REPOSITORY: "rewire-bio/data", GH_TOKEN: "t0ken" };
const failing = (sources: Record<string, { url: string; summary: string; since: string }>) => ({ number: 7, body: renderBody({ failing: sources }) });
const writes = () => sent.filter((entry) => entry.method !== "GET");
const run = (over: Record<string, unknown> = {}) => ({
  id: 55, run_attempt: 2, path: ".github/workflows/release.yml", event: "push", head_branch: "main", conclusion: "failure",
  html_url: "https://github.com/rewire-bio/data/actions/runs/55", ...over,
});

describe("the alert for one finished run", () => {
  it("opens the issue, with the label, the assignee and the failing step's log", async () => {
    routes = {
      "GET /issues?": () => [{ number: 1, body: "not ours" }, { number: 2, pull_request: {}, body: renderBody({ failing: {} }) }],
      "GET /actions/runs/55/attempts/2/jobs": () => ({
        jobs: [
          { id: 1, name: "build", conclusion: "failure", steps: [{ name: "Checkout", conclusion: "success" }, { name: "Test", conclusion: "failure" }] },
          { id: 2, name: "deploy", conclusion: "cancelled" },
          { id: 3, name: "slow", conclusion: "cancelled", steps: [{ name: "Wait", conclusion: "cancelled" }] },
          { id: 4, name: "lost", conclusion: "cancelled" },
          { id: 5, name: "bare", conclusion: "failure" },
          { id: 6, name: "fourth", conclusion: "failure" },
        ],
      }),
      "GET /actions/runs/55": () => run(),
      "GET /check-runs/2/annotations": () => [{ message: "The operation was canceled." }],
      "GET /check-runs/3/annotations": () => [{ message: "The job has exceeded the maximum execution time of 30m" }],
      "GET /check-runs/4/annotations": () => reply("forbidden", 403),
      "GET /actions/jobs/1/logs": () => "2026-12-23T10:00:00.0Z step one\n2026-12-23T10:00:01.0Z ##[error]tests failed\nafter",
      "GET /actions/jobs/3/logs": () => reply("gone", 410),
      "GET /actions/jobs/5/logs": () => "plain",
      "POST /labels": () => reply({ message: "already exists" }, 422),
      "POST /issues/9/comments": () => ({}),
      "POST /issues": () => ({ number: 9 }),
    };
    await main(["run", "--run-id", "55"], env);

    expect(sent[0].auth).toBe("Bearer t0ken");
    const [label, issue, comment] = writes();
    expect(label).toMatchObject({ path: "/labels", body: { name: LABEL } });
    expect(issue.body).toMatchObject({ title: "Pipeline broken on main", labels: [LABEL], assignees: [ASSIGNEE] });
    expect(issue.body.body).toContain("- `release.yml`: job `build`, `slow`, `bare`, `fourth` failed or timed out ([run](https://github.com/rewire-bio/data/actions/runs/55)");
    expect(comment.path).toBe("/issues/9/comments");
    expect(comment.body.body).toContain("**release.yml** failed: job `build`, `slow`, `bare`, `fourth` failed or timed out");
    expect(comment.body.body).toContain('Job `build`, step "Test":\n```\nstep one\n##[error]tests failed\n```');
    expect(comment.body.body).toContain('Job `slow`, step "Wait":\n(log not available)');
    expect(comment.body.body).toContain("Job `bare`:\n```\nplain\n```");
    expect(comment.body.body).not.toContain("fourth`:");
    expect(said).toContain("Could not read the annotations of job 4; counting it as cancelled.");
    expect(said).toContain("release.yml run 55 on main (push): failure, so fail.");
    expect(said).toContain("Opened issue 9.");
  });

  it("adds a second failing source to the open issue", async () => {
    routes = {
      "GET /issues?": () => [failing({ "deploy.yml": { url: "u", summary: "failure", since: "2026-12-22T00:00:00.000Z" } })],
      "GET /actions/runs/55/attempts/1/jobs": () => ({ jobs: [] }),
      "GET /actions/runs/55": () => run({ run_attempt: undefined, conclusion: "startup_failure" }),
      "PATCH /issues/7": () => ({}),
      "POST /issues/7/comments": () => ({}),
    };
    await main(["run", "--run-id", "55"], env);
    const [patch, comment] = writes();
    expect(patch.body.state).toBeUndefined();
    expect(patch.body.body).toContain("- `release.yml`: startup_failure");
    expect(patch.body.body).toContain("- `deploy.yml`: failure");
    expect(comment.body.body).toBe("**release.yml** failed: startup_failure\n\nhttps://github.com/rewire-bio/data/actions/runs/55");
    expect(said).toContain("Updated issue 7.");
  });

  it("closes the issue when the last failing source passes", async () => {
    routes = {
      "GET /issues?": () => [failing({ "release.yml": { url: "u", summary: "failure", since: "s" } })],
      "GET /actions/runs/55": () => run({ conclusion: "success" }),
      "PATCH /issues/7": () => reply(null, 204),
      "POST /issues/7/comments": () => ({}),
    };
    await main(["run", "--run-id", "55"], env);
    expect(writes()[0].body).toMatchObject({ state: "closed", state_reason: "completed" });
    expect(writes()[1].body.body).toContain("Nothing is failing now; closing.");
    expect(said).toContain("Closed issue 7.");
  });

  it("leaves a run cancelled by hand alone", async () => {
    routes = {
      "GET /issues?": () => [],
      "GET /actions/runs/55/attempts/2/jobs": () => ({ jobs: [{ id: 2, name: "deploy", conclusion: "cancelled" }] }),
      "GET /actions/runs/55": () => run({ conclusion: "timed_out" }),
      "GET /check-runs/2/annotations": () => [],
    };
    await main(["run", "--run-id", "55"], env);
    expect(writes()).toEqual([]);
    expect(said).toContain("release.yml run 55 on main (push): timed_out, so ignore.");
    expect(said).toContain("Nothing to change.");
  });

  it("counts an agent's pull request run only for the workflows and branches it was given", async () => {
    const prRun = run({ event: "pull_request", head_branch: "intake/42", path: ".github/workflows/reviewer.yml", head_repository: { full_name: "rewire-bio/data" }, repository: { full_name: "rewire-bio/data" } });
    routes = {
      "GET /issues?": () => [],
      "GET /actions/runs/55/attempts/2/jobs": () => ({ jobs: [] }),
      "GET /actions/runs/55": () => prRun,
    };
    await main(["run", "--run-id", "55", "--dry-run"], env);
    expect(said).toContain("reviewer.yml run 55 on intake/42 (pull_request): failure, so ignore.");

    said.length = 0;
    await main(["run", "--run-id", "55", "--pr-workflows", "reviewer.yml, intake.yml", "--pr-branch-prefix", "intake/", "--dry-run"], env);
    expect(said).toContain("reviewer.yml run 55 on intake/42 (pull_request): failure, so fail.");
    // A dry run reads and prints what it would write.
    expect(writes()).toEqual([]);
    expect(said.filter((line) => line.startsWith("[dry run] POST /issues")).length).toBe(2);
    expect(said.some((line) => line.startsWith("[dry run] POST /labels"))).toBe(true);
    expect(said).toContain("Opened issue <new>.");
  });

  it("fails on an answer GitHub does not allow", async () => {
    routes = { "GET /issues?": () => reply("rate limited", 429) };
    await expect(main(["run", "--run-id", "55"], { GITHUB_REPOSITORY: "rewire-bio/data" })).rejects.toThrow(/GET \/issues\?.*: 429 rate limited/);
    expect(sent[0].auth).toBeUndefined();
  });
});

describe("the alert for a site behind the newest release", () => {
  const releases = (hoursAgo: number) => [
    { tag_name: "serving/2026-12-22-new", published_at: new Date(Date.now() - hoursAgo * 3_600_000).toISOString() },
    { tag_name: "v1", published_at: "2026-01-01T00:00:00Z" },
  ];
  // The release times are set before the command reads its clock: set when GitHub is asked, a
  // release "30 hours ago" is a few milliseconds short of 30 hours by the command's clock.
  const listed = (found: ReturnType<typeof releases>) => () => found;
  const site = (id: unknown, status = 200) => ({ "GET https://site.example/deployment.json": () => reply({ release_id: id }, status) });

  it("opens the issue when the site lags by more than the limit", async () => {
    routes = { ...site("2026-12-20-old"), "GET /issues?": () => [], "GET /releases": listed(releases(30)), "POST /labels": () => ({}), "POST /issues": () => ({ number: 3 }) };
    await main(["stale", "--site", "https://site.example/", "--repo", "rewire-bio/data"], {});
    expect(writes()[1].body.body).toMatch(/- `live-release`: the site serves 2026-12-20-old, but serving\/2026-12-22-new was published 30 hours ago \(\[run\]\(https:\/\/site\.example\/deployment\.json\)/);
    expect(said[0]).toMatch(/^Live 2026-12-20-old; newest serving 2026-12-22-new, published 30\.0 h ago\.$/);
  });

  it("waits while the lag is inside the limit, and clears the alert once the site catches up", async () => {
    const open = failing({ "live-release": { url: "u", summary: "s", since: "s" }, "release.yml": { url: "u", summary: "s", since: "s" } });
    routes = { ...site("2026-12-20-old"), "GET /issues?": () => [open], "GET /releases": listed(releases(30)) };
    await main(["stale", "--site", "https://site.example", "--max-age-hours", "48"], env);
    expect(writes()).toEqual([]);

    routes = { ...site("2026-12-22-new"), "GET /issues?": () => [open], "GET /releases": listed(releases(30)), "PATCH /issues/7": () => ({}), "POST /issues/7/comments": () => ({}) };
    await main(["stale", "--site", "https://site.example"], env);
    expect(writes()[0].body.state).toBeUndefined();
    expect(writes()[1].body.body).toBe("**live-release** succeeded: https://site.example/deployment.json\n\nStill failing: `release.yml`.");
  });

  it("reads the public site where none is named, and fails on a site it cannot read", async () => {
    routes = { "GET /issues?": () => [], "GET https://benchmarks.rewirebio.io/deployment.json": () => reply("down", 503) };
    await expect(main(["stale"], env)).rejects.toThrow("https://benchmarks.rewirebio.io/deployment.json: 503");
    routes = { ...site(undefined), "GET /issues?": () => [] };
    await expect(main(["stale", "--site", "https://site.example"], env)).rejects.toThrow("https://site.example/deployment.json has no release_id.");
  });
});

describe("the alert command", () => {
  it("reads an issue whose recorded state will not parse as having nothing failing", () => {
    expect(readState("<!-- pipeline-alert-state: {not json} -->")).toEqual({ failing: {} });
  });

  it("needs a repository and a subcommand", async () => {
    await expect(main(["run"], {})).rejects.toThrow("Set GITHUB_REPOSITORY or pass --repo owner/name.");
    routes = { "GET /issues?": () => [] };
    await expect(main([], { GITHUB_REPOSITORY: "rewire-bio/data", GITHUB_TOKEN: "other" })).rejects.toThrow(/^Usage: pipeline-alert\.mjs run --run-id/);
    expect(sent[0].auth).toBe("Bearer other");
  });

  it("prints the error as a workflow annotation and exits 1 when run as a script", async () => {
    vi.restoreAllMocks();
    const result = await runScript(path.resolve("scripts/ops/pipeline-alert.mjs"), { args: ["run"], env: { GITHUB_REPOSITORY: undefined } });
    expect(result.err).toBe("::error::Set GITHUB_REPOSITORY or pass --repo owner/name.");
    expect(result.code).toBe(1);
  });
});
