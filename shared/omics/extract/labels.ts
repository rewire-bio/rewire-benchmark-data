/** Printed labels to concept keys and record ids, by exact match and nothing else.
 *
 * A column headed "AUROC" names the metric concept `auroc`, and a pass that reads it as such
 * has decided nothing: the vocabulary already carries "AUROC" as an alternative label of that
 * concept, and the match is a lookup. A column headed "Performance" names no concept, and a
 * pass that picks one has invented a fact. So the rule here is one match or none: zero
 * candidates and two candidates are both left undecided, with the printed text carried through
 * as the evidence a later stage would read.
 *
 * Matching is `normaliseLabel` from `shared/omics/spans/table.ts`, which is what the span
 * resolvers compare labels with. Using a second normalisation here would mean a heading that
 * resolves a span and a heading that names a metric are compared by different rules.
 *
 * No fuzzy matching, no stemming, no prefix rule. Every one of those turns a miss into a wrong
 * answer at some rate, and nothing downstream could tell which. The measured cost is that the
 * pass decides fewer fields, which is reported rather than hidden.
 */
import fs from "node:fs";
import path from "node:path";
import { Parser } from "n3";
import { normaliseLabel } from "../spans/table";

const SKOS = "http://www.w3.org/2004/02/skos/core#";

/** A normalised printed label to the keys or ids that carry it. */
export type LabelIndex = Map<string, string[]>;

const add = (index: LabelIndex, label: string, value: string) => {
  const key = normaliseLabel(label);
  if (key === "") return;
  const held = index.get(key);
  if (!held) index.set(key, [value]);
  else if (!held.includes(value)) held.push(value);
};

/**
 * Every preferred and alternative label of one SKOS scheme, pointing at the concept key.
 *
 * `loadSchemes` in `scripts/omics/vocab.ts` keeps only the preferred label, because validation
 * only needs to know a key exists. Matching a printed heading needs the alternatives: the
 * metric scheme carries "ACC", "ACC (%)" and "overall_accuracy" on `accuracy`, and those are
 * what a table actually prints.
 */
export function conceptLabels(scheme: string, root = "."): LabelIndex {
  const file = path.join(root, "data", "vocab", `${scheme}.ttl`);
  const index: LabelIndex = new Map();
  if (!fs.existsSync(file)) return index;
  const base = `https://benchmarks.rewire.it/vocab/${scheme}/`;
  for (const quad of new Parser({ format: "Turtle" }).parse(fs.readFileSync(file, "utf8"))) {
    if (quad.predicate.value !== `${SKOS}prefLabel` && quad.predicate.value !== `${SKOS}altLabel`) continue;
    if (!quad.subject.value.startsWith(base)) continue;
    const key = quad.subject.value.slice(base.length);
    if (key === "") continue;
    add(index, quad.object.value, key);
  }
  return index;
}

/** A record the name index points at. */
export interface NamedRecord {
  id: string;
  kind: string;
  name?: string;
  attributes?: Record<string, unknown>;
}

/**
 * Store record names and reported names, pointing at the record id.
 *
 * `reported_name` is in here because it is the field the extraction skill puts a tool's printed
 * name in, which makes it the one field written to be matched against a table row. A record
 * whose name and reported name differ is reachable by both.
 */
export function recordNames(records: NamedRecord[]): LabelIndex {
  const index: LabelIndex = new Map();
  for (const record of records) {
    if (record.name) add(index, record.name, record.id);
    const reported = record.attributes?.reported_name;
    if (typeof reported === "string") add(index, reported, record.id);
  }
  return index;
}

/** The one value a printed label names, or null where it names none or several. */
export function lookup(index: LabelIndex, printed: string): { decided: string | null; matches: number } {
  const held = index.get(normaliseLabel(printed)) ?? [];
  return { decided: held.length === 1 ? held[0] : null, matches: held.length };
}

