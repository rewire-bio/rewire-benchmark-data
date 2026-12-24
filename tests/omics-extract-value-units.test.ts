import { describe, expect, it } from "vitest";
import { readCellValue } from "../shared/omics/extract/value";

/** A cell that prints a unit beside its number: read only under a resource metric, and only in
 * the spellings that cannot be mistaken for something else. */
const under = (printed: string) => readCellValue(printed, true)?.value ?? null;

describe("a cell with a unit, under a resource metric", () => {
  it("reads memory, days, money, power and throughput by dropping the unit", () => {
    expect(["16 GB", "3 days", "$ 120", "120 USD", "250 W", "1,200 reads/s"].map(under)).toEqual(["16", "3", "120", "120", "250", "1200"]);
  });

  it("reads a duration on the scale of its unit", () => {
    expect(["45 min", "3 seconds", "1:02:03", "2 h 30 m"].map(under)).toEqual(["45", "3", "3723", "150"]);
  });

  it("refuses a bare capital S or H, which is a ribosomal subunit or an isotope before it is a unit", () => {
    expect(["16S", "2H"].map(under)).toEqual([null, null]);
  });

  it("refuses digits that make no number, with a duration or with another unit", () => {
    expect(["1 2 . , ms", "1..2 GB", "words"].map(under)).toEqual([null, null, null]);
  });

  it("is not read under any other metric", () => {
    expect(readCellValue("16 GB")).toBeNull();
    expect(readCellValue("45 min")).toBeNull();
  });
});

describe("a cell with a percent sign or a bracket", () => {
  it("reads the number before a percent sign, and refuses words before one", () => {
    expect(readCellValue("45%")).toEqual({ value: "45", spread: null });
    expect(readCellValue("abc%")).toBeNull();
  });

  it("refuses a bracket after something that is no number", () => {
    expect(readCellValue("abc (1-2)")).toBeNull();
    expect(readCellValue("- (1-2)")).toBeNull();
  });
});
