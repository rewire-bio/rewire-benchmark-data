/** Every table of a JATS or HTML source, read mechanically.
 *
 * A number in a table does not need a model to find it. The markup already says which cells are
 * header cells, which row a cell is in and which column, and `shared/archive/layers/grid` has
 * already turned that into a grid whose every cell names a half open code point range in the
 * text layer. So this pass walks cells, asks the shared numeric parser whether the cell prints a
 * number, and emits a candidate for each one that does, with the row label and the column
 * heading the markup itself wrote.
 *
 * Nothing is inferred except where the grid producer already put its one inference in a field
 * of its own. A table whose markup marks no header row carries `inferred_header`, which is
 * recorded as `header_source: "inferred"` with the rule's name, so a reader who declines
 * inferences has one word to filter on. A table that carries neither is read with no column
 * headings at all, and every candidate from it says so.
 *
 * What the pass refuses to do is as much the design as what it does. It does not join header
 * levels into a string the document never prints. It does not read a cell the markup wrote as
 * empty. It does not take a neighbouring cell when the one it asked for is absent. And it emits
 * no candidate without a span, because a value with no span is a value nobody can check.
 */
import { cellAt } from "../../archive/layers/grid/index";
import type { Grid, GridTable } from "../../archive/layers/grid/types";
import { readCellValue } from "./value";
import type { LayerIndex } from "../spans/offsets";
import type { Candidate, Tally } from "./candidate";
import { buildCandidate } from "./build";
import { decideCell, headingLevels, orientationOf, type Decider } from "./decide";
import { isNonResultCol, namesResourceMetric, resolveMetricHeading, tableMetricContext } from "./labels";
import { spanOfPoints } from "./points";

/** One layer's worth of counts, which is a row of the tally. */
export type LayerTally = Tally["layers"][number];

/** The header rows in force, and where they came from. */
function headersOf(table: GridTable): { rows: number; headers: string[][]; source: "markup" | "inferred" | "none"; rule: string | null } {
  if (table.header_rows > 0) return { rows: table.header_rows, headers: table.headers, source: "markup", rule: null };
  if (table.inferred_header)
    return { rows: table.inferred_header.rows, headers: table.inferred_header.headers, source: "inferred", rule: table.inferred_header.rule };
  return { rows: 0, headers: [], source: "none", rule: null };
}

/** The deepest header row that prints anything over a column, for the heading's own span. */
function headerRowFor(table: GridTable, headerRows: number, column: number): number | null {
  for (let row = headerRows - 1; row >= 0; row -= 1) {
    const cell = cellAt(table, row, column);
    if (cell && cell.start !== null && cell.text.trim() !== "") return row;
  }
  return null;
}

const PLACEHOLDER_CELL_TEXTS = new Set(["-", "—", "–", "NA", "N/A", "n/a", "nan", "NaN", "None", "none"]);

type CellAlignmentKind = "empty" | "num" | "placeholder" | "text";

function buildCellMap(table: GridTable): Map<string, GridTable["cells"][number]> {
  const map = new Map<string, GridTable["cells"][number]>();
  for (const c of table.cells) {
    const rs = c.row_span ?? 1;
    const cs = c.column_span ?? 1;
    for (let rr = c.row; rr < c.row + rs; rr += 1) {
      for (let cc = c.column; cc < c.column + cs; cc += 1) {
        const key = `${rr}\u0000${cc}`;
        if (!map.has(key)) map.set(key, c);
      }
    }
  }
  return map;
}

function cellAlignmentKind(cell: GridTable["cells"][number] | undefined): CellAlignmentKind {
  if (!cell || cell.start === null || cell.end === null) return "empty";
  const txt = cell.text.trim();
  if (txt === "") return "empty";
  if (readCellValue(txt) !== null) return "num";
  if (PLACEHOLDER_CELL_TEXTS.has(txt)) return "placeholder";
  return "text";
}

