import { afterEach, describe, expect, it, vi } from "vitest";

/** The release client that calls the gh command, with the command replaced: what it asks gh for,
 * and how it tells a release that is not there from a call that failed. */
const gh = vi.hoisted(() => ({ calls: [] as string[][], reply: (() => "") as (args: string[]) => string }));
vi.mock("node:child_process", async (original) => ({
  ...(await original<typeof import("node:child_process")>()),
  execFileSync: (command: string, args: string[]) => {
    gh.calls.push([command, ...args]);
    return gh.reply(args);
  },
}));

import { ghClient } from "../../scripts/archive/publish";

afterEach(() => {
  gh.calls.length = 0;
  gh.reply = () => "";
  delete process.env.RELEASE_TARGET_SHA;
});

describe("the gh release client", () => {
  it("lists the asset names of a tag", () => {
    gh.reply = () => JSON.stringify({ assets: [{ name: "aa.gz" }, { name: "ab.gz" }] });
    expect(ghClient("example/store").assets("archive/objects-a")).toEqual(["aa.gz", "ab.gz"]);
    expect(gh.calls).toEqual([["gh", "release", "view", "archive/objects-a", "--repo", "example/store", "--json", "assets"]]);
  });

  it("reads a missing release as none, and any other failure as a failure", () => {
    gh.reply = () => {
      throw Object.assign(new Error("Command failed"), { stderr: "release not found\n" });
    };
    expect(ghClient().assets("archive/objects-b")).toBeNull();
    gh.reply = () => {
      throw Object.assign(new Error("Command failed"), { stderr: "HTTP 401: Bad credentials\n" });
    };
    expect(() => ghClient().assets("archive/objects-b")).toThrow("gh release view archive/objects-b failed: HTTP 401: Bad credentials\nCommand failed");
    gh.reply = () => {
      throw { code: "ENOENT" };
    };
    expect(() => ghClient().assets("archive/objects-b")).toThrow("gh release view archive/objects-b failed: ");
  });

  it("creates a tag that is never the latest release, on the commit named when one is", () => {
    const client = ghClient("example/store");
    client.create("archive/objects-c", "Archive objects c", "notes");
    process.env.RELEASE_TARGET_SHA = "0123abc";
    client.create("archive/objects-d", "Archive objects d", "notes");
    expect(gh.calls).toEqual([
      ["gh", "release", "create", "archive/objects-c", "--repo", "example/store", "--latest=false", "--title", "Archive objects c", "--notes", "notes"],
      ["gh", "release", "create", "archive/objects-d", "--repo", "example/store", "--latest=false", "--target", "0123abc", "--title", "Archive objects d", "--notes", "notes"],
    ]);
  });

  it("uploads a file without replacing an asset", () => {
    ghClient("example/store").upload("archive/objects-c", "/cache/cc.gz");
    expect(gh.calls).toEqual([["gh", "release", "upload", "archive/objects-c", "--repo", "example/store", "/cache/cc.gz"]]);
  });
});
