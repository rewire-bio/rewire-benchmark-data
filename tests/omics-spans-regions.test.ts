import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import { indexLayer } from "../shared/omics/spans/offsets";
import { columnIndex, delimiterOf, fieldsOf, resolveDelimitedCell, resolveKeyedRow, resolveLineRange, resolvePage } from "../shared/omics/spans/regions";

/** The resolvers that address a region directly, on layers written here: what each refuses and
 * what it returns, one case per reason. */
const layerOf = (text: string, normaliser = "text-utf8@1") => indexLayer(text, createHash("sha256").update(text).digest("hex"), normaliser);
const reason = (outcome: ReturnType<typeof resolveLineRange>) => (outcome.ok ? `resolved ${outcome.span.exact}` : outcome.reason);
const exact = (outcome: ReturnType<typeof resolveLineRange>) => (outcome.ok ? outcome.span.exact : `refused ${outcome.reason}`);

const csv = layerOf(['Source,Algorithm,F1,"Notes, free",F1', "SGNex_MCF7,GFSeeker,0.81,,0.5", 'SGNex_MCF7,"Arriba ""v2""",0.74,"slow, exact",0.4', "", "SGNex_K562,GFSeeker,0.66,ok,0.3", "SGNex_K562,GFSeeker,0.67,ok"].join("\n"));
const tsv = layerOf("\n\nModel\tAUROC\nAlpha\t0.9\n");

describe("fields of a delimited line", () => {
  it("reads the delimiter off the line, tab first", () => {
    expect(delimiterOf("a\tb,c")).toBe("\t");
    expect(delimiterOf("a,b")).toBe(",");
    expect(delimiterOf("one field")).toBeNull();
  });

  it("keeps a quoted delimiter inside its field and doubles quotes down to one", () => {
    expect(fieldsOf(csv, 0, ",").map((field) => field.text)).toEqual(["Source", "Algorithm", "F1", "Notes, free", "F1"]);
    const arriba = fieldsOf(csv, 2, ",")[1];
    expect(arriba.text).toBe('Arriba "v2"');
    // The offsets cover the quotes the file prints.
    expect(csv.text.slice(arriba.from, arriba.to)).toBe('"Arriba ""v2"""');
  });

  it("counts column letters from A", () => {
    expect([columnIndex("A"), columnIndex("z"), columnIndex("AA")]).toEqual([0, 25, 26]);
  });
});

describe("a cell by line and column, or by A1 notation", () => {
  it("resolves both forms to the field, with its header and row label", () => {
    const byHeader = resolveDelimitedCell(csv, { line: 2, column: "algorithm" });
    expect(byHeader).toMatchObject({ ok: true, kind: "delimited_cell", column_header: "Algorithm", row_label: "SGNex_MCF7" });
    expect(exact(byHeader)).toBe("GFSeeker");
    expect(exact(resolveDelimitedCell(csv, { cell: "c3" }))).toBe("0.74");
    // The header is the first line that prints anything.
    expect(exact(resolveDelimitedCell(tsv, { cell: "B4" }))).toBe("0.9");
    // A cell past the header's last column has no header to name.
    const wide = layerOf("a,b\n1,2,3\n");
    expect(resolveDelimitedCell(wide, { cell: "C2" })).toMatchObject({ ok: true, column_header: undefined, row_label: "1" });
  });

  it("refuses with the reason that applies", () => {
    expect(reason(resolveDelimitedCell(layerOf("a,b\n1,2", "html-text@1"), { cell: "A1" }))).toBe("no_column_geometry");
    expect(reason(resolveDelimitedCell(layerOf("prose only\nmore prose"), { cell: "A1" }))).toBe("no_column_geometry");
    expect(reason(resolveDelimitedCell(layerOf(""), { cell: "A1" }))).toBe("no_column_geometry");
    expect(reason(resolveDelimitedCell(csv, { cell: "row 3" }))).toBe("no_resolver_for_kind");
    expect(reason(resolveDelimitedCell(csv, {}))).toBe("no_anchor");
    expect(reason(resolveDelimitedCell(csv, { line: 0, column: "F1" }))).toBe("line_out_of_range");
    expect(reason(resolveDelimitedCell(csv, { cell: "A99" }))).toBe("line_out_of_range");
    expect(reason(resolveDelimitedCell(csv, { line: 2 }))).toBe("column_not_found");
    expect(reason(resolveDelimitedCell(csv, { line: 2, column: "Precision" }))).toBe("column_not_found");
    expect(reason(resolveDelimitedCell(csv, { line: 2, column: "F1" }))).toBe("column_ambiguous");
    expect(reason(resolveDelimitedCell(csv, { cell: "H2" }))).toBe("cell_empty");
    expect(reason(resolveDelimitedCell(csv, { cell: "D2" }))).toBe("cell_empty");
  });
});

