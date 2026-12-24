import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import { parseCsv, validateLiterature, type LiteraturePaper } from "../lib/benchmark-literature";
import { fileSha256, writeImmutableChunks } from "../scripts/omics/stream-files";
import type { CatalogueRecord } from "../shared/omics/catalogue-query";
import { renderLocator } from "../shared/omics/locator";
import { comparisonPanels } from "../shared/omics/published-comparisons";
import { validateRunGuide } from "../shared/omics/run-guide";

/** Refusals and fallbacks of small checks that no other test reaches. */
const record = (kind: string, attributes: Record<string, unknown>): CatalogueRecord =>
  ({ id: "record-1", kind, name: "Record", description: "", status: "source_checked", facets: {}, source_ids: [], links: [], attributes }) as never;

describe("installing an immutable release file", () => {
  const roots: string[] = [];
  afterEach(() => {
    vi.restoreAllMocks();
    for (const root of roots.splice(0)) fs.rmSync(root, { recursive: true, force: true });
  });
  const target = () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "immutable-"));
    roots.push(root);
    return path.join(root, "out", "file.json");
  };

  it("passes on a failed install, and leaves no temporary file", () => {
    const file = target();
    vi.spyOn(fs, "linkSync").mockImplementation(() => {
      throw new Error("no hard links here");
    });
    expect(() => writeImmutableChunks(file, ["bytes"])).toThrow("no hard links here");
    expect(fs.readdirSync(path.dirname(file))).toEqual([]);
  });

  it("accepts the file another writer installed first, when it holds the same bytes", () => {
    const file = target();
    vi.spyOn(fs, "linkSync").mockImplementation(() => {
      fs.writeFileSync(file, "bytes");
      throw new Error("file exists");
    });
    expect(writeImmutableChunks(file, ["by", "tes"])).toBe(fileSha256(file));
    expect(fs.readdirSync(path.dirname(file))).toEqual(["file.json"]);
  });

  it("refuses the file another writer installed first, when it holds other bytes", () => {
    const file = target();
    vi.spyOn(fs, "linkSync").mockImplementation(() => {
      fs.writeFileSync(file, "other bytes");
      throw new Error("file exists");
    });
    expect(() => writeImmutableChunks(file, ["bytes"])).toThrow("file exists");
  });
});

describe("run instructions and published comparisons", () => {
  it("refuses run instructions on a record that is not something to run", () => {
    expect(() => validateRunGuide(record("dataset", { run_guide: {} }), new Map())).toThrow(
      "Run instructions require a benchmark, task, protocol, evaluator, model or method",
    );
  });

  it("refuses comparison panels on a model, and panels that are not a list", () => {
    expect(() => comparisonPanels(record("model", { comparison_panels: [] }))).toThrow("Invalid published comparison on record-1");
    expect(() => comparisonPanels(record("benchmark", { comparison_panels: "none" }))).toThrow("Invalid published comparison on record-1");
    expect(comparisonPanels(record("benchmark", {}))).toEqual([]);
  });
});

describe("a locator's anchor", () => {
  it("prints a file or container anchor as its own value, after the container it sits in", () => {
    expect(renderLocator({ anchors: [{ kind: "file", value: "results/scores.csv", raw: "results/scores.csv" }], selectors: [], qualifiers: [] })).toBe("results/scores.csv");
    expect(renderLocator({ anchors: [{ kind: "container", value: "2", container: "Supplementary Data", raw: "Supplementary Data 2" }], selectors: [], qualifiers: [] })).toBe("Supplementary Data 2");
  });
});

describe("the literature table", () => {
  it("refuses text after a closing quote in a CSV field", () => {
    expect(() => parseCsv('id,title\n1,"quoted"tail\n')).toThrow("Unexpected character after closing CSV quote");
  });

  it("refuses a paper whose address is not a URL", () => {
    const paper = { id: "paper-one", primary_domain: "dna-genomes", publication_status: "preprint", title: "Paper", version: "v1", source_url: "not a url", year: 2026, retrieved_utc: "2026-12-24T00:00:00Z" } as unknown as LiteraturePaper;
    // With a real address the same paper gets past this check, to the one for its results.
    const later = "Paper without a verified numerical row: paper-one";
    expect(() => validateLiterature([{ ...paper, source_url: "https://example.org/paper" }], [])).toThrow(later);
    expect(() => validateLiterature([paper], [])).toThrow(/paper-one/);
    expect(() => validateLiterature([paper], [])).not.toThrow(later);
  });
});