const COMPOUND_METRIC_PREFIX_STOPWORDS = new Set([
  "rank",
  "delta",
  "diff",
  "difference",
  "change",
  "rel",
  "relative",
  "pct",
  "percent",
  "std",
  "sd",
  "se",
  "sem",
  "var",
  "variance",
  "iqr",
  "min",
  "max",
  "ci",
  "p",
  "pval",
  "q",
  "qval",
  "fdr",
  "log",
  "abs",
  "adj",
  "adjusted",
  "weighted",
  "macro",
  "micro",
  "norm",
  "normalised",
  "normalized",
  "raw",
  "scaled",
  "unweighted",
]);

/** Look up a metric heading, resolving an exact concept key when labels collide. */
export function lookupMetricKey(index: LabelIndex, printed: string): { decided: string | null; matches: number } {
  const norm = normaliseLabel(printed);
  if (norm === "") return { decided: null, matches: 0 };
  const held = index.get(norm) ?? [];
  if (held.length === 1) return { decided: held[0], matches: 1 };
  if (held.length > 1) {
    const exactId = held.filter((cid) => cid === norm || cid.replace(/-/g, " ") === norm);
    if (exactId.length === 1) return { decided: exactId[0], matches: 1 };
    return { decided: null, matches: held.length };
  }
  return { decided: null, matches: 0 };
}

const PERCENT_BRACKET_RE = /[\(\[]\s*%\s*[\)\]]\s*[*\u2020\u2021]*/g;
const RESOURCE_UNIT_BRACKET_RE =
  /(?:\[\s*%\s*\]|[\(\[]\s*(?:(?:gpu|cpu|tpu|wall[-\s]?clock|core)[-\s]+)?(?:ms|msecs?|milliseconds?|s|secs?|seconds?|min|mins?|minutes?|h|hrs?|hours?|d|days?|mb|mib|megabytes?|gb|gib|gigabytes?|watts?|w|usd|\$|(?:reads?|samples?|items?|seqs?|sequences?|designs?|clusters?)\s*(?:\/|per)\s*(?:s(?:ec(?:onds?)?)?|(?:gpu|tpu)?[-\s]*hours?|h|hr|j|joule)|per\s+(?:s|sec|second|hour|(?:gpu|tpu)[-\s]*hour)|%)\s*[\)\]]\s*[*\u2020\u2021]*)/gi;
const METRIC_GRANULARITY_SUFFIX_RE =
  /,\s*(?:hit|sample|patient|site|residue|variant|gene|protein|read|cell)\s+level\s*$/i;
const ABBR_PROSE_NOTE_RE = /^([A-Z][A-Z0-9+-]{1,7})\s*\(([^()]+)\)\s*$/;
const VARIANT_MODIFIER_WORDS = new Set([
  "macro",
  "micro",
  "weighted",
  "balanced",
  "adjusted",
  "normalized",
  "normalised",
  "mean",
  "median",
  "top",
]);

interface MetricHeadingRulesData {
  scib_context_metrics: string[];
  ambiguous_headings: string[];
  resource_metrics: string[];
}

const METRIC_HEADING_RULES: MetricHeadingRulesData = JSON.parse(
  fs.readFileSync(new URL("./metric-heading-rules.json", import.meta.url), "utf8"),
);

/** Metrics that disambiguate bare "PCR" in a table as scIB batch PCR rather than diagnostic PCR. */
export const SCIB_CONTEXT_METRICS = new Set(METRIC_HEADING_RULES.scib_context_metrics);

/** Bare headings that are ambiguous unless disambiguated by parent headers, sibling columns, or caption. */
export const AMBIGUOUS_METRIC_HEADINGS = new Set(METRIC_HEADING_RULES.ambiguous_headings);

/** Metrics whose value is a quantity of time, memory, throughput, energy, power or money. */
export const RESOURCE_METRICS = new Set(METRIC_HEADING_RULES.resource_metrics);

const BATCH_QUALIFIER_RE = /\b(?:batch|batch[- ]correction|batch[- ]mixing|batch[- ]effect)\b/i;
const LABEL_QUALIFIER_RE = /\b(?:cell[- ]type|label|labels|bio[- ]conservation|biological[- ]conservation|biological[- ]preservation|bio)\b/i;

