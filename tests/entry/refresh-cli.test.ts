import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { folderWith, runScript } from "../helpers/run-script";

/** The receipt store is stood in, so these tests cover the command: which store call each
 * subcommand makes, with which options, what it prints, and how it checks the live site before
 * recording a publication. */
const m = vi.hoisted(() => ({
  calls: [] as unknown[][],
  status: { schedule: { next: "2027-01-01" }, alerts: [] as string[] },
  run: { status: "completed", outcome: "review_required" } as Record<string, unknown>,
  files: {} as Record<string, unknown>,
  root: "",
}));
vi.mock("../../scripts/refresh/store", async (original) => {
  const real = await original<typeof import("../../scripts/refresh/store")>();
  class RefreshStore {
    constructor(root: string) {
      m.root = root;
    }
    begin(...args: unknown[]) {
      m.calls.push(["begin", ...args]);
      return { id: "run-1" };
    }
    get(id: string) {
      m.calls.push(["get", id]);
      return m.run;
    }
    link(id: string) {
      return `https://example.org/pr/${id}`;
    }
    finish(...args: unknown[]) {
      m.calls.push(["finish", ...args]);
      return { finished: args[0] };
    }
    linkPr(...args: unknown[]) {
      m.calls.push(["linkPr", ...args]);
    }
    unlock(reason: string) {
      m.calls.push(["unlock", reason]);
    }
    status() {
      return m.status;
    }
    publicData() {
      return { runs: [{}, {}], updates: [{ receipt_url: "https://rewire-it.web.app/omics/publication-proofs/abc.json" }] };
    }
    read(name: string) {
      m.calls.push(["read", name]);
      return m.files[name];
    }
    write(...args: unknown[]) {
      m.calls.push(["write", ...args]);
    }
    file(name: string) {
      return path.join(m.root, name);
    }
    now() {
      return "2026-12-23T12:00:00.000Z";
    }
    locked<T>(work: () => T) {
      m.calls.push(["locked"]);
      return work();
    }
  }
  return { ...real, RefreshStore };
});

const sha = (text: string) => crypto.createHash("sha256").update(text).digest("hex");
const refresh = (args: string[], cwd = folderWith({})) => runScript(path.resolve("scripts/refresh/cli.ts"), { cwd, args });

