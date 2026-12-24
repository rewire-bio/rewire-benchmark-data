import { afterEach, describe, expect, it, vi } from "vitest";

/** Office packages no careful writer produces: a workbook part that is missing or names a sheet it
 * does not hold, cells without a usable reference, kinds with no reader, and Word markup outside
 * the usual paragraph and table shapes. */
const fail = vi.hoisted(() => ({ expand: "" }));
vi.mock("../shared/archive/layers/container", async (original) => {
  const real = await original<typeof import("../shared/archive/layers/container")>();
  return {
    ...real,
    expandContainer: (...args: Parameters<typeof real.expandContainer>) => {
      if (fail.expand) throw new Error(fail.expand);
      return real.expandContainer(...args);
    },
  };
});

import { officeLayer, readWorkbook, serialiseDocument, type OfficePackage } from "../shared/archive/layers/office/index";

afterEach(() => void (fail.expand = ""));

/** A zip of stored members, which is all a package reader needs. */
function zip(files: Record<string, string>): Buffer {
  const locals: Buffer[] = [];
  const central: Buffer[] = [];
  let offset = 0;
  for (const [path, text] of Object.entries(files)) {
    const data = Buffer.from(text);
    const name = Buffer.from(path);
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt32LE(data.length, 18);
    local.writeUInt32LE(data.length, 22);
    local.writeUInt16LE(name.length, 26);
    const entry = Buffer.alloc(46);
    entry.writeUInt32LE(0x02014b50, 0);
    entry.writeUInt32LE(data.length, 20);
    entry.writeUInt32LE(data.length, 24);
    entry.writeUInt16LE(name.length, 28);
    entry.writeUInt32LE(offset, 42);
    locals.push(local, name, data);
    central.push(entry, name);
    offset += 30 + name.length + data.length;
  }
  const directory = Buffer.concat(central);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(central.length / 2, 8);
  end.writeUInt16LE(central.length / 2, 10);
  end.writeUInt32LE(directory.length, 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, directory, end]);
}
const pkgOf = (files: Record<string, string>): OfficePackage => ({
  kind: "xlsx", evidence: "written in the test", problems: [], members: new Map(Object.entries(files).map(([path, text]) => [path, Buffer.from(text)])),
});
const sheet = (rows: string) => `<worksheet><sheetData>${rows}</sheetData></worksheet>`;

describe("a workbook", () => {
  it("with no workbook part has no sheets and says so", () => {
    const problems: string[] = [];
    expect(readWorkbook(pkgOf({ "xl/worksheets/sheet1.xml": sheet("") }), problems)).toEqual([]);
    expect(problems).toEqual(["the package holds no xl/workbook.xml"]);
  });

  it("finds a sheet by its number when no relationship names its part, and by a path from the package root", () => {
    const problems: string[] = [];
    const sheets = readWorkbook(pkgOf({
      "xl/workbook.xml": '<workbook><sheets><sheet name="First"/><sheet r:id="rId7"/><sheet name="Gone" r:id="rId9"/></sheets></workbook>',
      "xl/_rels/workbook.xml.rels": '<Relationships><Relationship Id="rId7" Target="/xl/other/second.xml"/><Relationship Id="rId9" Target="worksheets/gone.xml"/></Relationships>',
      "xl/worksheets/sheet1.xml": sheet('<row r="1"><c r="A1"><v>1</v></c></row>'),
      "xl/other/second.xml": sheet('<row r="1"><c r="B1"><v>2</v></c></row>'),
    }), problems);
    expect(sheets.map((found) => [found.name, found.path, found.cells.length])).toEqual([
      ["First", "xl/worksheets/sheet1.xml", 1],
      ["sheet2", "xl/other/second.xml", 1],
      ["Gone", "xl/worksheets/gone.xml", 0],
    ]);
    expect(problems).toEqual(["xl/worksheets/gone.xml is declared by the workbook and is not in the package"]);
  });

  it("puts a cell with no reference in the next column, and reports a reference that is not A1 notation or a string it does not hold", () => {
    const problems: string[] = [];
    const [found] = readWorkbook(pkgOf({
      "xl/workbook.xml": '<workbook><sheets><sheet name="Only"/></sheets></workbook>',
      "xl/sharedStrings.xml": "<sst><si><t>Model</t></si></sst>",
      "xl/worksheets/sheet1.xml": sheet('<row r="2"><c r="A2" t="s"><v>0</v></c><c><v>0.5</v></c><c r="third"><v>0.7</v></c><c r="D2" t="s"><v>9</v></c></row>'),
    }), problems);
    expect(found.cells.map((cell) => [cell.row, cell.column, cell.value])).toEqual([[2, 1, "Model"], [2, 2, "0.5"], [2, 3, "0.7"]]);
    expect(problems).toEqual([
      "xl/worksheets/sheet1.xml: cell reference third is not A1 notation",
      "xl/worksheets/sheet1.xml: shared string index 9 is outside the table of 1",
    ]);
  });
});

