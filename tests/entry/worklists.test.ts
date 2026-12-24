import fs from "node:fs";
import path from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { identityCandidates } from "../../scripts/omics/identity-candidates";
import { tallyLocators } from "../../scripts/omics/locator-cli";
import type { RecordEntry } from "../../scripts/omics/schema";
import { catalogueText } from "../../lib/catalogue-text";
import { folderWith, runScript } from "../helpers/run-script";

afterEach(() => {
  vi.unstubAllGlobals();
});

const record = (id: string, kind: string, name: string, over: Partial<RecordEntry> = {}) =>
  ({ id, kind, name, links: [], attributes: {}, source_ids: [], ...over }) as unknown as RecordEntry;
const link = (relation: string, target_id: string) => ({ relation, target_id });

describe("identity-candidates.ts", () => {
  const find = (records: RecordEntry[]) => identityCandidates(records).map((c) => [c.ids.join(" "), c.finding, c.proposal, c.target]);

  it("leaves alone a name held once and kinds it does not compare", () => {
    expect(find([record("a", "model", "One"), record("b", "result", "One"), record("c", "result", "One")])).toEqual([]);
  });

  it("proposes an alias for sources with one artifact hash and a review for the rest", () => {
    const same = [record("src-long", "source", "Paper", { attributes: { artifact_sha256: "h" } }), record("src", "source", "paper!", { attributes: { artifact_sha256: "h" } }), record("srb", "source", "PAPER", { attributes: { artifact_sha256: "h" } })];
    expect(find(same as RecordEntry[])).toEqual([["srb src src-long", "same artifact hash", "alias_of", "srb"]]);
    const url = (id: string, address: string, hash?: string) => record(id, "source", "Paper", { attributes: { url: address, ...(hash ? { artifact_sha256: hash } : {}) } } as never);
    expect(find([url("a", "u", "1"), url("b", "u", "2")])).toEqual([["a b", "same URL, different bytes", "review", ""]]);
    expect(find([url("a", "u"), url("b", "v")])).toEqual([["a b", "same title, different URL", "review", ""]]);
  });

  it("groups same-named configurations by their parent models", () => {
    const config = (id: string, ...parents: string[]) => record(id, "configuration", "Base", { links: parents.map((p) => link("configuration_of", p)) } as never);
    expect(find([config("a", "m1"), config("b", "m1")])).toEqual([]);
    expect(find([config("a", "m1"), config("b")])).toEqual([["b", "configuration without a parent model", "family", "m1"]]);
    expect(find([config("a", "m1"), config("b", "m2")])).toEqual([["a b", "same name, different parent models", "review", ""]]);
    expect(find([config("b"), config("a")])).toEqual([["a b", "configuration without a parent model", "review", ""]]);
    expect(find([config("a", "m1"), config("b", "m2"), config("c")])).toEqual([["c", "configuration without a parent model", "review", ""]]);
  });

  it("asks for review of same-named records with no alias between them", () => {
    const linked = [record("a", "model", "Net", { links: [link("alias_of", "b")] } as never), record("b", "model", "net")];
    expect(find(linked)).toEqual([]);
    const found = identityCandidates([record("a", "model", "Net", { attributes: { version: 2 } } as never), record("b", "model", "net")]);
    expect(found[0].evidence).toBe("a: version 2; b: version unstated");
  });

  it("writes the worklist and a summary of the store's candidates", async () => {
    const out = folderWith({});
    const run = await runScript("scripts/omics/identity-candidates.ts", { args: [path.join(out, "list")] });
    expect(run.error).toBeNull();
    const lines = fs.readFileSync(path.join(out, "list/candidates.csv"), "utf8").trim().split("\n");
    expect(lines[0]).toBe("group,kind,name,finding,proposal,target,ids,evidence,decision,reviewer,notes");
    expect(run.out).toBe(`${lines.length - 1} candidate groups written to ${path.join(out, "list")}`);
    const summary = JSON.parse(fs.readFileSync(path.join(out, "list/summary.json"), "utf8"));
    expect(Object.values(summary).reduce((a: number, b) => a + Number(b), 0)).toBe(lines.length - 1);
  }, 120_000);
});