function misalignedBodyRows(
  table: GridTable,
  headerRows: number,
  cellMap: Map<string, GridTable["cells"][number]>,
  rawHeaders: string[][],
): Map<number, string> {
  const ncols = table.columns;
  const nrows = table.rows;
  const misaligned = new Map<number, string>();
  if (ncols <= 1 || nrows <= headerRows) return misaligned;

  const colLeaves: string[] = [];
  for (let c = 0; c < ncols; c += 1) {
    const lvls = c < rawHeaders.length ? headingLevels(rawHeaders[c]) : [];
    colLeaves.push(lvls[0] ?? "");
  }

  const originByRow = new Map<number, GridTable["cells"]>();
  for (const c of table.cells) {
    const held = originByRow.get(c.row);
    if (held) held.push(c);
    else originByRow.set(c.row, [c]);
  }

  const covByRow = new Map<number, number>();
  const isBannerOrHeader = new Map<number, boolean>();
  const kindsByRow = new Map<number, CellAlignmentKind[]>();
  const numRows: number[] = [];

  for (let r = headerRows; r < nrows; r += 1) {
    const orig = originByRow.get(r) ?? [];
    const allHeader = orig.length > 0 && orig.every((c) => c.header);
    const ks: CellAlignmentKind[] = [];
    let cov = 0;
    let hasNum = false;
    for (let c = 0; c < ncols; c += 1) {
      const cell = cellMap.get(`${r}\u0000${c}`);
      if (cell) cov += 1;
      const kind = cellAlignmentKind(cell);
      ks.push(kind);
      if (kind === "num") hasNum = true;
    }
    kindsByRow.set(r, ks);
    const maxCs = orig.reduce((mx, c) => Math.max(mx, c.column_span ?? 1), 0);
    const banner = orig.length === 1 && (maxCs >= ncols || !hasNum);
    isBannerOrHeader.set(r, allHeader || banner);
    covByRow.set(r, cov);
    if (!allHeader && !banner && cov > 0 && hasNum) numRows.push(r);
  }

  const bodyCovRows: number[] = [];
  for (let r = headerRows; r < nrows; r += 1) {
    if (!isBannerOrHeader.get(r) && (covByRow.get(r) ?? 0) > 0) bodyCovRows.push(r);
  }
  if (bodyCovRows.length >= 2) {
    const covCounts = new Map<number, number>();
    for (const r of bodyCovRows) {
      const cov = covByRow.get(r) ?? 0;
      covCounts.set(cov, (covCounts.get(cov) ?? 0) + 1);
    }
    const topCnt = Math.max(...covCounts.values());
    const tied = [...covCounts.entries()].filter(([, cnt]) => cnt === topCnt).map(([cov]) => cov);
    let expectedCov: number | null = null;
    if (tied.length === 1) expectedCov = tied[0];
    else if (tied.includes(ncols) && covCounts.size > 1) expectedCov = ncols;
    if (expectedCov !== null) {
      for (const r of bodyCovRows) {
        const cov = covByRow.get(r) ?? 0;
        // Never refuse a full-width row whose covered cell count matches the table grid width.
        if (cov !== expectedCov && cov < ncols) misaligned.set(r, "cell_count_mismatch");
      }
    }
  }

  const compNumRows = numRows.filter((r) => !misaligned.has(r));
  if (compNumRows.length >= 3) {
    for (const r of compNumRows) {
      const others = compNumRows.filter((o) => o !== r);
      const nNum = new Array<number>(ncols).fill(0);
      const nVal = new Array<number>(ncols).fill(0);
      const nText = new Array<number>(ncols).fill(0);
      const nEmpty = new Array<number>(ncols).fill(0);
      for (const o of others) {
        const oks = kindsByRow.get(o)!;
        for (let c = 0; c < ncols; c += 1) {
          if (oks[c] === "num") nNum[c] += 1;
          if (oks[c] === "num" || oks[c] === "placeholder") nVal[c] += 1;
          if (oks[c] === "text") nText[c] += 1;
          if (oks[c] === "empty") nEmpty[c] += 1;
        }
      }
      const minValRows = Math.max(2, Math.floor((others.length + 1) / 2));
      const valueCols: number[] = [];
      for (let c = 0; c < ncols; c += 1) {
        if (nNum[c] > nText[c] && nVal[c] >= minValRows) valueCols.push(c);
      }
      if (valueCols.length === 0) continue;
      const minVc = valueCols[0];
      const maxVc = valueCols[valueCols.length - 1];
      const ks = kindsByRow.get(r)!;

      const leftNumCols: number[] = [];
      for (let c = 0; c < minVc; c += 1) {
        if (ks[c] == "num" && nText[c] >= 1 && nText[c] > nNum[c] && (c === 0 || nText[c] >= 2 || nNum[c] === 0)) {
          leftNumCols.push(c);
        }
      }
      if (leftNumCols.length > 0) {
        const c0 = leftNumCols[0];
        const trailingEmpty = ks[maxVc] === "empty" && nVal[maxVc] > nEmpty[maxVc];
        const textInVal = valueCols.some(
          (vc) =>
            vc > c0 &&
            ks[vc] === "text" &&
            nText[vc] === 0 &&
            nVal[vc] > nEmpty[vc] &&
            nText.slice(vc + 1).some((cnt) => cnt > 0),
        );
        if (trailingEmpty || textInVal) {
          misaligned.set(r, "value_position_shifted_left");
          continue;
        }
      }

      const rightNumCols: number[] = [];
      for (let c = maxVc + 1; c < ncols; c += 1) {
        if (ks[c] === "num" && nNum[c] === 0) rightNumCols.push(c);
      }
      if (rightNumCols.length > 0) {
        const textInVal = valueCols.some((vc) => nVal[vc] > nEmpty[vc] && ks[vc] === "text" && nText[vc] === 0);
        const leadingEdgeHole = nVal[minVc] > nEmpty[minVc] && (ks[minVc] === "empty" || ks[minVc] === "text") && nText[minVc] === 0;
        const blankHdrOverflow = rightNumCols.some((c) => nText[c] === 0 && colLeaves[c] === "");
        const shiftW = Math.max(...rightNumCols) - maxVc;
        let rowVcCnt = 0;
        for (let c = minVc; c < ncols; c += 1) {
          if (ks[c] === "num" || ks[c] === "placeholder") rowVcCnt += 1;
        }
        const cntHist = new Map<number, number>();
        for (const o of others) {
          const oks = kindsByRow.get(o)!;
          let pvc = 0;
          for (let c = minVc; c < ncols; c += 1) {
            if (oks[c] === "num" || oks[c] === "placeholder") pvc += 1;
          }
          cntHist.set(pvc, (cntHist.get(pvc) ?? 0) + 1);
        }
        let modalPeerVc = 0;
        let bestHist = -1;
        for (const [k, cnt] of cntHist.entries()) {
          if (cnt > bestHist || (cnt === bestHist && k > modalPeerVc)) {
            bestHist = cnt;
            modalPeerVc = k;
          }
        }
        let edgeHoleRun = true;
        for (let c = minVc; c < Math.min(minVc + shiftW, ncols); c += 1) {
          if (!((ks[c] === "empty" || ks[c] === "text") && nText[c] === 0)) {
            edgeHoleRun = false;
            break;
          }
        }
        const headedShift =
          shiftW >= 1 &&
          nEmpty[minVc] === 0 &&
          edgeHoleRun &&
          rowVcCnt === modalPeerVc &&
          rightNumCols.some((c) => nText[c] === 0);
        if ((leadingEdgeHole || textInVal) && (textInVal || blankHdrOverflow || headedShift)) {
          misaligned.set(r, "value_position_shifted_right");
        }
      }
    }
  }
  return misaligned;
}

