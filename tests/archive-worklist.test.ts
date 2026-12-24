import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { readWorkList, sourceClassOf, summarise } from "../shared/archive/worklist";

/** The fetch work list, read from a sources file written here: which address each source is
 * fetched from, which sources have none, and the counts a fetch run is planned from. */
const roots: string[] = [];
afterEach(() => roots.splice(0).forEach((root) => fs.rmSync(root, { recursive: true, force: true })));

function storeOf(records: object[]): string {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "worklist-"));
  roots.push(root);
  fs.mkdirSync(path.join(root, "data/entities"), { recursive: true });
  fs.writeFileSync(
    path.join(root, "data/entities/sources.jsonl"),
    `${records.map((record) => JSON.stringify(record)).join("\n")}\n\n`,
  );
  return root;
}
const source = (id: string, attributes?: Record<string, unknown>) => ({ id, kind: "source", ...(attributes ? { attributes } : {}) });

describe("the fetch work list", () => {
  const records = [
    source("paper-a", { artifact_url: "https://arxiv.org/pdf/2601.00001", url: "https://example.org/a", doi: "10.1/a" }),
    source("paper-b", { artifact_url: "ftp://example.org/b.pdf", url: "https://zenodo.org/records/1" }),
    source("paper-c", { url: "https://zenodo.org/records/1" }),
    source("paper-d", { url: "https://[not-a-host/d", doi: "10.1/d" }),
    source("paper-e", { url: "  ", doi: " " }),
    source("paper-f"),
    { id: "model-a", kind: "model", attributes: { url: "https://example.org/model" } },
  ];

  it("takes the first web address of each source and sets aside the sources without one", () => {
    const { items, withoutUrl } = readWorkList(storeOf(records));
    expect(items.map((item) => [item.source_id, item.host])).toEqual([
      ["paper-a", "arxiv.org"],
      ["paper-b", "zenodo.org"],
      ["paper-c", "zenodo.org"],
    ]);
    expect(withoutUrl).toEqual([
      { source_id: "paper-d", doi: "10.1/d" },
      { source_id: "paper-e", doi: null },
      { source_id: "paper-f", doi: null },
    ]);
  });

  it("counts the sources by class and host, most frequent first", () => {
    const summary = summarise(storeOf(records));
    expect(summary).toMatchObject({
      sources: 6,
      with_url: 3,
      doi_only: 1,
      neither: 2,
      distinct_urls: 2,
      shared_urls: 1,
      with_doi: 1,
    });
    expect(Object.entries(summary.by_host)).toEqual([["zenodo.org", 2], ["arxiv.org", 1]]);
    expect(Object.keys(summary.by_class)[0]).toBe(sourceClassOf("zenodo.org"));
    expect(sourceClassOf("Example.org")).toBe("other-web");
  });
});
