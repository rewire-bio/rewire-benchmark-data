/** The parts of the fetcher the store-wide run does not reach: one URL fetched and checked
 * without writing to the store, a file on disk adopted into it, and the answers a server gives
 * when it is not well. Everything is served by a local server; no test here reaches the network. */
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { createHash } from "node:crypto";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Fetcher, adoptFileRecord, fetchUrlOnce, runFetch } from "../../scripts/archive/fetch";
import { readManifest } from "../../scripts/archive/manifest";
import { hasObject } from "../../scripts/archive/objects";
import { readReceipts } from "../../scripts/archive/receipts";

const m = vi.hoisted(() => ({ gh: "" as string | Error, asked: 0 }));
vi.mock("node:child_process", async (original) => ({
  ...(await original<typeof import("node:child_process")>()),
  execFileSync: (command: string, args: string[], ...rest: unknown[]) => {
    if (command !== "gh") throw new Error(`not stood in: ${command} ${args.join(" ")} ${rest.length}`);
    m.asked += 1;
    if (m.gh instanceof Error) throw m.gh;
    return m.gh;
  },
}));

const roots: string[] = [];
const servers: http.Server[] = [];
afterEach(async () => {
  roots.splice(0).forEach((root) => fs.rmSync(root, { recursive: true, force: true }));
  await Promise.all(servers.splice(0).map((server) => new Promise((resolve) => server.close(resolve))));
});
const digest = (bytes: Buffer | string) => createHash("sha256").update(bytes).digest("hex");
const folder = (): string => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "archive-once-"));
  roots.push(root);
  return root;
};
async function serve(handler: http.RequestListener): Promise<string> {
  const server = http.createServer(handler);
  servers.push(server);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const address = server.address() as { port: number };
  return `http://127.0.0.1:${address.port}`;
}
const fetcher = (root: string, over: Record<string, number> = {}) =>
  new Fetcher({ root, delayMs: 0, maxBytes: 1024, requestTimeoutMs: 2000, hostBackoffLimit: 3, ...over });

describe("fetching one URL without writing to the store", () => {
  it("downloads it, checks it and says where the bytes are", async () => {
    const body = "Plain text of a primary source.\n".repeat(20);
    const base = await serve((_request, response) => {
      response.writeHead(200, { "Content-Type": "text/plain; charset=utf-8" });
      response.end(body);
    });
    const root = folder();
    const result = await fetchUrlOnce({ root, url: `${base}/paper.txt`, delayMs: 0, pdftotext: false });
    expect(result).toMatchObject({
      route: "direct", requested_url: `${base}/paper.txt`, final_url: `${base}/paper.txt`, http_status: 200,
      content_type: "text/plain; charset=utf-8", bytes: Buffer.byteLength(body), sha256: digest(body), media_type: "text/plain",
    });
    expect(["stored", "not_artifact"]).toContain(result.outcome);
    expect(fs.readFileSync(result.temp_file!, "utf8")).toBe(body);
    expect(readManifest(root).size).toBe(0);
    expect(readReceipts(root)).toEqual([]);
  });

  it("reports a download that failed, with its status", async () => {
    const base = await serve((_request, response) => {
      response.writeHead(404);
      response.end("no");
    });
    const result = await fetchUrlOnce({ root: folder(), url: `${base}/gone.pdf`, delayMs: 0, maxBytes: 10, requestTimeoutMs: 2000, hasDoi: true });
    expect(result).toMatchObject({ outcome: "failed", reason: "not_found", http_status: 404, requested_url: `${base}/gone.pdf`, final_url: null, temp_file: null });
  });

  it("reports a route that has nothing to resolve, and refuses a route it does not have", async () => {
    const root = folder();
    expect(await fetchUrlOnce({ root, doi: "10.1/x", route: "unpaywall" })).toMatchObject({
      outcome: "failed", route: "unpaywall", requested_url: "https://doi.org/10.1/x", http_status: null, signals: [],
    });
    expect((await fetchUrlOnce({ root, route: "europepmc" })).requested_url).toBe("");
    expect((await fetchUrlOnce({ root, url: "https://example.org/x", route: "preprint" })).requested_url).toBe("https://example.org/x");
    await expect(fetchUrlOnce({ root, url: "https://example.org", route: "carrier-pigeon" as never })).rejects.toThrow("Unknown archive route: carrier-pigeon");
  });
});

