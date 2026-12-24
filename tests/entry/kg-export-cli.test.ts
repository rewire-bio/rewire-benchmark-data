import fs from "node:fs";
import path from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { folderWith, runScript } from "../helpers/run-script";

/** `npm run kg` in a temporary folder holding a copy of the ontology, with a handful of records
 * standing in for the store. The quads themselves are covered by tests/linked-data.test.ts. */
const m = vi.hoisted(() => ({ records: [] as any[], roots: [] as unknown[] }));
vi.mock("../../scripts/omics/records", () => ({
  loadRecords: (root?: string) => {
    m.roots.push(root);
    return m.records;
  },
}));

const repo = path.resolve(".");
const script = path.join(repo, "scripts/kg/export.ts");
const entry = (id: string, kind: string, links: object[] = []) => ({ id, kind, name: id, description: "", status: "source_checked", facets: {}, source_ids: [], links, attributes: {} });
let cwd: string;
const kg = (...args: string[]) => runScript(script, { cwd, args });
const read = (name: string) => fs.readFileSync(path.join(cwd, name), "utf8");

beforeEach(() => {
  cwd = folderWith({ "ids.txt": "baseline-a\n" });
  fs.cpSync(path.join(repo, "data/ontology"), path.join(cwd, "data/ontology"), { recursive: true });
  fs.symlinkSync(path.join(repo, "data/vocab"), path.join(cwd, "data/vocab"));
  m.records = [entry("baseline-a", "baseline", [{ relation: "implemented_by", target_id: "model-a" }]), entry("model-a", "model")];
  m.roots = [];
});

describe("npm run kg", () => {
  it("context and terms rewrite the generated ontology files as they are committed", async () => {
    expect((await kg("context")).out).toBe("Wrote data/ontology/context.jsonld");
    expect((await kg("terms")).out).toBe("Wrote data/ontology/rb-attributes.ttl and data/ontology/attribute-shapes.ttl");
    for (const name of ["context.jsonld", "rb-attributes.ttl", "attribute-shapes.ttl"])
      expect(read(`data/ontology/${name}`)).toBe(fs.readFileSync(path.join(repo, "data/ontology", name), "utf8"));
  });

  it("export writes the quads and a manifest, labelled unreleased before a release is cut", async () => {
    const run = await kg("export");
    const manifest = JSON.parse(read("public/kg/manifest.json"));
    const quads = read("public/kg/asserted.nq").trim().split("\n");
    expect(manifest).toMatchObject({ format_version: "1.0", release_id: "unreleased", inferred: null, files: { "asserted.nq": { quads: quads.length } } });
    expect(manifest.files["asserted.nq"].sha256).toMatch(/^[a-f0-9]{64}$/);
    expect(run.out).toBe(`Wrote ${quads.length} quads for unreleased to public/kg/`);
  });

  it("export names the release when one has been built", async () => {
    fs.mkdirSync(path.join(cwd, "public/omics"), { recursive: true });
    fs.writeFileSync(path.join(cwd, "public/omics/manifest.json"), JSON.stringify({ release_id: "2026-12-23-aaaaaaaaaaaa" }));
    expect((await kg("export")).out).toMatch(/^Wrote \d+ quads for 2026-12-23-aaaaaaaaaaaa to public\/kg\/$/);
    expect(JSON.parse(read("public/kg/manifest.json")).release_id).toBe("2026-12-23-aaaaaaaaaaaa");
  });

  it("subset writes the quads of the named records and the targets they link to", async () => {
    const run = await kg("subset", "ids.txt", "out");
    expect(run.out).toMatch(/^Wrote \d+ quads: 1 records to check, 1 link targets\.$/);
    expect(read("out/asserted.nq")).toContain("baseline-a");
    expect(read("out/context.txt").trim().split("\n")).toHaveLength(1);
    expect(m.roots).toEqual(["."]);
    await kg("subset", "--root", "elsewhere", "ids.txt", "out2");
    expect(m.roots[1]).toBe("elsewhere");
    expect(fs.existsSync(path.join(cwd, "out2/asserted.nq"))).toBe(true);
  });

  it("subset prints its usage when --root leaves it without an ids file and a folder", async () => {
    const run = await kg("subset", "--root", "elsewhere", "ids.txt");
    expect(run.err).toBe("Usage: npm run kg -- subset [--root <dir>] <ids-file> <dir>");
    expect(run.code).toBe(1);
  });

  it("draft-block writes the draft settings of this checkout", async () => {
    expect((await kg("draft-block", "draft.json")).out).toBe("Wrote draft.json");
    await kg("export");
    expect(JSON.parse(read("draft.json"))).toEqual(JSON.parse(read("public/kg/manifest.json")).draft);
  });

  it("prints its usage for anything else", async () => {
    for (const args of [[], ["tidy"], ["subset", "ids.txt"], ["draft-block"]]) {
      const run = await kg(...args);
      expect(run.err).toBe("Usage: npm run kg -- context | export | terms | subset <ids-file> <dir> | draft-block <file>");
      expect(run.code).toBe(1);
    }
  });
});
