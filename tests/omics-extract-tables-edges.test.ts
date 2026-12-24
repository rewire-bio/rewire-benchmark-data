import { describe, expect, it } from "vitest";
import { arrowDirection, decode, sectioned, tableMatching } from "../scripts/omics/extract/tables";

/** The table helpers the extractors share: character references by hexadecimal number, the one
 * table a caption names, rows under a section label, and the arrow in a metric heading. */
describe("table helpers", () => {
  it("decodes a character reference written in hexadecimal", () => {
    expect(decode("&#x3b1;-helix &#177; 0.1 &#X2191;")).toBe("α-helix ± 0.1 ↑");
  });

  const page = `<table><caption>Table 1. Accuracy</caption><tr><td>a</td></tr></table>
<table><caption>Table 2. Runtime</caption><tr><td>b</td></tr></table>`;

  it("returns the one table whose caption matches, and refuses none or several", () => {
    expect(tableMatching(page, /Runtime/).caption).toBe("Table 2. Runtime");
    expect(() => tableMatching(page, /Memory/)).toThrow("Expected one table matching /Memory/, found 0");
    expect(() => tableMatching(page, /Table/)).toThrow("Expected one table matching /Table/, found 2");
  });

  it("carries a section label down its rows, and refuses a row of any other width", () => {
    expect(sectioned([["DNA", "a", "1"], ["b", "2"], ["", "c", "3"], ["RNA", "d", "4"]], 2)).toEqual([
      { section: "DNA", cells: ["a", "1"] },
      { section: "DNA", cells: ["b", "2"] },
      { section: "DNA", cells: ["c", "3"] },
      { section: "RNA", cells: ["d", "4"] },
    ]);
    expect(() => sectioned([["DNA", "a", "1"], ["only one"]], 2)).toThrow("Row has 1 cells, expected 2 or 3: only one");
  });

  it("reads the direction off an arrow in a heading, and none where there is no arrow", () => {
    expect([arrowDirection("AUROC ↑"), arrowDirection("RMSE ↓"), arrowDirection("Accuracy")]).toEqual(["higher", "lower", null]);
  });
});
