import { describe, expect, it } from "vitest";
import { layerOf, readGrid, walk as walkLayers, type Grid } from "../shared/archive/layers/index";
import { parseLocator } from "../shared/omics/locator";
import { indexLayer, reanchor, resolveGridCell, resolveLocator, resolveQuote, resolveTableCell, spanAt, type LayerIndex, type Resolution } from "../shared/omics/spans/index";

/** Resolvers at the edges the store's own locators do not reach today: a quote under the older
 * selection rule, a page qualifier, a keyed row in a delimited file, a grid whose offsets do not
 * fit the layer, a field that sits under no column, and a quote whose line breaks moved. */
const outcomeOf = (outcome: Resolution) => (outcome.ok ? outcome.span.exact : `refused ${outcome.reason}`);

const PROSE = ["Methods", "", "We trained each model for ten epochs on one node.", "The learning rate", "was fixed at 0.001 and no schedule was used"].join("\n");
const prose = indexLayer(PROSE, "a".repeat(64), "pdf-text-layer@1");

describe("a quoted sentence", () => {
  it("is found under the older selection rule as under the current one", () => {
    const quote = "We trained each model for ten epochs on one node";
    const parsed = parseLocator(`Methods, '${quote}'`);
    expect(outcomeOf(resolveLocator(parsed, prose, null, { legacyQuote: true }))).toBe(quote);
    expect(outcomeOf(resolveLocator(parsed, prose))).toBe(quote);
    // The older rule took the last long quoted run, where the locator prints one after the address.
    const two = parseLocator(`Methods, '${quote}', reported as 'fixed at 0.001 and no schedule was used'`);
    expect(outcomeOf(resolveLocator(two, prose, null, { legacyQuote: true }))).toBe("fixed at 0.001 and no schedule was used");
    const sentence = parseLocator("Methods, sentence beginning 'We trained each model'");
    expect(outcomeOf(resolveLocator(sentence, prose, null, { legacyQuote: true }))).toBe("We trained each model for ten epochs on one node.");
  });

  it("ends at the quote when no sentence end follows it", () => {
    expect(outcomeOf(resolveQuote(prose, "no schedule was used", true))).toBe("no schedule was used");
  });

  it("is relocated across a moved line break, and refused when that leaves two places", () => {
    const at = PROSE.indexOf("The learning rate\nwas fixed");
    const span = spanAt(prose, at, at + "The learning rate\nwas fixed".length);
    const rewrapped = indexLayer(PROSE.replace("The learning rate\nwas fixed", "The learning\nrate was fixed"), "b".repeat(64), "pdf-text-layer@1");
    const moved = reanchor(span, rewrapped);
    expect(moved.ok && [moved.outcome, moved.evidence, moved.span.exact]).toEqual(["relocated", "whitespace", "The learning\nrate was fixed"]);
    const twice = indexLayer(`${rewrapped.text}\n\nThe learning  rate was fixed`, "c".repeat(64), "pdf-text-layer@1");
    expect(outcomeOf(reanchor(span, twice) as Resolution)).toBe("refused quote_ambiguous");
  });
});

describe("a locator into a delimited file", () => {
  const csv = indexLayer(["sample,metric,value", "A,auroc,0.91", "B,auroc,0.88", "B,auprc,0.70"].join("\n"), "d".repeat(64), "text-utf8@1");

  it("finds the row by its label and its other keys", () => {
    expect(outcomeOf(resolveLocator(parseLocator("results.csv, row 'A', column 'value'"), csv))).toBe("0.91");
    expect(outcomeOf(resolveLocator(parseLocator("results.csv, row 'B', metric 'auprc', column 'value'"), csv))).toBe("0.70");
    expect(outcomeOf(resolveLocator(parseLocator("results.csv, row 'B', column 'value'"), csv))).toMatch(/^refused row_/);
  });
});

describe("a page qualifier", () => {
  const paged = indexLayer(["page one text", "\fpage two text", "\fpage three text"].join("\n"), "e".repeat(64), "pdf-text-layer@1");

  it("gives the page when the locator names nothing else to find", () => {
    const outcome = resolveLocator(parseLocator("p. 2"), paged);
    expect(outcomeOf(outcome)).toContain("page two text");
  });
});

describe("a field under no column", () => {
  const layout = indexLayer(
    ["            Table 9. Accuracy by model", "   Model              AUROC", "   Caduceus    0.9"].join("\n"),
    "f".repeat(64),
    "pdf-text-layer@1",
  );

  it("is refused: nearest is not under", () => {
    const outcome = resolveTableCell(layout, { anchor: { kind: "table", value: "9", raw: "Table 9" }, row: "Caduceus", column: "AUROC" });
    expect(outcomeOf(outcome)).toBe("refused column_unaligned");
  });
});

describe("a grid whose offsets do not fit the layer", () => {
  const markup = `<html><body><p>Table 2: Accuracy by model.</p>
<table><thead><tr><th>Model</th><th>AUROC</th></tr></thead>
<tbody><tr><td>Caduceus</td><td>0.912</td></tr></tbody></table></body></html>`;
  let index!: LayerIndex;
  let grid!: Grid;
  for (const { node } of walkLayers(layerOf(Buffer.from(markup, "utf8"), { mediaType: "text/html" }))) {
    if (node.layer) index = indexLayer(node.layer.bytes.toString("utf8"), node.layer.output_sha256, node.layer.normaliser);
    if (node.grid) grid = readGrid(node.grid.bytes.toString("utf8"));
  }
  const request = { anchor: { kind: "table" as const, value: "2", raw: "Table 2" }, row: "Caduceus", column: "AUROC" };
  const changed = (change: (cell: Grid["tables"][number]["cells"][number]) => void): Grid => {
    const copy = structuredClone(grid);
    change(copy.tables[0].cells.find((cell) => cell.text === "0.912")!);
    return copy;
  };

  it("resolves on the grid as built", () => {
    expect(outcomeOf(resolveGridCell(index, grid, request))).toBe("0.912");
  });

  it("is refused when a cell lies past the end of the layer", () => {
    const outcome = resolveGridCell(index, changed((cell) => { cell.start = 100_000; cell.end = 100_005; }), request);
    expect(outcome).toMatchObject({ ok: false, reason: "no_column_geometry", detail: expect.stringContaining("the layer holds fewer characters than that") });
  });

  it("is refused when the layer prints something else at the cell's offsets", () => {
    const outcome = resolveGridCell(index, changed((cell) => { cell.start! -= 3; cell.end! -= 3; }), request);
    expect(outcome).toMatchObject({ ok: false, reason: "no_column_geometry", detail: expect.stringContaining("the layer prints something else there") });
  });
});