beforeEach(() => {
  m.calls = [];
  m.status = { schedule: { next: "2027-01-01" }, alerts: [] };
  m.run = { status: "completed", outcome: "review_required" };
  m.files = {};
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("npm run refresh", () => {
  it("begins a cycle with its scope, baseline and retry options", async () => {
    const run = await refresh(["begin", "--cycle", "2026-12", "--scope", "dna,rna", "--baseline", "r1", "--retry-of", "run-0", "--scope-amendment", "why"]);
    expect(JSON.parse(run.out)).toEqual({ id: "run-1" });
    expect(m.calls).toEqual([["begin", "2026-12", ["dna", "rna"], "r1", "run-0", "why"]]);
  });

  it("names the option a subcommand is missing", async () => {
    const run = await refresh(["begin", "--cycle", "2026-12"]);
    expect(run.err).toBe("Missing --scope");
    expect(run.code).toBe(1);
  });

  it("resumes, finishes, links and unlocks through the store", async () => {
    const resumed = JSON.parse((await refresh(["resume", "--id", "run-1"])).out);
    expect(resumed).toMatchObject({ run: m.run, pr_url: "https://example.org/pr/run-1" });
    expect(resumed.instruction).toContain("Continue existing running attempt");

    expect(JSON.parse((await refresh(["finish", "--id", "run-1", "--report", "r.md", "--status", "completed", "--outcome", "no_change"])).out)).toEqual({ finished: "run-1" });
    expect(m.calls.at(-1)).toEqual(["finish", "run-1", "r.md", "completed", "no_change"]);
    await refresh(["finish", "--id", "run-1", "--report", "r.md", "--status", "blocked"]);
    expect(m.calls.at(-1)).toEqual(["finish", "run-1", "r.md", "blocked", undefined]);
    expect((await refresh(["finish", "--id", "run-1", "--report", "r.md", "--status", "done"])).code).toBe(1);

    expect(JSON.parse((await refresh(["link-pr", "--id", "run-1", "--url", "https://example.org/pr/9"])).out)).toEqual({ linked: "https://example.org/pr/9" });
    expect(m.calls.at(-1)).toEqual(["linkPr", "run-1", "https://example.org/pr/9"]);
    expect(JSON.parse((await refresh(["unlock", "--reason", "stale lock"])).out)).toEqual({ recovered: true });
    expect(m.calls.at(-1)).toEqual(["unlock", "stale lock"]);
  });

  it("reports the schedule, and exits 2 when a sweep is due", async () => {
    expect(JSON.parse((await refresh(["status"])).out)).toEqual(m.status);
    const quiet = await refresh(["check-due"]);
    expect(quiet.code).toBeNull();
    expect(JSON.parse(quiet.out)).toEqual({ schedule: { next: "2027-01-01" }, alerts: [] });
    m.status = { schedule: { next: "2026-12-01" }, alerts: ["The monthly sweep is overdue"] };
    const due = await refresh(["check-due"]);
    expect(due.code).toBe(2);
    expect(JSON.parse(due.out).alerts).toEqual(["The monthly sweep is overdue"]);
  });

  it("exports the public record with each publication's proof", async () => {
    m.files = { "maintenance/publication-proofs/abc.json": { proof: true } };
    const run = await refresh(["export"]);
    expect(JSON.parse(run.out)).toEqual({ exported: "public/omics/refresh.json", runs: 2, updates: 1 });
    expect(m.calls).toContainEqual(["write", "public/omics/publication-proofs/abc.json", { proof: true }]);
    expect(m.calls.at(-1)?.slice(0, 2)).toEqual(["write", "public/omics/refresh.json"]);
  });

  it("prints its usage for anything else", async () => {
    const run = await refresh(["nonsense"]);
    expect(run.err).toContain("Usage: npm run refresh -- status|check-due|begin|resume|finish|link-pr|export|record-publication|unlock");
    expect(run.code).toBe(1);
  });
});

describe("npm run refresh -- record-publication", () => {
  const manifest = JSON.stringify({ release_id: "2026-12-23-aaaaaaaaaaaa" });
  const deployment = (over: Record<string, unknown> = {}) =>
    JSON.stringify({ schema: 1, release_id: "2026-12-23-aaaaaaaaaaaa", manifest_sha256: sha(manifest), commit: "c".repeat(40), ...over });
  const notes = { summary: ["Added two papers"], links: [{ label: "PR", url: "https://example.org/pr/9" }], maintenance_run_id: "run-1" };

  /** The live site: each entry answers one request, in order. */
  function live(...bodies: (string | Response)[]): string[] {
    const asked: string[] = [];
    vi.stubGlobal("fetch", async (url: string, options: any) => {
      asked.push(`${url.replace(/\?verify=\d+$/, "")} ${options.redirect} ${options.headers["Cache-Control"]}`);
      const body = bodies.shift()!;
      return typeof body === "string" ? new Response(body) : body;
    });
    return asked;
  }
  const tree = (archived = manifest) => folderWith({ "data/omics/releases/2026-12-23-aaaaaaaaaaaa.json": archived });
  const record = (cwd = tree()) => refresh(["record-publication", "--notes", "notes.json"], cwd);

  beforeEach(() => {
    m.files = { "notes.json": notes };
  });

  it("records the first observation of a release that matches the local archive", async () => {
    const asked = live(deployment(), manifest, deployment());
    const run = await record();
    expect(run.err).toBe("");
    const update = JSON.parse(run.out);
    expect(update).toMatchObject({
      release_id: "2026-12-23-aaaaaaaaaaaa", manifest_sha256: sha(manifest), commit: "c".repeat(40), published_at: "2026-12-23T12:00:00.000Z",
      time_basis: "observed", receipt_url: "https://rewire-it.web.app/deployment.json", maintenance_run_id: "run-1", summary: ["Added two papers"],
    });
    expect(asked).toEqual([
      "https://rewire-it.web.app/deployment.json error no-cache",
      "https://rewire-it.web.app/omics/manifest.json error no-cache",
      "https://rewire-it.web.app/deployment.json error no-cache",
    ]);
    const writes = m.calls.filter((call) => call[0] === "write");
    expect(writes[0]).toEqual(["write", `maintenance/publication-proofs/${update.proof_sha256}.json`, expect.objectContaining({ origin: "https://rewire-it.web.app", manifest_sha256: sha(manifest) }), true]);
    expect(writes[1]).toEqual(["write", "maintenance/updates/2026-12-23-aaaaaaaaaaaa.json", update, true]);
    expect(m.calls).toContainEqual(["locked"]);
  });

  it("needs no sweep where the notes name none", async () => {
    m.files = { "notes.json": { ...notes, maintenance_run_id: null } };
    live(deployment(), manifest, deployment());
    expect(JSON.parse((await record()).out).maintenance_run_id).toBeNull();
    expect(m.calls.some((call) => call[0] === "get")).toBe(false);
  });

  it("refuses a publication that is already recorded", async () => {
    live(deployment(), manifest, deployment());
    const cwd = tree();
    fs.mkdirSync(path.join(cwd, "maintenance/updates"), { recursive: true });
    fs.writeFileSync(path.join(cwd, "maintenance/updates/2026-12-23-aaaaaaaaaaaa.json"), "{}");
    const run = await record(cwd);
    expect(run.err).toBe("Publication already recorded; immutable first observation");
    expect(m.calls.some((call) => call[0] === "write")).toBe(false);
  });

  it("refuses a sweep that did not end in a candidate change", async () => {
    m.run = { status: "completed", outcome: "no_change" };
    expect((await record()).err).toBe("Publication attribution requires a completed candidate-change sweep");
    m.run = { status: "failed", outcome: "review_required" };
    expect((await record()).err).toBe("Publication attribution requires a completed candidate-change sweep");
  });

  it("refuses what the live site does not confirm", async () => {
    live(deployment(), manifest, deployment({ commit: "d".repeat(40) }));
    expect((await record()).err).toBe("Live deployment changed while recording; retry");

    for (const over of [{ schema: 2 }, { release_id: "2026-12-22-bbbbbbbbbbbb" }, { manifest_sha256: "0".repeat(64) }]) {
      live(deployment(over), manifest, deployment(over));
      expect((await record()).err).toBe("Live deployment/manifest mismatch");
    }

    live(deployment(), manifest, deployment());
    expect((await record(tree(`${manifest}\n`))).err).toBe("Live release differs from immutable local archive");

    live(new Response("gone", { status: 404 }));
    expect((await record()).err).toBe("Live publication metadata unavailable: HTTP 404");
    live(new Response(null, { status: 200 }));
    expect((await record()).err).toBe("Live publication metadata unavailable: HTTP 200");
    live("x".repeat(256 * 1024 + 1));
    expect((await record()).err).toBe("Publication metadata too large");
  });

  it("refuses notes that are not the reviewed shape", async () => {
    m.files = { "notes.json": { summary: [], links: [], maintenance_run_id: null } };
    const run = await record();
    expect(run.code).toBe(1);
    expect(run.err).toContain("summary");
  });
});
