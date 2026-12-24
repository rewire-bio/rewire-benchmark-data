import fs from "node:fs";
import zlib from "node:zlib";
import { afterEach, describe, expect, it, vi } from "vitest";

/** The layer tree when a step under it fails: nothing is thrown, and the node says what could not
 * be read. The three steps that do not fail on any bytes written here are made to. */
const fail = vi.hoisted(() => ({ container: "", office: false, grid: "" }));
vi.mock("../shared/archive/layers/container", async (original) => {
  const real = await original<typeof import("../shared/archive/layers/container")>();
  return {
    ...real,
    expandContainer: (...args: Parameters<typeof real.expandContainer>) => {
      if (fail.container) throw new Error(fail.container);
      return real.expandContainer(...args);
    },
  };
});
vi.mock("../shared/archive/layers/office/index", async (original) => {
  const real = await original<typeof import("../shared/archive/layers/office/index")>();
  return { ...real, officeLayer: (...args: Parameters<typeof real.officeLayer>) => (fail.office ? null : real.officeLayer(...args)) };
});
vi.mock("../shared/archive/layers/grid/index", async (original) => {
  const real = await original<typeof import("../shared/archive/layers/grid/index")>();
  return {
    ...real,
    gridLayer: (...args: Parameters<typeof real.gridLayer>) => {
      if (fail.grid) throw new Error(fail.grid);
      return real.gridLayer(...args);
    },
  };
});

import { layerOf } from "../shared/archive/layers/index";

afterEach(() => void Object.assign(fail, { container: "", office: false, grid: "" }));

const page = "<html><body><p>Table 1: Scores.</p><table><tr><th>Model</th><th>AUROC</th></tr><tr><td>Alpha</td><td>0.9</td></tr></table></body></html>";

describe("a container", () => {
  const packed = zlib.gzipSync(zlib.gzipSync("plain text inside two wrappers"));

  it("is expanded member by member down to the depth limit, and no further", () => {
    const tree = layerOf(packed);
    expect(tree.members[0].node.members[0].node.layer?.characters).toBeGreaterThan(0);
    const shallow = layerOf(packed, { maxDepth: 1 });
    expect(shallow.members[0].node).toMatchObject({ unsupported: "container nested deeper than the expansion limit", members: [], layer: null });
  });

  it("that cannot be expanded says why", () => {
    fail.container = "the central directory is cut short";
    expect(layerOf(packed)).toMatchObject({ unsupported: "the central directory is cut short", members: [], layer: null });
  });
});

describe("a file whose reader fails", () => {
  it("has no layer and names the reader and its error", () => {
    const tree = layerOf(Buffer.from("%PDF-1.7\nthis is not a PDF body\n%%EOF\n"), { pdftotext: true });
    expect(tree.layer).toBeNull();
    expect(tree.unsupported).toMatch(/^pdf normaliser failed: /);
  });

  it("has no layer when the office reader no longer takes a package the classifier called office", () => {
    fail.office = true;
    const workbook = zlib.gunzipSync(fs.readFileSync("data/omics/use-case-coverage-cnv-20261009/artifacts/nardone2025-table-s1.xlsx.gz"));
    expect(layerOf(workbook)).toMatchObject({ layer: null, unsupported: "office package that the detector no longer recognises" });
  });
});

describe("a file that reads to nothing, or whose tables cannot be read", () => {
  it("keeps its empty layer and reports it", () => {
    const tree = layerOf(Buffer.from("<html><head><title></title></head><body></body></html>"));
    expect(tree.layer?.characters).toBe(0);
    expect(tree.problems).toEqual([`${tree.layer!.normaliser} produced an empty layer`]);
  });

  it("keeps its text layer when the table grid fails, and reports the grid", () => {
    fail.grid = "a table closes before it opens";
    const tree = layerOf(Buffer.from(page));
    expect(tree.layer?.characters).toBeGreaterThan(0);
    expect(tree.grid).toBeNull();
    expect(tree.problems).toEqual([`table grid over ${tree.layer!.normaliser} failed: a table closes before it opens`]);
  });

  it("has a grid beside its text layer when nothing fails", () => {
    expect(layerOf(Buffer.from(page)).grid).not.toBeNull();
  });
});
