/** Reading the number out of one printed cell, and what to do with the text printed beside it.
 *
 * `parseCell` is the reader the hand-written extraction scripts have always used, and it is
 * strict in two ways that are right for a caller filling a standard deviation field and wrong
 * for this pass.
 *
 * It refuses a cell whose tail is not itself one number: `4.66 (3.77-5.77)`,
 * `0.52 (95% CI 0.48-0.56)`, `0.9715 (0.9714–0.9716)`. This pass does not have to read the
 * tail. It puts it in `uncertainty_printed` verbatim and decides nothing about it.
 *
 * It refuses a cell carrying a percent sign unless the caller already knows the column is a
 * percentage, so that nothing silently turns a percentage into a fraction. This pass converts
 * nothing either: the printed value keeps the sign, the number keeps the digits the document
 * prints, and `printedUnit` reads the sign as the unit.
 *
 * Measured against the store on 2026-11-19, before this file existed, both passes caught those
 * refusals and dropped the cell. 1,357 stored results sat on a cell the extractor had read and
 * dropped; reading the tail recovered 1,153 of them and reading the percent sign recovered a
 * further 96, leaving 108. maintenance/reports/extract-vs-store-2026-11-19.md has the run.
 *
 * So the rule here is: try `parseCell`; where it refuses, try again knowing the cell prints a
 * percent sign; where it still refuses, accept a cell that is one number followed by one
 * bracketed or `±` tail and read the head through the same reader. Nothing is interpreted. A
 * cell that is not one of those shapes is still refused, which keeps `[0.011, 0.031]`,
 * `≤ 0.070`, `12.69 Å` and a sentence out: none of those prints a point value this pass can
 * read without deciding what the document means.
 */
import { parseCell } from "../../../scripts/omics/extract/tables";

/** One number and one tail: `4.66 (3.77-5.77)`, `0.82 ± 0.01`, `12 (95% CI 10-14)`.
 *
 * The head may not itself contain a bracket or a `±`, so a cell printing two brackets is not
 * this shape and is refused. */
const HEAD_AND_TAIL = /^([^(\[±]+?)\s*(?:±\s*(.+)|\((.+)\))$/;

export interface CellValue {
  /** The head as a decimal string, on the scale the document prints it. */
  value: string;
  /** The text printed beside it, verbatim, or null where the cell prints only the number. */
  spread: string | null;
}

interface Parsed {
  value: string | null;
  sd: string | null;
}

const DURATION_CELL_UNITS: [RegExp, string][] = [
  [/^\d+\s*h\s+\d+\s*m$/i, "minute"],
  [/^\d+:\d{2}:\d{2}$/, "second"],
  [/^[+-]?\d[\d,\s.]*\s*(?:(?:GPU|CPU)\s+)?ms$/i, "millisecond"],
  [/^[+-]?\d[\d,\s.]*\s*(?:(?:GPU|CPU)\s+)?(?:sec(?:onds?)?|s)$/i, "second"],
  [/^[+-]?\d[\d,\s.]*\s*(?:(?:GPU|CPU)\s+)?(?:minutes?|min)$/i, "minute"],
  [/^[+-]?\d[\d,\s.]*\s*(?:(?:GPU|CPU)\s+)?(?:hours?|hrs?|h)$/i, "hour"],
];

const RESOURCE_SUFFIX_STRIP =
  /^(?:([+-]?\d[\d,\s.]*(?:\.\d+)?)\s*(?:MB|MiB|GB|GiB)|([+-]?\d[\d,\s.]*(?:\.\d+)?)\s+days?|([+-]?\d[\d,\s.]*(?:\.\d+)?)\s*(?:USD|\$)|\$\s*([+-]?\d[\d,\s.]*(?:\.\d+)?)|([+-]?\d[\d,\s.]*(?:\.\d+)?)\s*(?:W|watts?))$/;
const THROUGHPUT_SUFFIX_STRIP =
  /^([+-]?\d[\d,\s.]*(?:\.\d+)?)\s*(?:reads?|samples?|items?|seqs?|sequences?|cells?|tokens?|queries?|designs?|clusters?)\s*\/\s*(?:s(?:ec(?:onds?)?)?|h(?:ours?|r)?|GPU-?hours?)$/i;

/** Try explicit duration or resource unit spellings only after plain `parseCell` refuses, keeping
 * case sensitivity where bare letters (`M`, `S`, `H`, `d`, `Mb`) collide with sequence/parameter tokens. */
function tryResourceUnit(text: string): Parsed | null {
  const s = text.replace(/\s+/g, " ").trim();
  for (const [pat, unit] of DURATION_CELL_UNITS) {
    if (!pat.test(s)) continue;
    // Reject bare uppercase `S`/`H` (`16S`, `2H`) while allowing case-insensitive full unit names.
    if (unit === "second" && /S$/.test(s) && !/(?:secs?|seconds?)$/i.test(s)) return null;
    if (unit === "hour" && /H$/.test(s) && !/(?:hrs?|hours?)$/i.test(s)) return null;
    try {
      return parseCell(s, { unit });
    } catch {
      return null;
    }
  }
  const match = RESOURCE_SUFFIX_STRIP.exec(s);
  const throughputMatch = match ? null : THROUGHPUT_SUFFIX_STRIP.exec(s);
  const bare = (
    match
      ? (match[1] ?? match[2] ?? match[3] ?? match[4] ?? match[5] ?? "")
      : (throughputMatch?.[1] ?? "")
  ).trim();
  if (!bare) return null;
  try {
    return parseCell(bare);
  } catch {
    return null;
  }
}

/** `parseCell`, with its refusal returned rather than thrown, and a second attempt that tells
 * it the cell prints a percent sign or, under a resource metric, an explicit unit. It never multiplies or divides
 * percentages, and only normalises compound clock/hour-minute durations via `parseCell`. */
function read(text: string, resourceUnits: boolean): Parsed | null {
  try {
    return parseCell(text);
  } catch {
    if (/%\s*$/.test(text.trim())) {
      try {
        return parseCell(text, { unit: "percent" });
      } catch {
        return null;
      }
    }
    return resourceUnits ? tryResourceUnit(text) : null;
  }
}

/** The number a cell prints and the text beside it, or null where the cell prints no number.
 *
 * Null covers four different facts and the caller counts them as one, `cells_not_numeric`: a
 * dash or an `N/A`, which `parseCell` reads as not reported; a cell printing an interval or a
 * bound and no point value; a cell printing a number with a unit this pass has no rule for;
 * and a cell printing words.
 *
 * A unit suffix such as `45 min`, `16 GB` or `$ 120` is read only with `resourceUnits`, which the
 * caller sets where the cell sits under a resource metric. Under any other metric the suffix is
 * not a unit this reader can stand behind, and the cell is refused. */
export function readCellValue(printed: string, resourceUnits = false): CellValue | null {
  const whole = read(printed, resourceUnits);
  if (whole) return whole.value === null ? null : { value: whole.value, spread: whole.sd };
  const match = HEAD_AND_TAIL.exec(printed.replace(/\s+/g, " ").trim());
  if (!match) return null;
  const head = read(match[1].trim(), resourceUnits);
  if (!head || head.value === null) return null;
  const tail = (match[2] ?? match[3] ?? "").trim();
  return { value: head.value, spread: tail === "" ? null : tail };
}
