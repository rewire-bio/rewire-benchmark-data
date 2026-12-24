/** The licence resolver as a command, and the parts of a run the first test file leaves out:
 * sources that share a repository, a preprint or a batch, services that fail, and the files and
 * exit code of `npm run licence:resolve`. Every answer comes from a table in the test. */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  Client,
  HostStopped,
  countRun,
  crossrefLicences,
  europepmcLicences,
  githubLicence,
  githubTokenFromCli,
  httpTransport,
  huggingfaceLicence,
  preprintLicence,
  readCandidates,
  renderCandidateTable,
  renderReport,
  routeKeysFor,
  runResolve,
  type Transport,
} from "../../scripts/licence/resolve";
import { readLicenceMap } from "../../scripts/licence/map";
import { runScript } from "../helpers/run-script";

const m = vi.hoisted(() => ({ gh: "" as string | Error }));
vi.mock("node:child_process", async (original) => ({
  ...(await original<typeof import("node:child_process")>()),
  execFileSync: () => {
    if (m.gh instanceof Error) throw m.gh;
    return m.gh;
  },
}));

const roots: string[] = [];
afterEach(() => {
  roots.splice(0).forEach((root) => fs.rmSync(root, { recursive: true, force: true }));
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

const SHA = "941cf20934bef06c6fdae558c5e24765bd07ddfa";
type Source = { id: string; url: string; doi?: string; licence?: string };

function store(sources: Source[]): string {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "licence-cli-"));
  roots.push(root);
  fs.mkdirSync(path.join(root, "data/entities"), { recursive: true });
  fs.mkdirSync(path.join(root, "data/archive"), { recursive: true });
  fs.writeFileSync(
    path.join(root, "data/entities/sources.jsonl"),
    [
      ...sources.map((source) => JSON.stringify({ id: source.id, kind: "source", attributes: { url: source.url, ...(source.doi ? { doi: source.doi } : {}), ...(source.licence ? { licence: source.licence } : {}) } })),
      JSON.stringify({ id: "a-model", kind: "model" }),
      "",
    ].join("\n"),
  );
  fs.writeFileSync(
    path.join(root, "data/archive/licence-map.tsv"),
    ["licence\tfamily\ttier\tbasis\tnote", "MIT\tpermissive-code\tt0-public\tidentifier\t", "cc-by-4.0\tcc-by\tt0-public\tidentifier\t", "CC BY\tcc-by\tt0-public\tidentifier\t", "cc_by_nc\tcc-by-nc\tt1-public-nc\tidentifier\t", ""].join("\n"),
  );
  return root;
}

/** A run waits between two requests to one host, and longer after a refusal. The waits are cut
 * to nothing here; the thirty second timeout of a request is left alone. */
function skipWaits(): void {
  const real = globalThis.setTimeout;
  vi.stubGlobal("setTimeout", ((work: () => void, ms?: number) => real(work, (ms ?? 0) > 20_000 ? ms : 0)) as typeof setTimeout);
}

type Answers = Record<string, { status?: number; body: unknown } | Error>;
const transportFor = (answers: Answers, asked: string[] = []): Transport => async (url) => {
  asked.push(url);
  const key = Object.keys(answers).find((candidate) => url.startsWith(candidate));
  if (!key) return { status: 404, body: "{}" };
  const answer = answers[key];
  if (answer instanceof Error) throw answer;
  return { status: answer.status ?? 200, body: typeof answer.body === "string" ? answer.body : JSON.stringify(answer.body) };
};
const client = (answers: Answers) => new Client({ transport: transportFor(answers), delayMs: 0, backoffMs: 0, attempts: 2 });
const EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search";

