import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Usage } from "../../scripts/agents/discovery.mjs";
import { main } from "../../scripts/agents/intake.mjs";

/** The intake agent's live run on the ways it stops early: GitHub, a source, a model call or a
 * command that fails. Nothing here reaches GitHub, a model or the network. */
const sdk = vi.hoisted(() => ({ made: [] as Record<string, unknown>[], replies: [] as unknown[] }));
vi.mock("@anthropic-ai/sdk", () => ({
  default: class {
    beta: unknown;
    messages: unknown;
    constructor(options: Record<string, unknown>) {
      sdk.made.push(options);
      this.beta = { messages: { stream: (req: { model: string }) => ({ finalMessage: async () => ({ model: req.model, stop_reason: "end_turn", content: [{ type: "text", text: "notes" }], usage: { input_tokens: 10, output_tokens: 10 } }) }) } };
      this.messages = { create: async () => ({ stop_reason: "end_turn", content: [{ type: "text", text: JSON.stringify(sdk.replies.shift()) }], usage: { input_tokens: 10, output_tokens: 10 } }) };
    }
  },
}));

const FIXTURES = "tests/agents-intake-fixtures";
const UPDATE = `${FIXTURES}/update`;
const fixture = (name: string) => JSON.parse(readFileSync(`${FIXTURES}/${name}`, "utf8"));
const now = () => new Date("2026-11-19T09:00:00Z");
const quiet = () => {};
const env = { ANTHROPIC_API_KEY: "test", GITHUB_REPOSITORY: "rewire-bio/rewire-benchmark-data", GITHUB_RUN_ID: "42" };
const roots: string[] = [];
const tempRoot = () => {
  const root = mkdtempSync(join(tmpdir(), "intake-live-"));
  roots.push(root);
  return root;
};
afterEach(() => {
  for (const root of roots.splice(0)) rmSync(root, { recursive: true, force: true });
  vi.restoreAllMocks();
  sdk.made.length = 0;
  sdk.replies.length = 0;
});

type Message = { model?: string; stop_reason: string; stop_details?: { category: string }; content: unknown[]; usage: { input_tokens: number; output_tokens: number } };

function fakes({ issue = fixture("issue.json") as Record<string, unknown>, structured = [fixture("proposal.json"), fixture("verification.json")] as unknown[] } = {}) {
  const comments: string[] = [];
  const created: Record<string, unknown>[] = [];
  const commands: string[] = [];
  const research: string[] = [];
  const text = (value: string, model: string): Message => ({ model, stop_reason: "end_turn", content: [{ type: "text", text: value }], usage: { input_tokens: 1000, output_tokens: 100 } });
  const anthropic = {
    beta: { messages: { stream: (req: { model: string }) => ({ finalMessage: async (): Promise<Message> => {
      research.push(req.model);
      return text("notes", req.model);
    } }) } },
    messages: { create: async (): Promise<Message> => text(JSON.stringify(structured.shift()), "claude-haiku-5-5") },
  };
  const github = {
    getIssue: async () => issue,
    pullsFor: async (): Promise<unknown[]> => [],
    createPull: async (_repo: string, pull: Record<string, unknown>) => {
      created.push(pull);
      return { html_url: "https://github.com/rewire-bio/rewire-benchmark-data/pull/1" };
    },
    comment: async (_repo: string, _n: number, body: string): Promise<void> => {
      comments.push(body);
    },
  };
  const fetches = fixture("fetches.json");
  const deps = {
    anthropic: anthropic as typeof anthropic | undefined,
    github,
    fetch: async (url: string) => (fetches[url]?.error ? new Response("no", { status: 403 }) : new Response(`bytes of ${url}`, { status: 200, headers: { "content-type": "text/html; charset=utf-8" } })),
    run: (cmd: string, args: string[]) => {
      commands.push([cmd, ...args].join(" "));
      return { ok: true, output: "ok" };
    },
    now,
    log: quiet,
    sleep: async () => {},
  };
  return { comments, created, commands, research, deps };
}

