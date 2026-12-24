import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { changelogSince, head, previousSource } from "../../scripts/release/changelog.mjs";
import { runScript } from "../helpers/run-script";

/** `commit.mjs commit` and `verify` as the release workflow runs them, and the changelog's reads
 * of git history, in a repository made here with a bare origin beside it. */
const RELEASE = "2026-11-17-28b826b7be87";
const CONFIG = "data/omics/release-config.json";
const script = path.resolve("scripts/release/commit.mjs");
const gitEnv = { GIT_AUTHOR_NAME: "t", GIT_AUTHOR_EMAIL: "t@example.org", GIT_COMMITTER_NAME: "t", GIT_COMMITTER_EMAIL: "t@example.org", GIT_CONFIG_GLOBAL: "/dev/null", GIT_CONFIG_SYSTEM: "/dev/null" };
const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, env: { ...process.env, ...gitEnv }, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();
const write = (cwd: string, file: string, text: string) => {
  fs.mkdirSync(path.dirname(path.join(cwd, file)), { recursive: true });
  fs.writeFileSync(path.join(cwd, file), text);
};
const roots: string[] = [];
const here = process.cwd();
afterEach(() => {
  process.chdir(here);
  for (const root of roots.splice(0)) fs.rmSync(root, { recursive: true, force: true });
});

/** The release runner's clone of a bare origin that holds one commit on main. */
function runnerClone(): string {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "release-cli-"));
  roots.push(root);
  const origin = path.join(root, "origin.git");
  git(root, "init", "--quiet", "--bare", "--initial-branch=main", origin);
  const runner = path.join(root, "runner");
  git(root, "clone", "--quiet", origin, runner);
  for (const [key, value] of [["user.name", "t"], ["user.email", "t@example.org"], ["commit.gpgsign", "false"]]) git(runner, "config", key, value);
  write(runner, "shared/omics/locator.ts", "export const built = true;\n");
  write(runner, CONFIG, "{}\n");
  write(runner, "website/manifest.json", '{"release_id":"previous"}\n');
  git(runner, "checkout", "--quiet", "-B", "main");
  git(runner, "add", "-A");
  git(runner, "commit", "--quiet", "-m", "Start");
  git(runner, "push", "--quiet", "origin", "main");
  return runner;
}

describe("the release commit command", () => {
  it("commits the release, then confirms the commit and the tags that name it", async () => {
    const runner = runnerClone();
    const built = git(runner, "rev-parse", "HEAD");
    write(runner, CONFIG, `${JSON.stringify({ source_revision: built })}\n`);
    write(runner, "website/manifest.json", `{"release_id":"${RELEASE}"}\n`);
    write(runner, `data/omics/releases/${RELEASE}.json`, "{}\n");

    const committed = await runScript(script, { cwd: runner, args: ["commit", RELEASE], env: gitEnv, until: (seen) => /^[a-f0-9]{40}$/m.test(seen.out) || seen.code !== null });
    expect(committed.code).toBeNull();
    const release = committed.out.trim().split("\n").pop()!;
    expect(release).toBe(git(runner, "rev-parse", "origin/main"));

    git(runner, "tag", "v1", release);
    git(runner, "push", "--quiet", "origin", "v1");
    const verified = await runScript(script, { cwd: runner, args: ["verify", release, "v1"], env: gitEnv });
    expect(verified.code).toBeNull();
    expect(verified.out).toBe(`Release commit ${release} sits on ${built}, the commit the release was built from; v1 name it.`);
    const bare = await runScript(script, { cwd: runner, args: ["verify", release], env: gitEnv });
    expect(bare.out).toBe(`Release commit ${release} sits on ${built}, the commit the release was built from.`);

    const wrongTag = await runScript(script, { cwd: runner, args: ["verify", release, "v2"], env: gitEnv });
    expect(wrongTag.code).toBe(1);
    expect(wrongTag.err).toBe(`::error::Tag v2 names nothing, not release commit ${release}`);
  });

  it("prints how it is called when the arguments name no command", async () => {
    for (const args of [[], ["commit"], ["verify"], ["publish", "x"]]) {
      const run = await runScript(script, { args });
      expect(run.code).toBe(1);
      expect(run.err).toBe("::error::Usage: commit.mjs commit <release-id> | verify <release-commit> [tag ...]");
    }
  });
});

describe("the changelog's reads of history", () => {
  it("lists the pull requests merged since a commit, and nothing for a commit this clone lacks", () => {
    const runner = runnerClone();
    const start = git(runner, "rev-parse", "HEAD");
    write(runner, "shared/omics/locator.ts", "export const built = false;\n");
    git(runner, "commit", "--quiet", "-am", "Fix a locator (#144)");
    process.chdir(runner);
    expect(changelogSince(start)).toEqual(["Fix a locator (#144)"]);
    expect(changelogSince("0".repeat(40))).toBeNull();
    expect(head()).toBe(git(runner, "rev-parse", "HEAD"));
    // The recorded source wins; without one, the last commit that changed the config.
    expect(previousSource({ source_revision: "abc" }, CONFIG)).toBe("abc");
    expect(previousSource({}, CONFIG)).toBe(start);
    expect(previousSource({}, "no/such/file.json")).toBeNull();
  });
});