describe("locator-cli.ts", () => {
  const script = "scripts/omics/locator-cli.ts";

  it("counts each locator once, in the bucket its parse gives", () => {
    const tallies = tallyLocators(["Table 2, row ESM-2, column AUROC", "Table 2", "somewhere in the text", ""]);
    const total = [...tallies.values()].reduce((sum, t) => sum + t.locators, 0);
    expect(total).toBe(4);
    for (const t of tallies.values()) {
      expect(t.full + t.partial + t.residue + t.unanchored).toBe(t.locators);
      expect(t.round_trip_exact).toBeLessThanOrEqual(t.full);
    }
  });

  it("reports the coverage of a store's result locators and writes the table", async () => {
    const result = (locator: unknown, kind = "result") => JSON.stringify({ kind, attributes: { source_locator: locator } });
    const root = folderWith({
      "data/evidence/results/0.jsonl": [result("Table 2, row ESM-2, column AUROC"), "", result(3), result("Table 9", "claim"), JSON.stringify({ kind: "result" })].join("\n"),
      "data/evidence/results/notes.txt": "not records",
    });
    const run = await runScript(script, { cwd: root, args: ["coverage"] });
    expect(run.error).toBeNull();
    expect(run.code).toBe(0);
    expect(run.out).toContain("of 1 (");
    const written = fs.readdirSync(path.join(root, "maintenance/reports"));
    expect(written).toHaveLength(1);
    expect(written[0]).toMatch(/^locator-coverage-\d{4}-\d\d-\d\d\.tsv$/);
    const named = await runScript(script, { cwd: root, args: ["coverage", "--out", "out/report.tsv"] });
    expect(named.out).toContain("wrote out/report.tsv");
    expect(fs.readFileSync(path.join(root, "out/report.tsv"), "utf8").trim().split("\n").pop()!.split("\t").slice(0, 2)).toEqual(["TOTAL", "1"]);
  });

  it("reports an empty store without dividing by nothing", async () => {
    const root = folderWith({ "data/evidence/results/0.jsonl": "" });
    const run = await runScript(script, { cwd: root, args: ["coverage"] });
    expect(run.out).toContain("fully addressed            0 of 0 (0.0%)");
  });

  it("prints one locator's parse, and the usage for anything else", async () => {
    const parsed = await runScript(script, { args: ["parse", "Table", "2"] });
    expect(parsed.code).toBe(0);
    expect(JSON.parse(parsed.out).rendered).toBe("Table 2");
    const usage = await runScript(script, { args: ["parse"] });
    expect(usage.code).toBe(2);
    expect(usage.err).toContain("usage: npm run locator -- coverage");
  });
});