function tableStubColumns(
  table: GridTable,
  headerRows: number,
  rawHeaders: string[][],
  decider: Decider,
  colCandCounts: Map<number, number>,
  cellMap: Map<string, GridTable["cells"][number]>,
): number[] {
  const ncols = table.columns;
  if (ncols <= 0) return [];
  const nrows = table.rows;
  const headersLevels = rawHeaders.map((path) => headingLevels(path));
  const colContext = tableMetricContext(
    decider.metrics,
    headersLevels.slice(0, ncols).map((lvls) => lvls[0] ?? ""),
  );
  const stubCols: number[] = [0];
  for (let col = 1; col < ncols; col += 1) {
    const lvls = col < headersLevels.length ? headersLevels[col] : [];
    const leaf = lvls[0] ?? "";
    if (leaf !== "" && resolveMetricHeading(decider.metrics, leaf, colContext).decided !== null) {
      break;
    }
    const colCandRows = colCandCounts.get(col) ?? 0;
    const inCandCols = colCandRows > 0;
    if (inCandCols && leaf !== "") break;
    let bodyNonEmpty = 0;
    let bodyTextNonNum = 0;
    for (let r = headerRows; r < nrows; r += 1) {
      const val = (cellMap.get(`${r}\u0000${col}`)?.text ?? "").trim();
      if (val !== "") {
        bodyNonEmpty += 1;
        if (readCellValue(val) === null) bodyTextNonNum += 1;
      }
    }
    if (leaf !== "" && isNonResultCol(leaf)) {
      if (!inCandCols && bodyTextNonNum > 0) {
        stubCols.push(col);
        continue;
      }
      break;
    }
    if (inCandCols) {
      if (leaf === "" && bodyTextNonNum > colCandRows && bodyTextNonNum >= 2) {
        stubCols.push(col);
        continue;
      }
      break;
    }
    if (bodyNonEmpty > 0 || leaf !== "") stubCols.push(col);
    else break;
  }
  return stubCols;
}

