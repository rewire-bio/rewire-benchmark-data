import { describe, expect, it } from "vitest";
import { blockMarker } from "../shared/archive/layers/office/index";
import { parseLocator } from "../shared/omics/locator";
import { indexLayer, resolveSheetCell, sheetRequest, type Resolution } from "../shared/omics/spans/index";

/** A sheet cell named by its heading, and the wordings a locator names a row and a column in. */
const layer = indexLayer(
  [
    `${blockMarker}1\tBlocks\tA1:E4`,
    "Dataset\tCaller\tRecall\tScore\tScore",
    "CLL\tLoFreq\t0.42\t0.07\t0.5",
    "\tStrelka\t0.68\t0.17\t0.6",
    "",
  ].join("\n"),
  "f".repeat(64),
  "ooxml-sheet-tsv@1",
);
const textOf = (outcome: Resolution) => (outcome.ok ? outcome.span.exact : `refused ${outcome.reason}`);

describe("a sheet column named by its heading", () => {
  it("is refused when no row above prints the heading, or two columns do", () => {
    expect(textOf(resolveSheetCell(layer, { sheet: "Blocks", row: 3, columnHeader: "Precision" }))).toBe("refused column_not_found");
    expect(textOf(resolveSheetCell(layer, { sheet: "Blocks", row: 3, columnHeader: "Score" }))).toBe("refused column_ambiguous");
  });

  it("resolves when the heading is printed over the column the cell reference names", () => {
    const agreed = resolveSheetCell(layer, { sheet: "Blocks", cell: "C3", columnHeader: "Recall" });
    expect(textOf(agreed)).toBe("0.68");
    expect(textOf(resolveSheetCell(layer, { sheet: "Blocks", cell: "B3", columnHeader: "Recall" }))).toBe("refused column_not_found");
  });
});

describe("a locator for a sheet cell", () => {
  const request = (text: string) => sheetRequest(parseLocator(text));

  it("reads a column letter written before the heading", () => {
    expect(request("sheet 'Blocks', column C 'Recall', row 3")).toMatchObject({ sheet: "Blocks", row: 3, column: 3, columnHeader: "Recall" });
    // A word after "column" is not a run of column letters.
    expect(request("sheet 'Blocks', row '3.', column Recall 'Recall'")).toEqual({ sheet: "Blocks", rowKeys: [], row: 3, columnHeader: "Recall" });
  });

  it("reads a row number written as a quoted value, and keeps the first row it is given", () => {
    expect(request("Supplementary workbook sheet 'Blocks', rows '3', column D 'Precision'")).toMatchObject({ sheet: "Blocks", row: 3, column: 4 });
    expect(request("sheet 'Blocks', row 3, rows '9', column 'Recall'")).toMatchObject({ row: 3 });
    expect(request("sheet 'Blocks', rows '0', column 'Recall'")).toBeNull();
  });

  it("takes a named row as a key the row must print, and leaves out what stands above the row", () => {
    expect(request("Sheet 'Blocks', row 3; block 'CLL'; caller 'Strelka'; row 'Strelka'; column 'Recall'")).toMatchObject({
      sheet: "Blocks", row: 3, columnHeader: "Recall",
      rowKeys: [{ key: "caller", value: "Strelka" }, { key: "row", value: "Strelka" }],
    });
  });
});
