import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterAll, describe, expect, it } from "vitest";
import { buildTriage, render } from "../../scripts/licence/triage";
import { folderWith, runScript } from "../helpers/run-script";

/** The licence triage queue on a store of eight sources written here, one per reason a source is
 * or is not in the queue, read with the repository's own licence map. */
const map = fs.readFileSync("data/archive/licence-map.tsv", "utf8");
const basisOf = (basis: string) => {
  const row = map.split("\n").find((line) => !line.startsWith("#") && line.split("\t")[3] === basis);
  if (!row) throw new Error(`the licence map has no ${basis} row`);
  return row.split("\t")[0];
};
const source = (id: string, attributes: Record<string, unknown>) => JSON.stringify({ id, kind: "source", attributes });
const store = (lines: string[]) => folderWith({ "data/archive/licence-map.tsv": map, "data/entities/sources.jsonl": `${lines.join("\n")}\n\n` });
const made: string[] = [];
afterAll(() => {
  for (const dir of made) fs.rmSync(dir, { recursive: true, force: true });
});
const root = () => {
  const dir = store([
    source("s-unresolved", { licence: basisOf("unresolved"), url: "https://arxiv.org/abs/2601.00001", publication_status: "preprint" }),
    source("s-conflicting", { licence: basisOf("conflicting"), artifact_url: "https://github.com/example/model", url: "https://example.org/ignored" }),
    source("s-determined", { licence: basisOf("identifier"), url: "https://example.org/paper" }),
    source("s-unreported", { missing_metadata: { licence: { reason: "unreported" } }, doi: "10.1000/example", url: "not an address" }),
    source("s-unavailable", { missing_metadata: { licence: { reason: "unavailable" } }, doi: "10.1000/other" }),
    source("s-unextracted", { licence: "  ", missing_metadata: { licence: { reason: "unextracted" } } }),
    source("s-receipt", { missing_metadata: { licence: { reason: "inapplicable" } } }),
    source("a-blank", {}),
    JSON.stringify({ id: "a-model", kind: "model" }),
    JSON.stringify({ id: "s-bare", kind: "source" }),
  ]);
  made.push(dir);
  return dir;
};

describe("the licence triage queue", () => {
  it("holds every source without a determined licence, with where to look for its terms", () => {
    const rows = buildTriage(root());
    expect(rows.map((row) => [row.source_id, row.reason, row.resolver, row.host])).toEqual([
      ["a-blank", "no-licence-recorded", "no-url-recorded", ""],
      ["s-bare", "no-licence-recorded", "no-url-recorded", ""],
      ["s-conflicting", "string-conflicting", "repository-licence-at-commit", "github.com"],
      ["s-unavailable", "missing-unavailable", "crossref-license", ""],
      ["s-unextracted", "missing-unextracted", "no-url-recorded", ""],
      ["s-unreported", "missing-unreported", "crossref-license", ""],
      ["s-unresolved", "string-unresolved", "arxiv-api", "arxiv.org"],
    ]);
    expect(rows.find((row) => row.source_id === "s-unresolved")).toMatchObject({ publication_status: "preprint", url: "https://arxiv.org/abs/2601.00001", licence: basisOf("unresolved") });
  });

  it("stops on a licence string the map has no row for", () => {
    const dir = store([source("s-new", { licence: "A licence nobody has reviewed" })]);
    made.push(dir);
    expect(() => buildTriage(dir)).toThrow('No row in data/archive/licence-map.tsv for the licence string "A licence nobody has reviewed" (source s-new).');
  });

  it("renders the counts by reason above one tab-separated line per source", () => {
    const lines = render(buildTriage(root()), "2026-12-24").split("\n");
    expect(lines[2]).toBe("# Generated 2026-12-24 from data/entities/sources.jsonl and data/archive/licence-map.tsv.");
    expect(lines[3]).toBe("# 7 sources in the queue.");
    expect(lines.slice(4, 9).map((line) => line.replace(/\s+/g, " "))).toEqual(["# string-conflicting 1", "# string-unresolved 1", "# missing-unreported 1", "# missing-unavailable 1", "# missing-unextracted 1"]);
    expect(lines).toContain("source_id\treason\tresolver\thost\tpublication_status\tdoi\turl\tlicence");
    expect(lines).toContain("s-unavailable\tmissing-unavailable\tcrossref-license\t\t\t10.1000/other\t\t");
    expect(lines.at(-1)).toBe("");
  });
});

describe("the triage command", () => {
  it("writes the dated file and prints the counts, or writes the rows to the terminal", async () => {
    const dir = root();
    const written = await runScript("scripts/licence/triage.ts", { args: ["--root", dir, "--date", "2026-12-24"] });
    const file = path.join(dir, "maintenance/reports/licence-triage-2026-12-24.tsv");
    expect(written.out.split("\n")[0]).toBe(`${file}: 7 sources`);
    expect(written.out).toMatch(/\n {2}no-licence-recorded +2$/);
    expect(fs.readFileSync(file, "utf8")).toBe(render(buildTriage(dir), "2026-12-24"));

    const elsewhere = path.join(os.tmpdir(), `triage-${process.pid}.tsv`);
    made.push(elsewhere);
    const named = await runScript("scripts/licence/triage.ts", { args: ["--root", dir, "--out", elsewhere] });
    expect(named.out).toContain(`${elsewhere}: 7 sources`);
    expect(fs.readFileSync(elsewhere, "utf8")).toMatch(/^# Generated \d{4}-\d{2}-\d{2} from /m);

    const shown = await runScript("scripts/licence/triage.ts", { args: ["--root", dir, "--date", "2026-12-24", "--stdout"] });
    expect(`${shown.out}\n`).toBe(render(buildTriage(dir), "2026-12-24"));
  });

  it("refuses a date that is not a date", async () => {
    const run = await runScript("scripts/licence/triage.ts", { args: ["--root", root(), "--date", "today"] });
    expect(String(run.error)).toContain('--date must be YYYY-MM-DD, not "today"');
  });
});
