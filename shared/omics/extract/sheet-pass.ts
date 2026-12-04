/** Every sheet of an Office workbook, read mechanically.
 *
 * `ooxml-sheet-tsv@1` keeps the workbook's geometry: one block per sheet, one line per sheet
 * row, one tab separated field per column. So the same pass works here with no inference at
 * all, and the address is stronger than a table's: a cell has an A1 reference, which the
 * locator grammar already carries as `sheet_cell`.
 *
 * The off by one is the thing to get right and it is not this file's rule. A block opens with a
 * header line that is not a sheet row, so sheet row R is the layer line at the block's header
 * line plus R. `shared/omics/spans/sheet.ts` states that, tests it against a stored workbook,
 * and explains that reading the blocks as a plain delimited file shifts every row and still
 * returns a number, which is the worst thing a reader of this layer can do. The arithmetic here
 * is the same arithmetic.
 *
 * Row 1 is the heading row, which is where that same file says a sheet puts its column names.
 * No second heuristic is tried: a workbook whose names sit two rows down produces candidates
 * with the heading the first row prints, which is what the document prints there, and the
 * mismatch is visible in the candidate rather than papered over.
 *
 * What the workbook prints is not what a paper prints. A computed cell is stored as the full
 * double, 0.81699999999999995 where the paper shows 0.82. The candidate keeps the characters
 * the layer holds, because those are the characters the span covers.
 */
import { columnLabel, type SheetBlock } from "../../archive/layers/office/address";
import { unescapeCell } from "../../archive/layers/office/sheet";
import { readCellValue } from "./value";
import { spanAt, type LayerIndex } from "../spans/offsets";
import { blocksOf, fieldsOfLine, type SheetField } from "../spans/sheet";
import type { Candidate } from "./candidate";
import { buildCandidate } from "./build";
import { decideCell, headingLevels, orientationOf, type Decider } from "./decide";
import { namesResourceMetric, resolveMetricHeading, tableMetricContext } from "./labels";
import type { LayerTally } from "./grid-pass";

const valueOf = (field: { text: string } | undefined): string => (field === undefined ? "" : unescapeCell(field.text));

const MAX_LEADING_HEADER_SCAN = 20;

interface SheetStructure {
  headerRow: number;
  headerSource: "first_row" | "inferred";
  headerRule: string | null;
  caption: string;
  headings: SheetField[];
  headingText: string[];
  stubCols: number[];
}

function detectSheetStructure(index: LayerIndex, block: SheetBlock, decider: Decider): SheetStructure {
  const row1Fields = fieldsOfLine(index, block.header_line + 1);
  const row1Text = row1Fields.map((field) => valueOf(field).trim());
  const nonEmpty1 = row1Text.filter((t) => t !== "").length;

  let headerRow = 1;
  let headerSource: "first_row" | "inferred" = "first_row";
  let headerRule: string | null = null;
  let caption = "";
  let headings = row1Fields;
  let headingText = row1Text;

  if (nonEmpty1 <= 1 && block.rows >= 2) {
    const scanLimit = Math.min(block.rows - 1, MAX_LEADING_HEADER_SCAN);
    for (let r = 2; r <= scanLimit; r += 1) {
      const flds = fieldsOfLine(index, block.header_line + r);
      const texts = flds.map((f) => valueOf(f).trim());
      if (texts.filter((t) => t !== "").length < 2) continue;
      // Require at least one numeric cell in a subsequent data column so title banners are not promoted.
      let hasBodyNumber = false;
      for (let br = r + 1; br <= block.rows && !hasBodyNumber; br += 1) {
        const bf = fieldsOfLine(index, block.header_line + br);
        for (let c = 2; c <= bf.length; c += 1) {
          if (readCellValue(valueOf(bf[c - 1])) !== null) {
            hasBodyNumber = true;
            break;
          }
        }
      }
      if (!hasBodyNumber) continue;
      headerRow = r;
      headerSource = "inferred";
      headerRule = "leading_title_skip@1";
      headings = flds;
      headingText = texts;
      for (let tr = 1; tr < headerRow; tr += 1) {
        const tf = fieldsOfLine(index, block.header_line + tr);
        const firstText = tf.map((f) => valueOf(f).trim()).find((t) => t !== "");
        if (firstText) {
          caption = firstText;
          break;
        }
      }
      break;
    }
  }

  const stubCols: number[] = [];
  if (headingText.length > 1) {
    const headingContext = tableMetricContext(decider.metrics, headingText);
    stubCols.push(1);
    for (let c = 2; c <= headingText.length; c += 1) {
      const hdr = headingText[c - 1] ?? "";
      if (hdr !== "" && resolveMetricHeading(decider.metrics, hdr, headingContext).decided !== null) break;
      let nonEmptyInCol = 0;
      let numericInCol = 0;
      for (let r = headerRow + 1; r <= block.rows; r += 1) {
        const bf = fieldsOfLine(index, block.header_line + r);
        const val = valueOf(bf[c - 1]).trim();
        if (val !== "") {
          nonEmptyInCol += 1;
          if (readCellValue(val) !== null) {
            numericInCol += 1;
            break;
          }
        }
      }
      if (numericInCol === 0 && nonEmptyInCol > 0) stubCols.push(c);
      else break;
    }
  }

  return { headerRow, headerSource, headerRule, caption, headings, headingText, stubCols };
}