/** Candidates from one grid layer, in table then row then column order. */
export function gridCandidates(args: {
  decider: Decider;
  sourceId: string;
  index: LayerIndex;
  grid: Grid;
  gridLayerSha256: string;
  sanity: string;
}): { candidates: Candidate[]; tally: LayerTally; misaligned_rows: Array<{ table_index: number; row: number; reason: string }> } {
  const { decider, index, grid } = args;
  const candidates: Candidate[] = [];
  const misaligned_rows: Array<{ table_index: number; row: number; reason: string }> = [];
  let seen = 0;
  let header = 0;
  let label = 0;
  let empty = 0;
  let notNumeric = 0;
  let misalignedCells = 0;

  for (const table of [...grid.tables].sort((a, b) => a.index - b.index)) {
    const { rows: headerRows, headers, source: headerSource, rule } = headersOf(table);
    const tableLabel = table.label?.text ?? "";
    const caption = table.caption?.text ?? "";
    // The column the row labels are read from. A table of one column has none: every cell in
    // it is a value or is not, and nothing labels it.
    const labelColumn = table.columns > 1 ? 0 : -1;
    const cellMap = buildCellMap(table);
    const misaligned = misalignedBodyRows(table, headerRows, cellMap, headers);
    for (const row of [...misaligned.keys()].sort((a, b) => a - b)) {
      misaligned_rows.push({ table_index: table.index, row, reason: misaligned.get(row)! });
    }

    const colCandCounts = new Map<number, number>();
    for (const c of table.cells) {
      if (c.header || c.row < headerRows || misaligned.has(c.row)) continue;
      if (c.column === labelColumn) continue;
      if (c.start === null || c.end === null) continue;
      if (readCellValue(c.text) === null) continue;
      colCandCounts.set(c.column, (colCandCounts.get(c.column) ?? 0) + 1);
    }

    const stubCols = tableStubColumns(table, headerRows, headers, decider, colCandCounts, cellMap);
    const rowPartsByRow = new Map<number, string[]>();
    const rowUnresolvedByRow = new Map<number, string>();
    if (labelColumn >= 0 && stubCols.length >= 2) {
      const ncols = table.columns;
      const originByRow = new Map<number, GridTable["cells"]>();
      for (const c of table.cells) {
        const held = originByRow.get(c.row);
        if (held) held.push(c);
        else originByRow.set(c.row, [c]);
      }
      const carry = new Array<string>(stubCols.length).fill("");
      // True for a label column whose group label may have been printed in a refused row.
      const carryRefused = new Array<boolean>(stubCols.length).fill(false);
      const rowNormKeys = new Map<number, { hasAny: boolean; key: string }>();
      for (let r = headerRows; r < table.rows; r += 1) {
        const orig = originByRow.get(r) ?? [];
        const allHeader = orig.length > 0 && orig.every((c) => c.header);
        const maxCs = orig.reduce((mx, c) => Math.max(mx, c.column_span ?? 1), 0);
        const banner = orig.length === 1 && (maxCs >= ncols || !orig.some((c) => readCellValue(c.text) !== null));
        if (allHeader || banner || misaligned.has(r)) {
          carry.fill("");
          carryRefused.fill(!(allHeader || banner));
          continue;
        }
        const parts: string[] = [];
        for (let idxSc = 0; idxSc < stubCols.length; idxSc += 1) {
          const cSc = cellMap.get(`${r}\u0000${stubCols[idxSc]}`);
          const rawTxt = cSc?.text ? cSc.text.trim() : "";
          if (rawTxt !== "") {
            carry[idxSc] = rawTxt;
            carryRefused[idxSc] = false;
            for (let j = idxSc + 1; j < stubCols.length; j += 1) {
              carry[j] = "";
              carryRefused[j] = false;
            }
          } else if (carryRefused[idxSc]) {
            rowUnresolvedByRow.set(r, "group_label_row_refused");
          }
          parts.push(carry[idxSc]);
        }
        rowPartsByRow.set(r, parts);
        const normParts = parts.map((p) => p.replace(/\s+/g, " ").trim().toLowerCase());
        const hasAny = normParts.some((p) => p !== "");
        rowNormKeys.set(r, { hasAny, key: normParts.join("\u0000") });
      }
      const normCounts = new Map<string, number>();
      for (const entry of rowNormKeys.values()) {
        if (entry.hasAny) normCounts.set(entry.key, (normCounts.get(entry.key) ?? 0) + 1);
      }
      for (const [r, entry] of rowNormKeys.entries()) {
        if (entry.hasAny && (normCounts.get(entry.key) ?? 0) >= 2 && !rowUnresolvedByRow.has(r)) {
          rowUnresolvedByRow.set(r, "duplicate_row_label");
        }
      }
    }

    const rowLabels: string[] = [];
    for (let row = headerRows; row < table.rows; row += 1) {
      if (misaligned.has(row)) continue;
      const cell = labelColumn >= 0 ? cellAt(table, row, labelColumn) : null;
      rowLabels.push(cell?.text.trim() ?? "");
    }
    const headingLeaves = headers.map((levels) => headingLevels(levels)[0] ?? "");
    const orientation = orientationOf(decider, rowLabels, headingLeaves);
    const metricContext = tableMetricContext(decider.metrics, [...headingLeaves, ...rowLabels]);

    for (const cell of [...table.cells].sort((a, b) => a.row - b.row || a.column - b.column)) {
      seen += 1;
      if (cell.header || cell.row < headerRows) {
        header += 1;
        continue;
      }
      if (cell.column === labelColumn) {
        label += 1;
        continue;
      }
      if (cell.start === null || cell.end === null) {
        empty += 1;
        continue;
      }
      if (misaligned.has(cell.row)) {
        misalignedCells += 1;
        continue;
      }
      // A cell the reader returns nothing for is a dash, an "N/A", a blank, an interval with
      // no point value, or words. batch.ts has the rule and it is the same one here: that is
      // not a result, and emitting it as zero or as a missing value would put a number in the
      // store the document does not hold.
      const path = headers[cell.column] ?? [];
      const levels = headingLevels(path);
      const rowLabel = labelColumn >= 0 ? cellAt(table, cell.row, labelColumn)?.text.trim() ?? "" : "";
      const read =
        readCellValue(cell.text) ??
        (namesResourceMetric(decider.metrics, [...levels, rowLabel], metricContext)
          ? readCellValue(cell.text, true)
          : null);
      if (read === null) {
        notNumeric += 1;
        continue;
      }
      const { value, spread } = read;

      const headerRow = headerRows > 0 ? headerRowFor(table, headerRows, cell.column) : null;
      const headerCell = headerRow === null ? null : cellAt(table, headerRow, cell.column);
      const labelCell = labelColumn >= 0 ? cellAt(table, cell.row, labelColumn) : null;
      const assessmentText = caption !== "" ? caption : tableLabel;

      const inRows = orientation === "systems_in_rows";
      const { fields, undecided } = decideCell(decider, {
        metricLevels: inRows ? levels : rowLabel === "" ? [] : [rowLabel],
        metricReadFrom: inRows ? "column_header" : "row_label",
        metricContext,
        systemText: inRows ? rowLabel : levels[0] ?? "",
        systemReadFrom: inRows ? "row_label" : "column_header",
        assessmentText,
        assessmentReadFrom: caption !== "" ? "caption" : "table_label",
        printedValue: cell.text,
        headerPresent: inRows ? levels.length > 0 : rowLabel !== "",
        headerReason: headerSource === "none" ? "no_header_marked" : "header_blank",
      });

      candidates.push(
        buildCandidate({
          source_id: args.sourceId,
          layer_sha256: index.layer_sha256,
          normaliser: index.normaliser,
          route: "grid_cell",
          grid_layer_sha256: args.gridLayerSha256,
          anchor: { kind: "table", index: table.index, label: tableLabel, caption },
          position: { row: cell.row, column: cell.column, basis: "grid" },
          row_label: rowLabel,
          row_label_parts: stubCols.length >= 2 ? (rowPartsByRow.get(cell.row) ?? []) : rowLabel.trim() !== "" ? [rowLabel] : [],
          row_label_unresolved: stubCols.length >= 2 ? (rowUnresolvedByRow.get(cell.row) ?? null) : null,
          column_header: path,
          header_source: headerSource,
          header_rule: rule,
          fields,
          printed_value: cell.text,
          numeric_value: value,
          uncertainty_printed: spread,
          span: spanOfPoints(index, cell.start, cell.end),
          row_label_span:
            labelCell && labelCell.start !== null && labelCell.end !== null ? spanOfPoints(index, labelCell.start, labelCell.end) : null,
          column_header_span:
            headerCell && headerCell.start !== null && headerCell.end !== null
              ? spanOfPoints(index, headerCell.start, headerCell.end)
              : null,
          address: null,
          undecided,
        }),
      );
    }
  }

  return {
    candidates,
    tally: {
      layer_sha256: index.layer_sha256,
      normaliser: index.normaliser,
      sanity: args.sanity,
      route: "grid_cell",
      tables: grid.tables.length,
      cells_seen: seen,
      cells_header: header,
      cells_label: label,
      cells_empty: empty,
      cells_not_numeric: notNumeric,
      cells_misaligned: misalignedCells,
      candidates: candidates.length,
    },
    misaligned_rows,
  };
}