describe("a cell by the keys of its row", () => {
  const keys = (...pairs: [string | null, string][]) => pairs.map(([key, value]) => ({ key, value }));

  it("finds the one row every key holds on, by a named column or by any field", () => {
    const named = resolveKeyedRow(csv, { column: "Algorithm", constraints: keys(["Source", "sgnex_mcf7"], ["Notes, free", "slow, exact"]) });
    expect(named).toMatchObject({ ok: true, kind: "delimited_cell", column_header: "Algorithm", row_label: "SGNex_MCF7" });
    expect(exact(named)).toBe('"Arriba ""v2"""');
    // A key the header does not name is looked for in every field of the line.
    expect(exact(resolveKeyedRow(csv, { column: "Source", constraints: keys([null, 'Arriba "v2"']) }))).toBe("SGNex_MCF7");
    expect(exact(resolveKeyedRow(csv, { column: "Source", constraints: keys(["row", "0.81"]) }))).toBe("SGNex_MCF7");
  });

  it("refuses with the reason that applies", () => {
    const one = keys(["Source", "SGNex_MCF7"], ["Algorithm", "GFSeeker"]);
    expect(reason(resolveKeyedRow(layerOf("a,b\n1,2", "html-text@1"), { column: "a", constraints: one }))).toBe("no_column_geometry");
    expect(reason(resolveKeyedRow(csv, { column: "Algorithm", constraints: [] }))).toBe("no_row_in_locator");
    expect(reason(resolveKeyedRow(layerOf("prose only"), { column: "a", constraints: one }))).toBe("no_column_geometry");
    expect(reason(resolveKeyedRow(csv, { column: "Precision", constraints: one }))).toBe("column_not_found");
    expect(reason(resolveKeyedRow(csv, { column: "F1", constraints: one }))).toBe("column_ambiguous");
    expect(reason(resolveKeyedRow(csv, { column: "Algorithm", constraints: keys(["Source", "HepG2"]) }))).toBe("row_key_unmatched");
    expect(reason(resolveKeyedRow(csv, { column: "Algorithm", constraints: keys(["Algorithm", "GFSeeker"]) }))).toBe("row_ambiguous");
    expect(reason(resolveKeyedRow(csv, { column: "Notes, free", constraints: one }))).toBe("cell_empty");
    // The last line stops one field short of the second F1 column, which is not named twice here.
    const short = layerOf("Model,AUROC,Runs\nAlpha,0.9\n");
    expect(reason(resolveKeyedRow(short, { column: "Runs", constraints: keys(["Model", "Alpha"]) }))).toBe("cell_empty");
  });
});

describe("lines and pages", () => {
  const lines = layerOf("first\nsecond\nthird");
  const pages = layerOf("page one\fpage two\fpage three", "pdf-text-layer@1");

  it("addresses one line or a run of lines, counted from 1, and stops at the last line", () => {
    expect(resolveLineRange(lines, 2)).toMatchObject({ ok: true, kind: "line_range" });
    expect(exact(resolveLineRange(lines, 2))).toBe("second");
    expect(exact(resolveLineRange(lines, 2, 3))).toBe("second\nthird");
    expect(exact(resolveLineRange(lines, 3, 40))).toBe("third");
    expect(exact(resolveLineRange(lines, 2, 1))).toBe("second");
    for (const from of [0, 1.5, 4]) expect(reason(resolveLineRange(lines, from))).toBe("line_out_of_range");
  });

  it("addresses a page between form feeds, and refuses where there are none or too few", () => {
    expect(resolvePage(pages, 1)).toMatchObject({ ok: true, kind: "page" });
    expect([1, 2, 3].map((page) => exact(resolvePage(pages, page)))).toEqual(["page one", "page two", "page three"]);
    const outside = resolvePage(pages, 4);
    expect(outside).toMatchObject({ ok: false, reason: "page_out_of_range" });
    expect(JSON.stringify(outside)).toContain("page 4 is outside a layer of 3 pages");
    expect(reason(resolvePage(pages, 0))).toBe("page_out_of_range");
    expect(JSON.stringify(resolvePage(lines, 1))).toContain("text-utf8@1 writes no page breaks");
  });
});
