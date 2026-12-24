import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { Usage } from "../../scripts/agents/discovery.mjs";
import { addressKey, main, parseReviewVerdict, parseRunMarker, parseUpdateMarker, retryingClient, runGroup, urlKey } from "../../scripts/agents/intake.mjs";
import { runScript } from "../helpers/run-script";

/** The intake agent on input it cannot read, with its own command runner, and started as a command. */
const made: string[] = [];
const temp = () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "intake-edges-"));
  made.push(dir);
  return dir;
};
afterEach(() => {
  for (const dir of made.splice(0)) fs.rmSync(dir, { recursive: true, force: true });
});

describe("markers and addresses that cannot be read", () => {
  it("reads no marker from JSON that does not parse", () => {
    expect(parseUpdateMarker("<!-- entity-update: {record_id: no quotes} -->")).toBeNull();
    expect(parseRunMarker("answer\n<!-- intake-run: {outcome} -->")).toBeNull();
    // A verdict marker that does not parse leaves the visible list of the review.
    const review = "**Reviewer agent verdict: changes requested**\n\n<!-- reviewer-verdict: {head_sha} -->";
    expect(parseReviewVerdict(review)?.source).not.toBe("marker");
  });

  it("keeps an address it cannot parse as written", () => {
    expect(urlKey("not an address")).toBe("not an address");
    expect(urlKey(undefined as never)).toBe("");
    expect(addressKey("https://example.org/a%E0%A4%A/b/")).toBe(addressKey("https://EXAMPLE.org/a%E0%A4%A/b"));
    expect(addressKey("https://example.org/a%E0%A4%A/b/")).toContain("%e0%a4%a");
  });
});

describe("a research call that fails before it starts", () => {
  it("adds nothing to the cost when the stream has no message to read", async () => {
    const usage = new Usage();
    const client = retryingClient({
      beta: { messages: { stream: () => ({
        get currentMessage(): never {
          throw new Error("no message was started");
        },
        finalMessage: async () => {
          throw new Error("400 invalid request");
        },
      }) } },
      messages: { create: async () => ({}) },
    }, usage);
    await expect(client.beta.messages.stream({ model: "claude-sonnet-5-5" }).finalMessage()).rejects.toThrow("400 invalid request");
    expect(usage.total()).toBe(0);
  });
});

describe("the agent's own command runner", () => {
  const env = { GITHUB_REPOSITORY: "rewire-bio/rewire-benchmark-data" };
  const github = {
    openPulls: async () => [],
    pull: async () => ({}),
    pullFiles: async () => [],
    comments: async () => [],
    compare: async () => ({}),
    addLabels: async () => {},
    comment: async () => {},
  };

  it("reads the commit of a checkout, and reports a command that fails", async () => {
    const said: string[] = [];
    const deps = { github, now: () => new Date("2026-11-21T12:00:00Z"), log: (m: string) => void said.push(m) };
    // Not a git checkout: git fails, and the refresh has no base commit to work on.
    const outside = await main(["--refresh", "--root", temp()], env, deps);
    const repo = temp();
    const git = (...args: string[]) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false", ...args], { cwd: repo, stdio: "pipe" });
    git("init", "--quiet");
    git("commit", "--quiet", "--allow-empty", "-m", "first");
    const inside = await main(["--refresh", "--root", repo], env, deps);
    expect(inside.pulls).toEqual([]);
    expect(outside.pulls).toEqual([]);
    expect(said.join("\n")).toMatch(/Intake refresh/i);
  });

  it("ends a command at its time limit, also when the whole group has already gone", async () => {
    const r = await runGroup(process.execPath, ["-e", "setTimeout(() => {}, 30000)"], { timeoutMs: 100, graceMs: 100 });
    expect(r.ok).toBe(false);
    expect(r.output).toContain("Ended at its time limit of 0 s.");
  });
});

describe("started as a command", () => {
  it("does nothing and exits 0 without an API key, and exits 1 on an argument it does not know", async () => {
    const quiet = await runScript("scripts/agents/intake.mjs", { args: ["--issue", "1"], env: { ANTHROPIC_API_KEY: undefined, GITHUB_STEP_SUMMARY: undefined }, until: (seen) => seen.out.includes("Intake skipped") });
    expect(quiet.code).toBeNull();
    expect(quiet.out).toContain("::notice::Intake skipped: ANTHROPIC_API_KEY is not set.");

    const wrong = await runScript("scripts/agents/intake.mjs", { args: ["--bogus"], until: (seen) => seen.code !== null });
    expect(wrong.code).toBe(1);
    expect(wrong.err).toContain("unknown argument --bogus");
  });
});