/** Disambiguate a multi-level heading whose leaf or parent is bare "ASW" or "Batch integration". */
export function disambiguateHeadingLevels(levels: readonly string[]): { printed: string; decided: string } | null {
  const norms = levels.map((lvl) => normaliseLabel(lvl));
  const aswIdx = norms.indexOf("asw");
  if (aswIdx >= 0) {
    const other = levels.filter((_, i) => i !== aswIdx).join(" ");
    const hasBatch = BATCH_QUALIFIER_RE.test(other);
    const hasLabel = LABEL_QUALIFIER_RE.test(other);
    if (hasBatch && !hasLabel) return { printed: levels[aswIdx], decided: "scib-asw-batch" };
    if (hasLabel && !hasBatch) return { printed: levels[aswIdx], decided: "scib-asw-label" };
  }
  const biIdx = norms.indexOf("batch integration");
  if (biIdx >= 0 && aswIdx >= 0) {
    return { printed: levels[biIdx], decided: "scib-asw-batch" };
  }
  return null;
}

function hasScibContext(contextMetrics?: ReadonlySet<string>): boolean {
  if (!contextMetrics || contextMetrics.size === 0) return false;
  for (const m of contextMetrics) {
    if (SCIB_CONTEXT_METRICS.has(m)) return true;
  }
  return false;
}

interface StubRulesData {
  non_result_col_exact: string[];
  non_result_col_patterns: string[];
  non_result_row_exact: string[];
  non_result_row_pattern: string;
  non_result_row_squashed: string[];
  section_banner: { max_chars: number; max_words: number; footnote_marks: string; note_prefix_pattern: string };
}

const STUB_RULES: StubRulesData = JSON.parse(
  fs.readFileSync(new URL("./stub-rules.json", import.meta.url), "utf8"),
);

const NON_RESULT_COL_EXACT = new Set(STUB_RULES.non_result_col_exact);
const NON_RESULT_COL_PATTERNS = STUB_RULES.non_result_col_patterns.map((pat) => new RegExp(pat));

const NON_RESULT_ROW_EXACT = new Set(STUB_RULES.non_result_row_exact);
const NON_RESULT_ROW_PATTERN = new RegExp(STUB_RULES.non_result_row_pattern);
const NON_RESULT_ROW_SQUASHED = new Set(STUB_RULES.non_result_row_squashed);
export const SECTION_BANNER_RULES = STUB_RULES.section_banner;
export const SECTION_NOTE_PREFIX = new RegExp(STUB_RULES.section_banner.note_prefix_pattern, "i");

/** Return true if a row label names an aggregate, a difference or a statistic rather than a result row. */
export function isNonResultRow(label: string): boolean {
  const norm = label
    .replace(/[*\u2020\u2021\u00a7\u00b6]+/g, "")
    .replace(/\s+/g, " ")
    .trim()
    .toLowerCase();
  if (norm === "") return false;
  if (NON_RESULT_ROW_EXACT.has(norm)) return true;
  if (NON_RESULT_ROW_PATTERN.test(norm)) return true;
  return NON_RESULT_ROW_SQUASHED.has((label.toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? []).join(""));
}

/** Return true if a column heading names a count or hyperparameter column rather than a result metric. */
export function isNonResultCol(label: string): boolean {
  const cleaned = label.replace(/[*\u2020\u2021\u00a7\u00b6]+/g, "");
  const norm = cleaned.replace(/\s+/g, " ").trim().toLowerCase();
  if (norm === "") return false;
  if (NON_RESULT_COL_EXACT.has(norm)) return true;
  return NON_RESULT_COL_PATTERNS.some((pat) => pat.test(norm));
}

/** Collect unambiguous metric concepts present across a table's axis labels. */
export function tableMetricContext(index: LabelIndex, labels: readonly string[]): Set<string> {
  const found = new Set<string>();
  for (const label of labels) {
    if (label.trim() === "") continue;
    const { decided } = resolveMetricHeading(index, label);
    if (decided !== null) found.add(decided);
  }
  return found;
}