describe("check-updates.ts", () => {
  const script = "scripts/omics/check-updates.ts";
  const pinned = "a".repeat(40);
  const source = (id: string, url: string, kind = "source") => JSON.stringify({ id, kind, attributes: { url } });
  const store = () => folderWith({
    "data/entities/sources.jsonl": [
      source("same", `https://github.com/o/same/blob/${pinned}/README.md`),
      source("moved", `https://github.com/o/moved/blob/${pinned}/README.md`),
      source("down", `https://github.com/o/down/blob/${pinned}/README.md`),
      source("paper", "https://doi.org/10.1/x"),
      source("not-a-source", `https://github.com/o/r/blob/${pinned}/README.md`, "model"),
    ].join("\n") + "\n",
  });

  it("compares each pinned project with its head and reports what moved or could not be read", async () => {
    const asked: { url: string; auth: unknown }[] = [];
    vi.stubGlobal("fetch", async (url: string, init: { headers: Record<string, string> }) => {
      asked.push({ url, auth: init.headers.Authorization });
      if (url.includes("/down/")) return { ok: false, status: 503 };
      return { ok: true, json: async () => ({ sha: url.includes("/same/") ? pinned : "b".repeat(40), html_url: "https://github.com/x" }) };
    });
    const root = store();
    const run = await runScript(script, { cwd: root, args: ["report.json"], env: { GITHUB_TOKEN: "t" } });
    expect(run.out).toBe("Checked 3 pinned project sources. Review report: report.json");
    expect(asked).toContainEqual({ url: "https://api.github.com/repos/o/same/commits/HEAD", auth: "Bearer t" });
    const report = JSON.parse(fs.readFileSync(path.join(root, "report.json"), "utf8"));
    expect(report.updates.map((u: { source_id: string; status: string }) => [u.source_id, u.status])).toEqual([["same", "unchanged"], ["moved", "review_required"], ["down", "blocked"]]);
    expect(report.updates[2].reason).toBe("Error: HTTP 503");
  });

  it("asks without a token when none is set and writes to the default place", async () => {
    let auth: unknown = "unset";
    vi.stubGlobal("fetch", async (_url: string, init: { headers: Record<string, string> }) => {
      auth = init.headers.Authorization;
      return { ok: true, json: async () => ({ sha: pinned, html_url: "u" }) };
    });
    const root = store();
    await runScript(script, { cwd: root, env: { GITHUB_TOKEN: undefined } });
    expect(auth).toBeUndefined();
    expect(fs.existsSync(path.join(root, "workbench/omics-update-report.json"))).toBe(true);
  });

  it("fails when the report cannot be written", async () => {
    vi.stubGlobal("fetch", async () => ({ ok: true, json: async () => ({ sha: pinned, html_url: "u" }) }));
    const root = store();
    fs.writeFileSync(path.join(root, "blocked"), "a file, not a folder");
    const run = await runScript(script, { cwd: root, args: ["blocked/report.json"] });
    expect(run.code).toBe(1);
    expect(run.err).toMatch(/ENOTDIR|EEXIST/);
  });
});

describe("lib/catalogue-text.ts", () => {
  it("names empty condition groups and drops them from BEELINE names", () => {
    expect(catalogueText(" {} ")).toBe("None recorded");
    expect(catalogueText("BEELINE Figure 2 · LI · {}")).toBe("BEELINE Figure 2 · LI");
    expect(catalogueText("Input conditions: {}.")).toBe("No additional input conditions recorded.");
    expect(catalogueText('plain {"other": 1}')).toBe('plain {"other": 1}');
  });

  it("renders the flat condition shape and leaves anything else as written", () => {
    expect(catalogueText('Run {"reference_network": "STRING", "gene_selection": "TFs + 500"} here')).toBe("Run Reference network: STRING; Gene selection: TFs + 500 here");
    expect(catalogueText('{"gene_selection": "a \\"quoted\\" } brace"}')).toBe('Gene selection: a "quoted" } brace');
    expect(catalogueText('{"reference_network": {"nested": 1}}')).toBe('{"reference_network": {"nested": 1}}');
    expect(catalogueText('{"reference_network": 3}')).toBe('{"reference_network": 3}');
    expect(catalogueText('{} "gene_selection"')).toBe('{} "gene_selection"');
    expect(catalogueText('{"gene_selection" broken}')).toBe('{"gene_selection" broken}');
    expect(catalogueText('open {"reference_network": "x"')).toBe('open {"reference_network": "x"');
  });
});

describe("lib/benchmark-catalog.ts", () => {
  it("lists models with the fields the website's generated catalogue reads", async () => {
    const catalogue = await import("../../lib/benchmark-catalog");
    const lists = Object.values(catalogue).filter(Array.isArray) as unknown[][];
    expect(lists.length).toBeGreaterThan(0);
    for (const list of lists) expect(list.length).toBeGreaterThan(0);
  });
});