describe("a package with no reader", () => {
  it("is named for what it is, with the reason it has no layer", () => {
    const slides = officeLayer(zip({ "ppt/presentation.xml": "<presentation/>" }))!;
    expect(slides).toMatchObject({ kind: "pptx", layer: null, unsupported: "office presentation package, no normaliser" });
    const open = officeLayer(zip({ mimetype: "application/vnd.oasis.opendocument.spreadsheet", "META-INF/manifest.xml": "<manifest/>" }))!;
    expect(open).toMatchObject({ kind: "opendocument", layer: null, unsupported: "opendocument package, no normaliser" });
    const bare = officeLayer(zip({ "[Content_Types].xml": "<Types/>" }))!;
    expect(bare).toMatchObject({ kind: "ooxml", layer: null, unsupported: "office package with no recognised main part, no normaliser" });
  });

  it("takes its kind from the content types where they say more than the part names", () => {
    const macro = officeLayer(zip({
      "[Content_Types].xml": '<Types><Override PartName="/xl/workbook.xml" ContentType="application/vnd.ms-excel.sheet.macroEnabled.main+xml"/></Types>',
      "xl/workbook.xml": '<workbook><sheets><sheet name="Only"/></sheets></workbook>',
      "xl/worksheets/sheet1.xml": sheet('<row r="1"><c r="A1"><v>1</v></c></row>'),
    }))!;
    expect(macro.kind).toBe("xlsm");
    expect(macro.evidence).toBe("[Content_Types].xml declares application/vnd.ms-excel.sheet.macroenabled.main+xml");
    expect(macro.layer).not.toBeNull();
  });

  it("is reported, not thrown, when the package does not expand", () => {
    fail.expand = "the central directory is cut short";
    expect(officeLayer(zip({ "xl/workbook.xml": "<workbook/>" }))).toMatchObject({
      kind: "ooxml", evidence: "zip signature", layer: null, unsupported: "office package did not expand: the central directory is cut short", problems: [],
    });
  });

  it("is nothing at all for a zip that is no office package", () => {
    expect(officeLayer(zip({ "readme.txt": "plain" }))).toBeNull();
  });
});

describe("a Word document", () => {
  const run = (inner: string) => `<w:p><w:r>${inner}</w:r></w:p>`;

  it("writes a tab as a space, a break as a line, and the special hyphens and symbols as characters", () => {
    const text = serialiseDocument(`<w:document><w:body>${run("<w:t>a</w:t><w:tab/><w:t>b</w:t><w:br/><w:t>c</w:t><w:cr/><w:t>d</w:t><w:noBreakHyphen/><w:softHyphen/><w:sym w:char=\"03B1\"/><w:sym w:char=\"zz\"/><w:sym/>")}</w:body></w:document>`);
    expect(text.split("\n").filter(Boolean)).toEqual(["a b", "c", "d\u2011\u00ad\u03b1"]);
  });

  it("keeps a break inside a table cell on the cell's line, and a cell outside any row in the text", () => {
    const table = serialiseDocument(`<w:tbl><w:tr><w:tc>${run("<w:t>one</w:t><w:br/><w:t>two</w:t>")}</w:tc><w:tc>${run("<w:t>0.5</w:t>")}</w:tc></w:tr></w:tbl>`);
    expect(table.split("\n").filter(Boolean)).toEqual(["one two\t0.5"]);
    const loose = serialiseDocument(`<w:tc>${run("<w:t>loose cell</w:t>")}</w:tc>${run("<w:t> and after</w:t>")}`);
    expect(loose.split("\n").filter(Boolean)).toEqual(["loose cell and after"]);
  });
});