/** Whether any of a cell's column heading levels or its row label names a resource metric. */
export function namesResourceMetric(
  index: LabelIndex,
  labels: readonly string[],
  contextMetrics?: ReadonlySet<string>,
): boolean {
  for (const label of labels) {
    if (label.trim() === "") continue;
    const { decided } = resolveMetricHeading(index, label, contextMetrics);
    if (decided !== null && RESOURCE_METRICS.has(decided)) return true;
  }
  return false;
}

/** Resolve a metric heading, `<DATASET>_<metric>`, unit-bracketed, or `<ABBR> (<note>)` heading. */
export function resolveMetricHeading(
  index: LabelIndex,
  printed: string,
  contextMetrics?: ReadonlySet<string>,
): { decided: string | null; matches: number; condition: string | null } {
  const exact = lookupMetricKey(index, printed);
  if (exact.decided !== null || exact.matches > 1) return { ...exact, condition: null };
  if (AMBIGUOUS_METRIC_HEADINGS.has(normaliseLabel(printed))) {
    return { decided: null, matches: 2, condition: null };
  }
  if (normaliseLabel(printed) === "pcr" && hasScibContext(contextMetrics)) {
    return { decided: "scib-pcr-batch", matches: 1, condition: null };
  }
  const trimmed = printed.trim();
  const sep = trimmed.indexOf("_");
  if (sep > 0) {
    const prefix = trimmed.slice(0, sep).trim();
    const rest = trimmed.slice(sep + 1).trim();
    if (
      prefix !== "" &&
      !/\s/.test(prefix) &&
      !COMPOUND_METRIC_PREFIX_STOPWORDS.has(prefix.toLowerCase()) &&
      /[A-Z0-9]/.test(prefix) &&
      rest.length >= 2 &&
      !/^\d+$/.test(rest)
    ) {
      const sub = lookupMetricKey(index, rest);
      if (sub.decided !== null) return { decided: sub.decided, matches: 1, condition: prefix };
    }
  }
  // A unit bracket is dropped from the heading only where what remains is a resource metric;
  // under any other metric `(S)`, `(W)` or `(min)` is a subset or aggregation mark.
  const bracketRules: [RegExp, boolean][] = [
    [PERCENT_BRACKET_RE, false],
    [RESOURCE_UNIT_BRACKET_RE, true],
  ];
  for (const [bracketRe, resourceOnly] of bracketRules) {
    const strippedUnit = trimmed
      .replace(bracketRe, " ")
      .replace(METRIC_GRANULARITY_SUFFIX_RE, "")
      .replace(/\s+/g, " ")
      .trim();
    if (strippedUnit !== "" && strippedUnit !== trimmed) {
      const sub = lookupMetricKey(index, strippedUnit);
      if (sub.decided !== null && (!resourceOnly || RESOURCE_METRICS.has(sub.decided))) {
        return { decided: sub.decided, matches: 1, condition: null };
      }
    }
  }
  const abbrMatch = ABBR_PROSE_NOTE_RE.exec(trimmed);
  if (abbrMatch) {
    const abbr = abbrMatch[1];
    const words = (abbrMatch[2].toLowerCase().match(/[a-z]+/g) ?? []);
    if (words.length >= 4 && !words.some((w) => VARIANT_MODIFIER_WORDS.has(w))) {
      const sub = lookupMetricKey(index, abbr);
      if (sub.decided !== null) return { decided: sub.decided, matches: 1, condition: null };
    }
  }
  return { decided: null, matches: 0, condition: null };
}

/**
 * The unit the cell itself prints, where it prints one.
 *
 * Only the percent sign, and only on the value or on the heading it sits under. Everything else
 * a table might print as a unit is a convention question that ADR 0002's own open-question
 * section leaves to a person: percent against fraction against unitless on a proportion metric
 * is 25 of the 36 contested metric concepts. So this reads the one mark whose meaning is not in
 * dispute and leaves the rest undecided.
 */
export function printedUnit(value: string, heading: string): string | null {
  if (/%/.test(value)) return "percent";
  if (/^\s*%\s+\p{L}|[\(\[]\s*%\s*[\)\]]|\bin\s*%(?![A-Za-z])|%\s*[\)\]]/u.test(heading)) return "percent";
  return null;
}