const add = (root = tempRoot()) => ["--issue", "9999", "--store-dir", `${FIXTURES}/entities`, "--root", root];

describe("a request for new records", () => {
  it("refuses a pull request and skips a closed issue without a comment", async () => {
    const pull = fakes({ issue: { ...fixture("issue.json"), pull_request: true } });
    await expect(main(add(), env, pull.deps)).rejects.toThrow("#9999 is a pull request");
    const closed = fakes({ issue: { ...fixture("issue.json"), state: "closed" } });
    expect((await main(add(), env, closed.deps)).outcome).toBe("skipped: closed");
    expect(closed.comments).toEqual([]);
    expect(closed.research).toEqual([]);
  });

  it("keeps its outcome when the comment cannot be posted", async () => {
    const f = fakes();
    f.deps.github.pullsFor = async () => [{ state: "closed", merged_at: "2026-11-01T00:00:00Z", html_url: "https://github.com/x/y/pull/7" }];
    f.deps.github.comment = async () => {
      throw new Error("POST /comments: 403 Resource not accessible");
    };
    const logged: string[] = [];
    const result = await main(add(), env, { ...f.deps, log: (m: string) => logged.push(m) });
    expect(result.outcome).toBe("skipped: existing pull request https://github.com/x/y/pull/7");
    expect(logged.join("\n")).toContain("Could not comment on the issue (POST /comments: 403 Resource not accessible).");
  });

  it("makes its own client from the key when none is given", async () => {
    const f = fakes();
    f.deps.anthropic = undefined;
    sdk.replies.push({ decision: "out_of_scope", skip_reason: "The issue asks for a leaderboard, not a record.", entities: [], sources: [] });
    const result = await main(add(), env, f.deps);
    expect(sdk.made).toEqual([{ apiKey: "test", maxRetries: 3, timeout: 600000 }]);
    expect(result.outcome).toBe("skipped: out of scope");
    expect(f.comments[0]).toContain("The issue asks for a leaderboard, not a record.");
  });

  it("says duplicate when the store holds every entity, and nothing to add when the draft names none it may add", async () => {
    const proposal = fixture("proposal.json");
    const stored = proposal.entities.find((e: { name: string }) => e.name === "ESM-2");
    const duplicate = fakes({ structured: [{ ...proposal, entities: [stored] }] });
    const first = await main(add(), env, duplicate.deps);
    expect(first.outcome).toBe("skipped: duplicate");
    expect(first.dropped.map((d: { duplicate?: string }) => Boolean(d.duplicate))).toEqual([true]);
    const none = fakes({ structured: [{ ...proposal, entities: [{ ...stored, kind: "leaderboard", name: "A leaderboard" }] }] });
    const second = await main(add(), env, none.deps);
    expect(second.outcome).toBe("skipped: nothing to add");
    expect(none.comments[0]).toContain("not a model, method, benchmark or dataset (leaderboard)");
  });

  it("reuses a source the store holds and stops when no other source opens", async () => {
    const issue = fixture("issue.json");
    const reused = fakes({ issue: { ...issue, body: `${issue.body}\n- https://example.org/already-stored` } });
    const result = await main([...add(), "--report-only"], env, reused.deps);
    expect(result.sourceNotes).toContain("https://example.org/already-stored: already in the store as `fixture-source-existing`, reused");
    expect(result.outcome).toBe("ready: pull request not opened in this mode");

    const closed = fakes();
    closed.deps.fetch = async () => new Response("no", { status: 403 });
    const none = await main(add(), env, closed.deps);
    expect(none.outcome).toBe("skipped: sources not openable");
    expect(closed.comments[0]).toContain("not opened (HTTP 403)");
    expect(closed.research).toEqual(["claude-haiku-5-5"]);
  });

  it("stops before verification at the cost cap, on a refusal and on notes it cannot structure", async () => {
    const dear = fakes();
    dear.deps.anthropic!.beta.messages.stream = (req) => ({ finalMessage: async () => ({ model: req.model, stop_reason: "end_turn", content: [{ type: "text", text: "notes" }], usage: { input_tokens: 2_000_000_000, output_tokens: 1 } }) });
    const capped = await main(add(), env, dear.deps);
    expect(capped.outcome).toBe("skipped: cost cap");
    expect(dear.comments[0]).toMatch(/Estimated \$[\d.]+ before verification; the cap is \$/);

    const refused = fakes();
    const logged: string[] = [];
    refused.deps.anthropic!.beta.messages.stream = (req) => ({ finalMessage: async () => req.model.startsWith("claude-haiku")
      ? { model: req.model, stop_reason: "end_turn", content: [{ type: "text", text: "notes" }], usage: { input_tokens: 1, output_tokens: 1 } }
      : { model: req.model, stop_reason: "refusal", stop_details: { category: "cyber" }, content: [], usage: { input_tokens: 1, output_tokens: 1 } } });
    const result = await main(add(), env, { ...refused.deps, log: (m: string) => logged.push(m) });
    expect(result.outcome).toBe("skipped: the verification call was refused or did not finish");
    expect(logged).toContain("verify refused (cyber)");

    // The structuring call answers with text that is not JSON, then is cut off: both leave no draft.
    const garbled = fakes();
    const replies: Message[] = [
      { stop_reason: "end_turn", content: [{ type: "text", text: "not json" }], usage: { input_tokens: 1, output_tokens: 1 } },
      { stop_reason: "max_tokens", content: [{ type: "text", text: "{" }], usage: { input_tokens: 1, output_tokens: 1 } },
    ];
    garbled.deps.anthropic!.messages.create = async () => replies.shift() as Message;
    const logs: string[] = [];
    const unread = await main(add(), env, { ...garbled.deps, log: (m: string) => logs.push(m) });
    expect(unread.outcome).toBe("skipped: could not structure the draft notes");
    expect(logs.join("\n")).toContain("The first draft failed (could not structure the draft notes); drafted again.");
  });

  it("gives up on a research call that keeps pausing, and logs a refusal that names no category", async () => {
    const paused = fakes();
    let turns = 0;
    paused.deps.anthropic!.beta.messages.stream = (req) => ({ finalMessage: async () => {
      turns += 1;
      return { model: undefined, stop_reason: "pause_turn", content: [{ type: "text", text: `turn ${turns}` }], usage: { input_tokens: 1, output_tokens: 1 } } as Message & { model: string };
    } });
    const logged: string[] = [];
    const result = await main(add(), env, { ...paused.deps, log: (m: string) => logged.push(m) });
    expect(result.outcome).toBe("skipped: the draft call was refused or did not finish");
    expect(logged.filter((m) => m === "draft stopped after the pause_turn cap")).toHaveLength(2);
    expect(turns % 2).toBe(0);

    const refused = fakes();
    refused.deps.anthropic!.beta.messages.stream = (req) => ({ finalMessage: async () => ({ model: req.model, stop_reason: "refusal", content: [], usage: { input_tokens: 1, output_tokens: 1 } }) });
    const logs: string[] = [];
    await main(add(), env, { ...refused.deps, log: (m: string) => logs.push(m) });
    expect(logs).toContain("draft refused (no category)");
  });

  it("says nothing verified when the verifier keeps no entity, and names the sources when none of its records has one", async () => {
    const verification = fixture("verification.json");
    const f = fakes({ structured: [fixture("proposal.json"), { ...verification, entities: verification.entities.map((e: object) => ({ ...e, keep: false, reason: "The preprint does not describe it." })) }] });
    const result = await main(add(), env, f.deps);
    expect(result.outcome).toBe("skipped: nothing verified");
    expect(result.dropped.map((d: { reason: string }) => d.reason)).toContain("verification: The preprint does not describe it.");
    expect(f.commands).toEqual([]);

    // The verifier answers for no entity at all.
    const silent = fakes({ structured: [fixture("proposal.json"), { ...verification, entities: [] }] });
    const second = await main(add(), env, silent.deps);
    expect(second.outcome).toBe("skipped: nothing verified");
    expect(second.dropped.map((d: { reason: string }) => d.reason)).toContain("the verification pass did not return this entity");
  });

  it("stops when a command that clears the store after the check fails", async () => {
    const f = fakes();
    f.deps.run = (cmd, args) => {
      f.commands.push([cmd, ...args].join(" "));
      return cmd === "git" && args[0] === "restore" ? { ok: false, output: "error: pathspec did not match" } : { ok: true, output: "ok" };
    };
    const result = await main(add(), env, f.deps);
    expect(result.outcome).toBe("failed: git restore");
    expect(f.comments[0]).toContain("error: pathspec did not match");
    expect(f.created).toEqual([]);
    expect(f.commands.at(-1)).toMatch(/^git restore /);
  });

  it("still fails when the failure itself cannot be posted", async () => {
    const f = fakes();
    f.deps.github.createPull = async () => {
      throw new Error("POST /pulls: 503 Service Unavailable");
    };
    f.deps.github.comment = async () => {
      throw new Error("POST /comments: 503");
    };
    await expect(main(add(), env, f.deps)).rejects.toThrow("POST /pulls: 503 Service Unavailable");
  });

  it("goes on by name alone when the knowledge graph server does not start", async () => {
    const f = fakes();
    const logged: string[] = [];
    const result = await main([...add(), "--report-only"], { ...env, KG_BUNDLE: join(tempRoot(), "no-bundle"), KG_MCP_COMMAND: join(tempRoot(), "no-such-command") }, { ...f.deps, log: (m: string) => logged.push(m) });
    expect(result.outcome).toBe("ready: pull request not opened in this mode");
    expect(logged.join("\n")).toContain("The knowledge graph was not available (");
    expect(result.pull.body).toContain("The knowledge graph was not available");
  });
});

