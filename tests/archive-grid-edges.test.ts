import { describe, expect, it } from "vitest";
import { htmlRules } from "../shared/archive/layers/html";
import { cellAt, gridOf } from "../shared/archive/layers/grid/index";

/** Tables no careful publisher writes, which the grid must place without running away: spans
 * past the limits, a cell outside any row, a caption inside a caption. */
const gridFrom = (markup: string) => gridOf(markup, htmlRules, "html-table-grid@1", "html-text@1", "0".repeat(64)).grid;
const problemsOf = (markup: string) => gridFrom(markup).tables.flatMap((table) => table.problems);

describe("a table written past the limits", () => {
  it("places a span over 1,000 cells as one cell", () => {
    const grid = gridFrom('<table><tr><td colspan="2000">a</td><td>b</td></tr></table>');
    expect(grid.tables[0].problems).toEqual(['table 0, row 1 writes colspan="2000", over the 1000 cell limit, so it is placed as one']);
    expect(grid.tables[0].cells.map((cell) => [cell.column, cell.column_span])).toEqual([[0, 1], [1, 1]]);
  });

  it("stops placing cells past column 4,096", () => {
    const cells = '<td colspan="1000">x</td>'.repeat(6);
    expect(problemsOf(`<table><tr>${cells}</tr><tr>${cells}</tr></table>`)).toEqual(["the table runs past column 4096, so the rest of it is not placed"]);
  });

  it("stops placing cells once the spans cover more than a million coordinates", () => {
    const wide = '<td rowspan="1000" colspan="1000">x</td>';
    expect(problemsOf(`<table><tr>${wide}${wide}</tr><tr>${wide}</tr></table>`)).toEqual(["the spans cover more than 1000000 coordinates, so the rest of the table is not placed"]);
  });
});

describe("a table written out of order", () => {
  it("puts a cell outside any row in a row of its own", () => {
    const grid = gridFrom("<table><td>a</td><th>b</th></table>");
    expect(grid.tables[0].problems).toEqual(["a td outside any tr, placed in a row of its own"]);
    expect(grid.tables[0].cells.map((cell) => [cell.row, cell.column])).toEqual([[0, 0], [0, 1]]);
    expect(cellAt(grid.tables[0], 0, 1)).toMatchObject({ column: 1 });
    expect(cellAt(grid.tables[0], 5, 5)).toBeNull();
  });

  it("reads a caption inside a caption as one caption", () => {
    const grid = gridFrom("<table><caption>Outer <caption>inner</caption> rest</caption><tr><td>1</td></tr></table>");
    expect(grid.tables).toHaveLength(1);
    expect(grid.tables[0].caption).not.toBeNull();
    expect(grid.tables[0].cells).toHaveLength(1);
  });
});