describe("adopting a file already on disk", () => {
  const file = (root: string, text: string): string => {
    const at = path.join(root, "incoming.pdf");
    fs.writeFileSync(at, text);
    return at;
  };

  it("stores the bytes, writes the manifest row and appends the receipt it was given", async () => {
    const root = folder();
    const at = file(root, "the bytes");
    const adopted = await adoptFileRecord({
      root, file: at, sourceId: "source-one", origin: "https://example.org/final.pdf", requestedUrl: "https://example.org/asked.pdf",
      receipt: { httpStatus: 200, contentType: "application/pdf", route: "direct", outcome: "stored", reason: null },
    });
    expect(adopted).toEqual({
      sha256: digest("the bytes"), bytes: 9, media_type: "application/pdf", written: true, manifest_added: true, manifest_changed: true,
      archive_tier: "t4-private", visibility: "restricted",
    });
    expect(fs.existsSync(at)).toBe(true);
    expect(hasObject(adopted.sha256, root)).toBe(true);
    expect(readManifest(root).get(adopted.sha256)).toMatchObject({ origin: "https://example.org/final.pdf", requested_url: "https://example.org/asked.pdf", source_ids: ["source-one"], exposure: "policy" });
    expect(readReceipts(root)).toEqual([
      expect.objectContaining({ source_id: "source-one", requested_url: "https://example.org/asked.pdf", final_url: "https://example.org/final.pdf", http_status: 200, route: "direct", outcome: "stored", bytes: 9 }),
    ]);

    // The same file again changes nothing, so no second receipt is written.
    const again = await adoptFileRecord({
      root, file: at, sourceId: "source-one", origin: "https://example.org/final.pdf", requestedUrl: "https://example.org/asked.pdf",
      receipt: { httpStatus: 200, contentType: "application/pdf", route: "direct", outcome: "stored", reason: null },
    });
    expect(again).toMatchObject({ written: false, manifest_added: false, manifest_changed: false });
    expect(readReceipts(root)).toHaveLength(1);
  });

  it("takes the tier from the licence classifier, moves the file when told to, and needs no receipt", async () => {
    const root = folder();
    const at = file(root, "open bytes");
    const asked: unknown[] = [];
    const adopted = await adoptFileRecord({
      root, file: at, sourceId: "source-two", origin: "not a url", requestedUrl: "not a url", mediaType: "text/plain; charset=utf-8", removeSource: true,
      classify: (input) => {
        asked.push(input);
        return { archive_tier: "t0-public", observed_licence: "CC-BY-4.0", exposure: "pre-policy" };
      },
    });
    expect(asked).toEqual([{ sourceIds: ["source-two"], url: "not a url", mediaType: "text/plain" }]);
    expect(adopted).toMatchObject({ archive_tier: "t0-public", visibility: "public", media_type: "text/plain", written: true });
    expect(fs.existsSync(at)).toBe(false);
    expect(readManifest(root).get(adopted.sha256)).toMatchObject({ observed_licence: "CC-BY-4.0", requested_url: null });
    expect(readReceipts(root)).toEqual([]);

    // A receipt for an origin that is not a URL is still written, with no host to class it by.
    const second = file(root, "other bytes");
    await adoptFileRecord({ root, file: second, sourceId: "source-three", origin: "not a url", receipt: { httpStatus: null, contentType: null, route: "direct", outcome: "not_artifact", reason: "interstitial_body" } });
    expect(readReceipts(root)).toEqual([expect.objectContaining({ source_id: "source-three", requested_url: "not a url", outcome: "not_artifact" })]);
  });
});

describe("a store-wide run with a licence classifier", () => {
  it("asks the classifier about each object with the sources that share it", async () => {
    const base = await serve((_request, response) => {
      response.writeHead(200, { "Content-Type": "text/plain" });
      response.end("shared bytes");
    });
    const root = folder();
    fs.mkdirSync(path.join(root, "data/entities"), { recursive: true });
    fs.writeFileSync(
      path.join(root, "data/entities/sources.jsonl"),
      ["a", "b"].map((id) => JSON.stringify({ id, kind: "source", attributes: { artifact_url: `${base}/one.txt` } })).join("\n") + "\n",
    );
    const asked: unknown[] = [];
    await runFetch({
      root, concurrency: 1, delayMs: 0, requestTimeoutMs: 2000,
      classify: (input) => {
        asked.push(input);
        return { archive_tier: "t0-public", observed_licence: "CC0-1.0" };
      },
    });
    expect(asked).toEqual([{ sourceIds: ["a", "b"], url: `${base}/one.txt`, mediaType: "text/plain" }]);
    expect(readManifest(root).get(digest("shared bytes"))).toMatchObject({ archive_tier: "t0-public", visibility: "public", observed_licence: "CC0-1.0" });
  });
});