describe("a request to change a record", () => {
  const issue = JSON.parse(readFileSync(`${UPDATE}/issue.json`, "utf8"));
  const verification = JSON.parse(readFileSync(`${UPDATE}/verification.json`, "utf8"));
  const marker = (change: (m: Record<string, unknown>) => Record<string, unknown>) => {
    const found = /<!-- entity-update: (\{[\s\S]*?\}) -->/.exec(issue.body) as RegExpExecArray;
    return { ...issue, body: issue.body.replace(found[1], JSON.stringify(change(JSON.parse(found[1])))) };
  };
  const update = (root = tempRoot()) => ["--issue", "9998", "--store-dir", `${UPDATE}/entities`, "--root", root];
  const page = async () => new Response("This repository was archived by the owner.", { status: 200, headers: { "content-type": "text/html" } });
  const changing = (changed = issue, structured: unknown[] = [verification]) => {
    const f = fakes({ issue: changed, structured });
    f.deps.fetch = page;
    return f;
  };

  it("skips a record the store does not hold, a kind it does not change and fields it may not change", async () => {
    const missing = changing(marker((m) => ({ ...m, record_id: "discovery-model-not-here" })));
    expect((await main(update(), env, missing.deps)).outcome).toBe("skipped: record not found");
    expect(missing.comments[0]).toContain("No model with ID discovery-model-not-here in the store.");

    const kind = changing(marker((m) => ({ ...m, kind: undefined })));
    expect((await main(update(), env, kind.deps)).outcome).toBe("skipped: record not found");
    expect(kind.comments[0]).toContain("No record with ID discovery-model-spliceai in the store.");

    const fields = changing(marker((m) => ({ ...m, fields: { name: "SpliceAI 2", access: " " } })));
    expect((await main(update(), env, fields.deps)).outcome).toBe("skipped: nothing to update");
    expect(fields.comments[0]).toContain("The issue asks for no field the intake agent may change on a model");
    expect(fields.comments[0]).toContain("`entity-update` label");
    expect(fields.research).toEqual([]);
  });

  it("reuses evidence the store holds, and stops when no evidence opens or none is named", async () => {
    const stored = JSON.parse(readFileSync(`${UPDATE}/entities/sources.jsonl`, "utf8").split("\n")[0]);
    const reused = changing(marker((m) => ({ ...m, evidence: [stored.attributes.url, "https://github.com/Illumina/SpliceAI"] })));
    const first = await main([...update(), "--report-only"], env, { ...reused.deps, kg: null });
    expect(first.sourceNotes[0]).toBe(`${stored.attributes.url}: already in the store as \`${stored.id}\`, reused`);
    expect(first.outcome).toBe("ready: pull request not opened in this mode");

    const closed = changing();
    closed.deps.fetch = async () => {
      throw Object.assign(new Error("aborted"), { name: "TimeoutError" });
    };
    expect((await main(update(), env, closed.deps)).outcome).toBe("skipped: sources not openable");
    expect(closed.comments[0]).toContain("https://github.com/Illumina/SpliceAI: not opened (timed out)");

    const none = changing(marker((m) => ({ ...m, evidence: undefined })));
    expect((await main(update(), env, none.deps)).outcome).toBe("skipped: sources not openable");
    expect(none.comments[0]).toContain("The issue names no evidence URL.");
  });

  it("stops at the cost cap, on a verification that fails and on one that confirms nothing", async () => {
    const dear = changing();
    vi.spyOn(Usage.prototype, "total").mockReturnValue(1000);
    expect((await main(update(), env, dear.deps)).outcome).toBe("skipped: cost cap");
    expect(dear.research).toEqual([]);
    vi.restoreAllMocks();

    const garbled = changing(issue, []);
    garbled.deps.anthropic!.messages.create = async () => ({ stop_reason: "end_turn", content: [{ type: "text", text: "not json" }], usage: { input_tokens: 1, output_tokens: 1 } });
    expect((await main(update(), env, garbled.deps)).outcome).toBe("skipped: could not structure the verification notes");

    const unconfirmed = changing(issue, [{ fields: [{ field: "access", verdict: "unsupported", value: "", locator: "" }], unopened: [] }]);
    const result = await main(update(), env, unconfirmed.deps);
    expect(result.outcome).toBe("skipped: nothing verified");
    expect(unconfirmed.comments[0]).toContain("the verification pass did not confirm the proposed value");
  });

  it("stops at the first store check that fails", async () => {
    const f = changing();
    f.deps.run = (cmd, args) => {
      f.commands.push([cmd, ...args].join(" "));
      return args.includes("change") ? { ok: false, output: "base_sha256 does not match provenance" } : { ok: true, output: "ok" };
    };
    const result = await main(update(), env, { ...f.deps, kg: null });
    expect(result.outcome).toBe("failed: records change");
    expect(f.comments[0]).toContain("base_sha256 does not match provenance");
    expect(f.commands.some((c) => c.startsWith("git"))).toBe(false);
    expect(f.created).toEqual([]);
  });

  it("fails on what the draft checks refuse, and writes the change itself when the graph server breaks", async () => {
    const graph = (change: () => Promise<Record<string, unknown>>) => ({
      stats: { release: "fake", statements: 5, readySeconds: 1 },
      upsert: async () => ({ problems: [] }),
      change,
      exportBatch: async () => ({ exported: true, batch: "", changes: "" }),
      close: async () => {},
    });
    const refused = changing();
    const first = await main(update(), env, { ...refused.deps, kg: graph(async () => ({ problems: ["attributes.access: longer than 2,000 characters"] })) });
    expect(first.outcome).toBe("failed: draft checks");
    expect(refused.comments[0]).toContain("attributes.access: longer than 2,000 characters");

    const broken = changing();
    const second = await main([...update(), "--report-only"], env, { ...broken.deps, kg: graph(async () => {
      throw new Error("MCP error -32001: draft_change timed out");
    }) });
    expect(second.outcome).toBe("ready: pull request not opened in this mode");
    expect(second.pull.body).toContain("The KG draft path failed (MCP error -32001: draft_change timed out), so the intake script wrote the changes file itself");
  });
});