/** Candidates from one sheet layer, in sheet then row then column order. */
export function sheetCandidates(args: {
  decider: Decider;
  sourceId: string;
  index: LayerIndex;
  sanity: string;
}): { candidates: Candidate[]; tally: LayerTally } {
  const { decider, index } = args;
  const blocks: SheetBlock[] = blocksOf(index);
  const candidates: Candidate[] = [];
  let seen = 0;
  let header = 0;
  let label = 0;
  let empty = 0;
  let notNumeric = 0;

  for (const block of blocks) {
    if (block.rows < 1) continue;
    const { headerRow, headerSource, headerRule, caption, headings, headingText, stubCols } = detectSheetStructure(
      index,
      block,
      decider,
    );
    const labelColumn = stubCols.length > 0 ? stubCols[0] : -1;
    const multiStub = stubCols.length >= 2;
    seen += headings.length;
    header += headings.length;

    const resolvedRowLabels: { rowLabel: string; spanField: SheetField | undefined }[] = [];
    let lastStub0Text = "";
    let lastStub0Field: SheetField | undefined;
    for (let row = headerRow + 1; row <= block.rows; row += 1) {
      const fields = fieldsOfLine(index, block.header_line + row);
      const anyText = fields.some((f) => valueOf(f).trim() !== "");
      if (!anyText) {
        lastStub0Text = "";
        lastStub0Field = undefined;
        resolvedRowLabels.push({ rowLabel: "", spanField: undefined });
        continue;
      }
      const rawField = labelColumn >= 1 ? fields[labelColumn - 1] : undefined;
      const rawText = valueOf(rawField).trim();
      if (rawText !== "") {
        if (multiStub) {
          lastStub0Text = rawText;
          lastStub0Field = rawField;
        }
        resolvedRowLabels.push({ rowLabel: rawText, spanField: rawField });
      } else if (multiStub && lastStub0Text !== "") {
        const hasSecondary = stubCols.slice(1).some((sc) => valueOf(fields[sc - 1]).trim() !== "");
        if (hasSecondary) {
          resolvedRowLabels.push({ rowLabel: lastStub0Text, spanField: lastStub0Field });
        } else {
          resolvedRowLabels.push({ rowLabel: "", spanField: undefined });
        }
      } else {
        resolvedRowLabels.push({ rowLabel: "", spanField: undefined });
      }
    }

    const rowLabels = resolvedRowLabels.map((entry) => entry.rowLabel);
    const orientation = orientationOf(decider, rowLabels, headingText);
    const metricContext = tableMetricContext(decider.metrics, [...headingText, ...rowLabels]);

    for (let row = headerRow + 1; row <= block.rows; row += 1) {
      const fields = fieldsOfLine(index, block.header_line + row);
      const rowInfo = resolvedRowLabels[row - (headerRow + 1)];
      const rowLabel = rowInfo.rowLabel;
      const labelSpanField = rowInfo.spanField;
      for (let column = 1; column <= fields.length; column += 1) {
        seen += 1;
        if (column === labelColumn) {
          label += 1;
          continue;
        }
        const field = fields[column - 1];
        const printed = valueOf(field);
        if (printed.trim() === "") {
          empty += 1;
          continue;
        }
        const heading = headingText[column - 1] ?? "";
        const read =
          readCellValue(printed) ??
          (namesResourceMetric(decider.metrics, [heading, rowLabel], metricContext)
            ? readCellValue(printed, true)
            : null);
        if (read === null) {
          notNumeric += 1;
          continue;
        }
        const { value, spread } = read;

        const levels = heading === "" ? [] : headingLevels([heading]);
        const inRows = orientation === "systems_in_rows";
        const { fields: decided, undecided } = decideCell(decider, {
          metricLevels: inRows ? levels : rowLabel === "" ? [] : [rowLabel],
          metricReadFrom: inRows ? "column_header" : "row_label",
          metricContext,
          systemText: inRows ? rowLabel : heading,
          systemReadFrom: inRows ? "row_label" : "column_header",
          assessmentText: block.name,
          assessmentReadFrom: "sheet_name",
          printedValue: printed,
          headerPresent: inRows ? levels.length > 0 : rowLabel !== "",
          headerReason: "header_blank",
        });

        const reference = `${columnLabel(column)}${row}`;
        const headingField = headings[column - 1];
        candidates.push(
          buildCandidate({
            source_id: args.sourceId,
            layer_sha256: index.layer_sha256,
            normaliser: index.normaliser,
            route: "sheet_cell",
            grid_layer_sha256: null,
            anchor: { kind: "sheet", index: block.index, label: block.name, caption },
            position: { row, column, basis: "a1" },
            row_label: rowLabel,
            column_header: heading === "" ? [] : [heading],
            header_source: headerSource,
            header_rule: headerRule,
            fields: decided,
            printed_value: printed,
            numeric_value: value,
            uncertainty_printed: spread,
            span: spanAt(index, field.from, field.to),
            row_label_span:
              labelSpanField && labelSpanField.to > labelSpanField.from
                ? spanAt(index, labelSpanField.from, labelSpanField.to)
                : null,
            column_header_span: headingField && valueOf(headingField).trim() !== "" ? spanAt(index, headingField.from, headingField.to) : null,
            address: { kind: "sheet_cell", value: reference, raw: `cell ${reference}` },
            undecided,
          }),
        );
      }
    }
  }

  return {
    candidates,
    tally: {
      layer_sha256: index.layer_sha256,
      normaliser: index.normaliser,
      sanity: args.sanity,
      route: "sheet_cell",
      tables: blocks.length,
      cells_seen: seen,
      cells_header: header,
      cells_label: label,
      cells_empty: empty,
      cells_not_numeric: notNumeric,
      candidates: candidates.length,
    },
  };
}