describe("a run over sources that share what they ask", () => {
  const sources: Source[] = [
    { id: "hf-one", url: `https://huggingface.co/datasets/o/d/resolve/${SHA}/a.csv` },
    { id: "hf-two", url: `https://huggingface.co/datasets/o/d/resolve/${SHA}/b.csv` },
    { id: "pre-one", url: "https://www.biorxiv.org/content/10.1101/2024.01.01.000001v2.full.pdf" },
    { id: "pre-two", url: "https://www.biorxiv.org/content/10.1101/2024.01.01.000001v2" },
    { id: "pmc-one", url: "https://europepmc.org/article/PMC/PMC1000001" },
    { id: "pmc-two", url: "https://pmc.ncbi.nlm.nih.gov/articles/PMC1000001/" },
    { id: "pmc-three", url: "https://pmc.ncbi.nlm.nih.gov/articles/PMC1000002/" },
    { id: "pmc-four", url: "https://pmc.ncbi.nlm.nih.gov/articles/PMC1000003/" },
    { id: "repo-one", url: `https://github.com/o/r/blob/${SHA}/README.md` },
    { id: "repo-two", url: `https://github.com/o/r/tree/${SHA}/docs` },
    { id: "both", url: "https://github.com/o/r", doi: "10.5/both" },
  ];
  const answers: Answers = {
    [`https://huggingface.co/api/datasets/o/d/revision/${SHA}`]: { body: { cardData: { license: "cc-by-4.0" } } },
    "https://api.biorxiv.org/details/biorxiv/10.1101/2024.01.01.000001": { body: { collection: [{ version: "1", license: "cc_by_nc" }, { version: "2", license: "cc_by" }] } },
    [EPMC]: { body: { resultList: { result: [{ pmcid: "PMC1000001", license: "CC BY" }, { pmcid: "PMC1000002" }, { license: "CC BY" }] } } },
    "https://api.github.com/repos/o/r/license": { body: { name: "LICENSE", license: { spdx_id: "MIT" } } },
  };

  it("asks once for each shared key, in batches, and gives every sharing source the answer", async () => {
    const root = store(sources);
    const asked: string[] = [];
    const lines: string[] = [];
    const result = await runResolve({ root, date: "2026-12-23", transport: transportFor(answers, asked), delayMs: 0, hostDelayMs: {}, batchSize: 2, log: (line) => lines.push(line) });
    expect(asked.filter((url) => url.startsWith("https://huggingface.co"))).toHaveLength(1);
    expect(asked.filter((url) => url.startsWith("https://api.biorxiv.org"))).toHaveLength(1);
    expect(asked.filter((url) => url.startsWith(EPMC))).toHaveLength(2);
    // The pinned commit and the default branch are two questions.
    expect(asked.filter((url) => url.startsWith("https://api.github.com"))).toHaveLength(2);
    expect(result.receipts.filter((receipt) => receipt.source_id === "both").map((receipt) => receipt.route)).toEqual(["crossref", "github"]);
    expect(lines).toEqual(expect.arrayContaining(["huggingface: 1 repository pins", "preprint: 1 DOI versions", "europepmc: 3 PMCIDs in 2 requests", "europepmc: 2 of 3", "europepmc: 3 of 3"]));

    const byId = new Map(result.candidates.map((candidate) => [candidate.source_id, candidate]));
    expect(byId.get("hf-one")?.observed_licence).toBe("cc-by-4.0");
    expect(byId.get("hf-two")?.observed_licence).toBe("cc-by-4.0");
    // The pinned version answers, and it serves a string the map has no row for.
    expect(byId.get("pre-one")).toMatchObject({ status: "unmapped", unmapped_values: ["cc_by"] });
    expect(byId.get("pre-two")?.status).toBe("unmapped");
    expect(byId.get("pmc-one")?.observed_licence).toBe("CC BY");
    expect(byId.get("pmc-two")?.observed_licence).toBe("CC BY");
    expect(byId.has("pmc-three")).toBe(false);
    expect(result.receipts.find((receipt) => receipt.source_id === "pmc-three")).toMatchObject({ outcome: "no_licence", reason: "no_licence_in_metadata" });
    expect(result.receipts.find((receipt) => receipt.source_id === "pmc-four")).toMatchObject({ outcome: "no_licence", reason: "not_found" });
    // Receipts are in source order, and within a source in route order.
    expect(result.receipts.map((receipt) => receipt.source_id)).toEqual([...result.receipts.map((receipt) => receipt.source_id)].sort());

    const table = renderCandidateTable(result).split("\n");
    expect(table[3].split("\t").slice(0, 3)).toEqual(["source_id", "status", "observed_licence"]);
    expect(table.find((line) => line.startsWith("hf-one\t"))).toMatch(/^hf-one\tresolved\tcc-by-4\.0\tcc-by\tt0-public\t\tt4-private\t/);
    expect(table.find((line) => line.startsWith("pre-one\t"))).toMatch(/^pre-one\tunmapped\t\t\t\t\tt4-private\t.*\tcc_by\t/);

    const report = renderReport(result, countRun(result, readLicenceMap(root)));
    expect(report).toContain("- `europepmc`: ");
    expect(report).toContain("| `cc_by` | 2 | preprint | `pre-one` |");
    expect(report).toContain("One line per host, counting every request the run sent");
    expect(report).toContain("| api.biorxiv.org | 1 |");
    expect(report).not.toContain("## Hosts that stopped answering");
  });

  it("resolves only the sources it is given, up to the limit, and says so every fifty keys", async () => {
    const root = store(sources);
    const only = await runResolve({ root, transport: transportFor(answers), delayMs: 0, hostDelayMs: {}, only: ["hf-one", "repo-one", "nobody"] });
    expect(only.targets.map((target) => target.source_id)).toEqual(["hf-one", "repo-one"]);
    expect(only.date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect((await runResolve({ root, transport: transportFor(answers), delayMs: 0, hostDelayMs: {}, limit: 3 })).targets).toHaveLength(3);

    const many = store(Array.from({ length: 50 }, (_, at) => ({ id: `pre-${String(at).padStart(2, "0")}`, url: `https://www.medrxiv.org/content/10.1101/2024.02.02.${String(at).padStart(6, "0")}v1` })));
    const lines: string[] = [];
    await runResolve({ root: many, transport: transportFor({}), delayMs: 0, hostDelayMs: {}, routes: ["preprint"], log: (line) => lines.push(line) });
    expect(lines).toEqual(["preprint: 50 DOI versions", "preprint: 50 of 50"]);
  });

  it("names the hosts that stopped answering, and says when nothing was asked at all", async () => {
    skipWaits();
    const root = store(sources.slice(0, 2));
    const cacheDir = path.join(root, "cache");
    const refused = await runResolve({ root, date: "2026-12-23", transport: transportFor({ "https://huggingface.co": { status: 429, body: "" } }), delayMs: 0, hostDelayMs: {}, routes: ["huggingface"] });
    expect(refused.stoppedHosts).toEqual(["huggingface.co"]);
    const stopped = renderReport(refused, countRun(refused, readLicenceMap(root)));
    expect(stopped).toContain("## Hosts that stopped answering");
    expect(stopped).toContain("- huggingface.co");

    await runResolve({ root, date: "2026-12-23", transport: transportFor(answers), delayMs: 0, hostDelayMs: {}, cacheDir });
    const cached = await runResolve({ root, date: "2026-12-23", transport: transportFor({}), delayMs: 0, hostDelayMs: {}, cacheDir });
    expect(cached.requests).toEqual({});
    expect(renderReport(cached, countRun(cached, readLicenceMap(root)))).toContain("None. Every response came from the response cache of an earlier run");
  });
});

describe("a service that fails", () => {
  const down = new Error("socket hang up");

  it("is reported as a network error on every route, and as a stopped host once it has refused", async () => {
    expect(await crossrefLicences("10.1/x", client({ "https://api.crossref.org": down }), null)).toMatchObject({ reason: "network_error", http_status: null });
    expect(await githubLicence({ owner: "o", repo: "r", ref: null }, client({ "https://api.github.com": down }), null)).toMatchObject({ reason: "network_error" });
    expect(await huggingfaceLicence({ kind: "models", id: "o/m", revision: null }, client({ "https://huggingface.co": down }))).toMatchObject({ reason: "network_error" });
    expect(await preprintLicence({ server: "biorxiv", doi: "10.1101/x", version: null }, client({ "https://api.biorxiv.org": down }))).toMatchObject({ reason: "network_error" });
    const failed = await europepmcLicences(["PMC1000001", "PMC1000002"], client({ [EPMC]: down }));
    expect([...failed.values()].map((result) => result.reason)).toEqual(["network_error", "network_error"]);

    const refusing = { status: 503, body: "" };
    expect(await githubLicence({ owner: "o", repo: "r", ref: null }, client({ "https://api.github.com": refusing }), null)).toMatchObject({ reason: "host_stopped" });
    expect(await huggingfaceLicence({ kind: "models", id: "o/m", revision: null }, client({ "https://huggingface.co": refusing }))).toMatchObject({ reason: "host_stopped" });
    expect(await preprintLicence({ server: null, doi: "10.1101/x", version: null }, client({ "https://api.biorxiv.org": refusing }))).toMatchObject({ reason: "host_stopped" });
    expect([...(await europepmcLicences(["PMC1000001"], client({ [EPMC]: refusing }))).values()][0]).toMatchObject({ reason: "host_stopped", http_status: null });
  });

  it("is reported with its status when it answers with an error or with something that is not its format", async () => {
    expect(await preprintLicence({ server: "medrxiv", doi: "10.1101/x", version: null }, client({ "https://api.biorxiv.org": { status: 500, body: "" } }))).toMatchObject({ reason: "http_error", http_status: 500 });
    expect(await preprintLicence({ server: "medrxiv", doi: "10.1101/x", version: "3" }, client({ "https://api.biorxiv.org": { body: { collection: [{ version: "1", license: "cc_by" }] } } }))).toMatchObject({ reason: "not_found" });
    expect(await preprintLicence({ server: "medrxiv", doi: "10.1101/x", version: "1" }, client({ "https://api.biorxiv.org": { body: { collection: [{ version: "1" }] } } }))).toMatchObject({ reason: "no_licence_in_metadata" });
    expect(await crossrefLicences("10.1/x", client({ "https://api.crossref.org": { body: "<html>not json" } }), null)).toMatchObject({ reason: "http_error", http_status: 200 });
    const odd = await europepmcLicences(["PMC1000001"], client({ [EPMC]: { body: { hitCount: 0 } } }));
    expect(odd.get("PMC1000001")).toMatchObject({ reason: "http_error", http_status: 200 });
    expect((await europepmcLicences(["PMC1000001"], client({ [EPMC]: { status: 500, body: "{}" } }))).get("PMC1000001")).toMatchObject({ reason: "http_error", http_status: 500 });
  });

  it("stops a client that is asked again of a host it has given up on", async () => {
    const shared = client({ "https://api.github.com": { status: 429, body: "" } });
    await expect(shared.get("https://api.github.com/a")).rejects.toBeInstanceOf(HostStopped);
    await expect(shared.get("https://api.github.com/b")).rejects.toBeInstanceOf(HostStopped);
  });
});

describe("a source whose address is not a URL", () => {
  it("has no host and no keys but the DOI's", () => {
    expect(routeKeysFor({ url: "not a url", doi: null })).toEqual({});
    expect(routeKeysFor({ url: "", doi: "10.5/x" })).toEqual({ crossref: "10.5/x" });
  });
});

describe("the default transport and the token", () => {
  it("fetches once, following redirects, and stamps the answer with the time", async () => {
    const asked: unknown[] = [];
    vi.stubGlobal("fetch", async (url: string, options: any) => {
      asked.push([url, options.headers, options.redirect, options.signal instanceof AbortSignal]);
      return new Response("body", { status: 203 });
    });
    const answer = await httpTransport(1000)("https://example.org/x", { accept: "text/plain" });
    expect(answer).toMatchObject({ status: 203, body: "body" });
    expect(answer.fetched_at).toMatch(/^\d{4}-\d{2}-\d{2}T/);
    expect(asked).toEqual([["https://example.org/x", { accept: "text/plain" }, "follow", true]]);
  });

  it("reads the token from gh, or has none", () => {
    m.gh = "t0ken\n";
    expect(githubTokenFromCli()).toBe("t0ken");
    m.gh = "\n";
    expect(githubTokenFromCli()).toBeNull();
    m.gh = new Error("gh: not found");
    expect(githubTokenFromCli()).toBeNull();
  });
});

describe("npm run licence:resolve", () => {
  const sources: Source[] = [
    { id: "repo-one", url: `https://github.com/o/r/blob/${SHA}/README.md` },
    { id: "doi-one", url: "https://example.org/article", doi: "10.5/one" },
  ];
  let asked: { url: string; headers: Record<string, string> }[];
  const live = (answers: Record<string, unknown>) => {
    asked = [];
    vi.stubGlobal("fetch", async (url: string, options: any) => {
      asked.push({ url, headers: options.headers });
      const key = Object.keys(answers).find((candidate) => url.startsWith(candidate));
      return key ? new Response(JSON.stringify(answers[key])) : new Response("{}", { status: 404 });
    });
    skipWaits();
  };
  // The command ends by printing its counts, or with an error.
  const resolve = (args: string[]) =>
    runScript(path.resolve("scripts/licence/resolve.ts"), { args, until: (seen) => seen.out.includes("per route: asked, stated a licence") || seen.code !== null });
  beforeEach(() => {
    m.gh = "t0ken\n";
  });

  it("writes the candidates, the receipts, the report and the table, and prints the counts", async () => {
    const root = store(sources);
    live({ "https://api.github.com/repos/o/r/license": { name: "LICENSE", license: { spdx_id: "MIT" } } });
    vi.stubEnv("UNPAYWALL_EMAIL", "someone@example.org");
    const run = await resolve(["--root", root, "--date", "2026-12-23", "--delay-ms", "0", "--batch-size", "5", "--limit", "10", "--cache", path.join(root, "cache")]);
    expect(run.code).toBeNull();
    expect(asked.find((entry) => entry.url.includes("api.github.com"))?.headers.authorization).toBe("Bearer t0ken");
    expect(asked.find((entry) => entry.url.includes("api.crossref.org"))?.url).toContain("mailto=someone%40example.org");
    expect([...readCandidates(root).keys()]).toEqual(["repo-one"]);
    const receipts = fs.readFileSync(path.join(root, "data/omics/audits/2026-12-23-licence-resolve.receipts.jsonl"), "utf8").trim().split("\n");
    expect(receipts).toHaveLength(2);
    expect(fs.readFileSync(path.join(root, "maintenance/reports/licence-resolve-2026-12-23.md"), "utf8")).toContain("| source records read | 2 |");
    expect(fs.readFileSync(path.join(root, "maintenance/reports/licence-resolve-2026-12-23.tsv"), "utf8")).toContain("repo-one\tresolved\tMIT");
    expect(run.out).toContain(`${path.join(root, "data/archive/licence-candidates.jsonl")}: 1 candidates`);
    expect(run.out).toContain("2 attempts appended");
    expect(run.out).toMatch(/sources\s+2\n/);
    expect(run.out).toMatch(/\n {2}resolved\s+1\n/);
    expect(run.out).toMatch(/per route: asked, stated a licence\n {2}crossref\s+1\s+0\n {2}github\s+1\s+1/);
    expect(run.err).toContain("crossref: 1 DOIs for 1 sources");
  });

  it("writes nothing on a dry run, and nothing but empty files for a store nothing answers for", async () => {
    const root = store(sources);
    live({});
    const dry = await resolve(["--root", root, "--dry-run", "--quiet", "--source", "repo-one", "--route", "github"]);
    expect(dry.err).toBe("");
    expect(fs.existsSync(path.join(root, "data/archive/licence-candidates.jsonl"))).toBe(false);
    expect(asked.map((entry) => new URL(entry.url).host)).toEqual(["api.github.com"]);

    const empty = store([]);
    await resolve(["--root", empty, "--date", "2026-12-23", "--quiet"]);
    expect(fs.readFileSync(path.join(empty, "data/archive/licence-candidates.jsonl"), "utf8")).toBe("");
    expect(fs.readFileSync(path.join(empty, "data/omics/audits/2026-12-23-licence-resolve.receipts.jsonl"), "utf8")).toBe("");
  });

  it("exits 1 when a service served a string the map has no row for, and names a host that stopped", async () => {
    const root = store(sources);
    live({ "https://api.github.com/repos/o/r/license": { name: "LICENSE", license: { spdx_id: "Unheard-1.0" } } });
    const loud = await resolve(["--root", root, "--quiet", "--route", "github"]);
    expect(loud.code).toBe(1);
    expect(loud.err).toContain("1 sources served a licence string data/archive/licence-map.tsv has no row for, and 0 carry two services that disagree.");

    asked = [];
    vi.stubGlobal("fetch", async () => new Response("", { status: 429 }));
    const stopped = await resolve(["--root", store(sources), "--quiet", "--route", "github", "--dry-run"]);
    expect(stopped.out).toContain("hosts that stopped answering: api.github.com");
  });

  it("refuses a date or a route it does not know", async () => {
    const root = store([]);
    const date = await resolve(["--root", root, "--date", "23 Dec"]);
    expect([date.err, date.code]).toEqual(['--date must be YYYY-MM-DD, not "23 Dec"', 1]);
    expect((await resolve(["--root", root, "--route", "post"])).err).toBe("--route must be one of crossref, github, huggingface, preprint, europepmc");
    const text = await resolve(["--root", path.join(root, "absent")]);
    expect(text.code).toBe(1);
  });
});
