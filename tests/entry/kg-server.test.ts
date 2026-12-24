import { EventEmitter } from "node:events";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterAll, beforeEach, describe, expect, it, vi } from "vitest";
import { peakMemoryMb, startKg, toolResult } from "../../scripts/agents/kg.mjs";

/** Starting the knowledge graph server over stdio, with the MCP client library replaced: the
 * library is installed only where the agents run (scripts/agents/package.json). */
const mcp = vi.hoisted(() => ({
  transports: [] as { options: Record<string, any>; pid: number; stderr: { on: (event: string, listener: (chunk: string) => void) => void; emit: (event: string, chunk: string) => boolean } | undefined }[],
  connect: (async () => {}) as (transport: any) => Promise<void>,
  info: {} as unknown,
  closed: 0,
  close: (async () => {}) as () => Promise<void>,
  stderr: true,
}));
vi.mock("@modelcontextprotocol/sdk/client/index.js", () => ({
  Client: class {
    connect = (transport: unknown) => mcp.connect(transport);
    callTool = async ({ name }: { name: string }) => ({ structuredContent: name === "dataset_info" ? mcp.info : {} });
    close = async () => {
      mcp.closed += 1;
      await mcp.close();
    };
  },
}));
vi.mock("@modelcontextprotocol/sdk/client/stdio.js", async () => {
  const { EventEmitter: Emitter } = await import("node:events");
  return {
    StdioClientTransport: class {
      pid = process.pid;
      stderr: EventEmitter | undefined = mcp.stderr ? new Emitter() : undefined;
      constructor(readonly options: Record<string, any>) {
        mcp.transports.push(this as never);
      }
    },
  };
});

const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kg-server-"));
afterAll(() => fs.rmSync(dir, { recursive: true, force: true }));
const bundle = path.join(dir, "bundle.tar.gz");
const draftConfig = path.join(dir, "draft.json");
fs.writeFileSync(bundle, "");
fs.writeFileSync(draftConfig, JSON.stringify({ iri_base: "https://example.org/id/", kinds: { model: "rb:Model" } }));
beforeEach(() => {
  Object.assign(mcp, { connect: async () => {}, info: { release_id: "2026-12-23-ab1cd23b41ad", graphs: { default: { statements: 40 }, drafts: { size: 2 }, empty: null } }, closed: 0, close: async () => {}, stderr: true });
  mcp.transports.length = 0;
});

describe("starting the server", () => {
  it("starts it with the draft tools on, waits for the graph and reports its size", async () => {
    const logged: string[] = [];
    const draftDir = path.join(dir, "drafts");
    const { kg, error } = await startKg({ bundle, draftConfig, draftDir, draftRecords: ["data/entities"], command: "rdf-kg-mcp", cacheDir: path.join(dir, "cache"), log: (m: string) => void logged.push(m) });
    expect(error).toBeNull();
    const { options } = mcp.transports[0];
    expect(options.command).toBe("rdf-kg-mcp");
    expect(options.args).toEqual(["serve", bundle, "--store", "memory", "--query-timeout", "0", "--drafts", "--draft-dir", draftDir, "--draft-config", draftConfig, "--draft-records", "data/entities"]);
    expect(options.env.RDF_KG_MCP_CACHE).toBe(path.join(dir, "cache"));
    expect(fs.existsSync(draftDir)).toBe(true);
    expect(kg!.stats).toMatchObject({ release: "2026-12-23-ab1cd23b41ad", statements: 42 });
    expect(kg!.pid).toBe(process.pid);
    expect(logged[0]).toMatch(/^KG server ready in [\d.]+ s \(release 2026-12-23-ab1cd23b41ad\)$/);
    // Closing reads the peak memory of the server's process, here this one.
    await kg!.close();
    expect(mcp.closed).toBe(1);
    expect(kg!.stats.peakMemoryMb).toBeGreaterThan(0);
  });

  it("starts it read-only from a config given in the call, and closes quietly when the process has gone", async () => {
    mcp.info = { version: "v7" };
    mcp.stderr = false;
    mcp.close = async () => {
      throw new Error("write EPIPE");
    };
    const { kg } = await startKg({ bundle: "https://example.org/kg/bundle.tar.gz", config: { iri_base: "https://example.org/id/", kinds: {} } });
    expect(mcp.transports[0].options.args).toEqual(["serve", "https://example.org/kg/bundle.tar.gz", "--store", "memory", "--query-timeout", "0"]);
    expect("RDF_KG_MCP_CACHE" in mcp.transports[0].options.env).toBe(Boolean(process.env.RDF_KG_MCP_CACHE));
    expect(kg!.stats).toMatchObject({ release: "v7", statements: null });
    await expect(kg!.close()).resolves.toBeUndefined();

    mcp.info = "ready";
    const bare = await startKg({ bundle, config: { iri_base: "", kinds: {} } });
    expect(bare.kg!.stats).toMatchObject({ release: null, statements: null });
  });

  it("says what the server last wrote when it cannot be reached", async () => {
    mcp.connect = async (transport) => {
      transport.stderr.emit("data", "loading bundle\nreading graphs\nTraceback\nValueError: not a bundle\n");
      throw new Error("Connection closed");
    };
    const failed = await startKg({ bundle, draftConfig, draftDir: path.join(dir, "drafts") });
    expect(failed).toEqual({ kg: null, error: "Connection closed; server said: reading graphs | Traceback | ValueError: not a bundle" });
    mcp.connect = async () => {
      throw "spawn ENOENT";
    };
    expect((await startKg({ bundle, draftConfig, draftDir: path.join(dir, "drafts") })).error).toBe("spawn ENOENT");
  });

  it("needs a bundle that exists and a draft config", async () => {
    expect((await startKg({ bundle: path.join(dir, "missing.tar.gz"), draftConfig })).error).toBe(`KG bundle ${path.join(dir, "missing.tar.gz")} not found`);
    expect((await startKg({ bundle })).error).toBe("draft config (none) not found");
    expect((await startKg({ bundle, draftConfig: path.join(dir, "missing.json") })).error).toBe(`draft config ${path.join(dir, "missing.json")} not found`);
  });

  it("closes a server that becomes ready after the time limit", async () => {
    let ready: (value: any) => void = () => {};
    let closed = false;
    const late = await startKg({ bundle, draftConfig, draftDir: path.join(dir, "drafts"), timeoutMs: 10 }, { connect: () => new Promise((resolve) => (ready = resolve)) });
    expect(late.error).toBe("the server was not ready after 0 s");
    ready({ client: {}, close: async () => void (closed = true) });
    await new Promise((resolve) => setTimeout(resolve, 5));
    expect(closed).toBe(true);
  });
});

describe("what a tool returns", () => {
  it("is its text when the text is not JSON", () => {
    expect(toolResult("search", { content: [{ type: "text", text: "no hits" }, { type: "image" }] })).toBe("no hits");
    expect(toolResult("search", { structuredContent: { result: [1, 2] } })).toEqual([1, 2]);
    expect(() => toolResult("draft_upsert", { isError: true, content: [] })).toThrow("draft_upsert: tool error");
  });
});

describe("peak memory of a process", () => {
  it("is a number of megabytes for this process and null for one that is not there", () => {
    expect(peakMemoryMb(process.pid)).toBeGreaterThan(0);
    expect(peakMemoryMb(-1)).toBeNull();
    expect(peakMemoryMb(2)).toBeNull();
  });
});