describe("the fetcher when a server is not well", () => {
  it("refuses an address that is not a URL, and reports a connection that failed or timed out", async () => {
    const root = folder();
    expect(await fetcher(root).download("not a url")).toEqual({ error: "unsupported_url", status: null });
    expect(await fetcher(root).getJson("not a url")).toEqual({ status: 0, body: null, transport: "unsupported_url" });
    const closed = await serve(() => {});
    await Promise.all(servers.splice(0).map((server) => new Promise((resolve) => server.close(resolve))));
    expect(await fetcher(root).download(`${closed}/x`)).toEqual({ error: "network_error", status: null });
    const silent = await serve(() => {});
    expect(await fetcher(root, { requestTimeoutMs: 50 }).download(`${silent}/x`)).toEqual({ error: "timeout", status: null });
  });

  it("reads JSON for the route resolvers, and gives no body for an error or for text that is not JSON", async () => {
    const base = await serve((request, response) => {
      if (request.url === "/ok") return void response.end('{"a":1}');
      if (request.url === "/text") return void response.end("<html>");
      response.writeHead(500);
      response.end("broken");
    });
    const get = fetcher(folder()).getJson;
    expect(await get(`${base}/ok`)).toEqual({ status: 200, body: { a: 1 } });
    expect(await get(`${base}/text`)).toEqual({ status: 200, body: null });
    expect(await get(`${base}/broken`)).toEqual({ status: 500, body: null });
  });

  it("holds nothing for an empty body, an error or a transfer cut short", async () => {
    const base = await serve((request, response) => {
      if (request.url === "/empty") return void response.end();
      if (request.url === "/error") {
        response.writeHead(500);
        return void response.end("broken");
      }
      response.writeHead(200, { "Content-Length": "100" });
      response.write("part");
      setTimeout(() => response.destroy(), 20);
    });
    const root = folder();
    expect(await fetcher(root).download(`${base}/empty`)).toEqual({ error: "empty_body", status: 200 });
    expect(await fetcher(root).download(`${base}/error`)).toEqual({ error: "http_error", status: 500 });
    expect(await fetcher(root).download(`${base}/cut`)).toEqual({ error: "network_error", status: 200 });
    const incoming = path.join(root, "data/archive/cache/incoming");
    expect(fs.existsSync(incoming) ? fs.readdirSync(incoming) : []).toEqual([]);
  });

  it("waits out a Retry-After given as a date, once, and then reports the rate limit", async () => {
    let requests = 0;
    const base = await serve((_request, response) => {
      requests += 1;
      response.writeHead(429, { "Retry-After": requests === 1 ? new Date(Date.now() + 10).toUTCString() : "soon" });
      response.end();
    });
    expect(await fetcher(folder()).download(`${base}/x`)).toEqual({ error: "rate_limited", status: null });
    expect(requests).toBe(2);
  });
});

describe("the token sent to GitHub", () => {
  const fresh = async () => {
    vi.resetModules();
    return (await import("../../scripts/archive/fetch")).requestHeaders;
  };
  beforeEach(() => {
    m.gh = "";
    m.asked = 0;
    vi.stubEnv("GITHUB_TOKEN", "");
    vi.stubEnv("GH_TOKEN", "");
  });
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("comes from the environment where it is set, and goes to GitHub hosts only", async () => {
    vi.stubEnv("GH_TOKEN", "from-env");
    const headers = await fresh();
    expect(headers("https://raw.githubusercontent.com/a/b/main/x.csv", "*/*").Authorization).toBe("Bearer from-env");
    expect(headers("https://example.org/x.csv", "*/*").Authorization).toBeUndefined();
    expect(headers("not a url", "text/plain")).toEqual({ "User-Agent": expect.any(String), Accept: "text/plain" });
    expect(m.asked).toBe(0);
  });

  it("is asked of the gh command once where the environment has none", async () => {
    m.gh = "from-gh\n";
    const headers = await fresh();
    expect(headers("https://api.github.com/repos/a/b", "*/*").Authorization).toBe("Bearer from-gh");
    expect(headers("https://github.com/a/b", "*/*").Authorization).toBe("Bearer from-gh");
    expect(m.asked).toBe(1);
  });

  it("is left out where gh has none or is not installed", async () => {
    let headers = await fresh();
    expect(headers("https://github.com/a/b", "*/*").Authorization).toBeUndefined();
    m.gh = new Error("gh: command not found");
    headers = await fresh();
    expect(headers("https://github.com/a/b", "*/*").Authorization).toBeUndefined();
    expect(headers("https://github.com/a/b", "*/*").Authorization).toBeUndefined();
    expect(m.asked).toBe(2);
  });
});
