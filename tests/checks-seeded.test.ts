import { describe, expect, it } from "vitest";
import type { CheckInput, Rec } from "../scripts/omics/checks/finding";
import { printedVsNumeric } from "../scripts/omics/checks/printed_vs_numeric";
import { directionDefault } from "../scripts/omics/checks/direction_default";
import { normaliseOrRefuse } from "../scripts/omics/checks/normalise_or_refuse";
import { ciAndTopkSanity } from "../scripts/omics/checks/ci_and_topk_sanity";

/** Faults the store does not hold today, seeded one record at a time: each check must still
 * report them the day a record carries one. */
const result = (id: string, attributes: Record<string, unknown>): Rec => ({
  id, kind: "result", status: "source_checked", source_ids: [], links: [{ relation: "evaluation", target_id: "e1" }], attributes,
});
const input = (results: Rec[], extra: Partial<CheckInput> = {}) => ({ results, records: results, metrics: new Map(), ...extra }) as CheckInput;
const rules = (findings: { subject: string; rule: string }[]) => Object.fromEntries(findings.map((finding) => [finding.subject, finding.rule]));

describe("printed value against numeric value", () => {
  it("reports a numeric value that is no number, a printed dash beside a number, and an unexplained rounding", () => {
    const findings = printedVsNumeric.run(input([
      result("not-a-number", { printed_value: "0.9", numeric_value: "about 0.9", unit: "unitless" }),
      result("dash", { printed_value: "-", numeric_value: "0.9" }),
      result("rounded", { printed_value: "0.90", numeric_value: "0.899", unit: "unitless" }),
      result("rounded-with-basis", { printed_value: "0.90", numeric_value: "0.899", unit: "unitless", printed_value_basis: "source data file" }),
    ]));
    expect(rules(findings)).toEqual({ "not-a-number": "numeric-not-a-number", dash: "unparseable-printed", rounded: "printed-is-rounded" });
    expect(findings.find((finding) => finding.subject === "dash")!.detail).toContain("as not reported, but numeric_value is 0.9");
    expect(findings.find((finding) => finding.subject === "not-a-number")!.detail).toContain('numeric_value "about 0.9" is not a finite number');
  });
});

describe("direction against the metric default", () => {
  it("reports a metric the vocabulary does not hold", () => {
    const findings = directionDefault.run(input([result("unknown-metric", { metric: "no-such-metric", metric_direction: "higher" })]));
    expect(findings).toEqual([expect.objectContaining({ rule: "metric-not-a-concept", subject: "unknown-metric", detail: "metric no-such-metric is not a concept in data/vocab/metric.ttl" })]);
  });
});

describe("normalise or refuse", () => {
  it("names the attributes a record written in an older shape would have rewritten", () => {
    const older = result("older-shape", { denominator: null, metric: "auroc" });
    const evaluation: Rec = { id: "e1", kind: "evaluation", status: "source_checked", source_ids: [], links: [], attributes: {} };
    const findings = normaliseOrRefuse.run(input([older], { records: [evaluation, older] }));
    expect(findings).toHaveLength(1);
    expect(findings[0]).toMatchObject({ rule: "would-be-rewritten", subject: "older-shape" });
    expect(findings[0].detail).toMatch(/^normalizeAttributes would rewrite .*denominator/);
  });
});

describe("confidence interval sanity", () => {
  it("reads an interval printed as a fraction beside a percent value on the percent scale", () => {
    const interval = [{ type: "confidence_interval", lower: "0.80", upper: "0.90" }];
    const findings = ciAndTopkSanity.run(input([
      result("inside", { metric: "accuracy", unit: "percent", numeric_value: "85", printed_value: "85", uncertainty: interval }),
      result("outside", { metric: "accuracy", unit: "percent", numeric_value: "95", printed_value: "95", uncertainty: interval }),
    ]));
    expect(findings.filter((finding) => finding.rule === "point-outside-ci").map((finding) => finding.subject)).toEqual(["outside"]);
  });
});
