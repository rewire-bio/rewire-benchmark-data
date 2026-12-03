import { oneLine, text, type Check, type CheckInput, type Finding, type Rec } from "./finding";

const CI_BRACKET_RE = /[\(\[]\s*([-+]?\d+(?:\.\d+)?)\s*(?:,|to|and|\.\.|[-–—])\s*([-+]?\d+(?:\.\d+)?)\s*[\)\]]/i;
const AT_K_RE = /(?:at|@)(\d+)\b/;
const TOPK_RE = /(?:^|[-_])(?:top|hit-rate|hits|recall|precision|acc)(?:[-_]?(?:at)?)?[-_]?(\d+)(?:$|[-_])/i;
const DIFF_TOKENS = ["difference", "delta", "change", "improvement", "gain", "drop", "shift"];
const TOPK_TOKENS = ["hit-rate", "recall", "top-", "accuracy", "mces"];
const UNIT_BOUNDED_METRICS = new Set(["auroc", "auprc", "tanimoto-similarity"]);

function parseNumeric(raw: unknown): number | null {
  if (typeof raw === "number" && Number.isFinite(raw)) return raw;
  if (typeof raw === "string" && raw.trim() !== "") {
    const n = Number(raw);
    if (Number.isFinite(n)) return n;
  }
  return null;
}

function parseCi(result: Rec): [number, number] | null {
  const unc = result.attributes?.uncertainty;
  const list = Array.isArray(unc) ? unc : unc ? [unc] : [];
  for (const u of list) {
    if (u && typeof u === "object") {
      const obj = u as Record<string, unknown>;
      if (obj.type === "confidence_interval" || obj.type === "credible_interval") {
        const lo = parseNumeric(obj.lower);
        const hi = parseNumeric(obj.upper);
        if (lo !== null && hi !== null) return [lo, hi];
      }
    }
  }
  const printed = text(result, "printed_value") ?? "";
  if ((printed.includes("(") || printed.includes("[")) && !printed.toLowerCase().includes("n=")) {
    const m = printed.match(CI_BRACKET_RE);
    if (m) {
      const lo = Number(m[1]);
      const hi = Number(m[2]);
      if (Number.isFinite(lo) && Number.isFinite(hi)) return [lo, hi];
    }
  }
  return null;
}

export const ciAndTopkSanity: Check = {
  id: "C14",
  title: "Confidence interval, top-k monotonicity and domain bounds",
  rules: ["point-outside-ci", "topk-monotonicity", "domain-bounds"],
  run(input: CheckInput): Finding[] {
    const findings: Finding[] = [];
    const evalMap = new Map<string, Rec>();
    for (const r of input.records) {
      if (r.kind === "evaluation") evalMap.set(r.id, r);
    }
    const topkGroups = new Map<string, Array<{ k: number; val: number; id: string; metric: string; dir: string }>>();

    for (const res of input.results) {
      if (res.status !== "source_checked" && res.status !== "reproduced") continue;
      const val = parseNumeric(res.attributes?.numeric_value);
      if (val === null) continue;
      const metric = text(res, "metric") ?? "";
      const unit = text(res, "unit") ?? "";
      const direction = text(res, "metric_direction") ?? "";
      const printed = text(res, "printed_value") ?? "";

      const ci = parseCi(res);
      if (ci) {
        let [lo, hi] = ci;
        if (unit === "percent" && hi <= 1.0 && val > 1.0) {
          lo *= 100.0;
          hi *= 100.0;
        }
        if (lo > hi + 1e-4 || val < lo - 1e-4 || val > hi + 1e-4) {
          findings.push({
            check: "C14",
            rule: "point-outside-ci",
            severity: "report",
            subject: res.id,
            detail: oneLine(`value ${val} is outside uncertainty interval [${lo}, ${hi}] (printed "${printed}")`),
          });
        }
      }

      const isDiffMetric = DIFF_TOKENS.some((t) => metric.includes(t));
      if (!isDiffMetric) {
        if (unit === "percent" && (val < -1e-6 || val > 100.0 + 1e-6)) {
          findings.push({
            check: "C14",
            rule: "domain-bounds",
            severity: "report",
            subject: res.id,
            detail: `metric=${metric} unit=percent has out-of-range value ${val}`,
          });
        } else if (UNIT_BOUNDED_METRICS.has(metric) && (val < -1e-6 || val > 1.0 + 1e-6)) {
          if (unit !== "percent" || val > 100.0 + 1e-6) {
            findings.push({
              check: "C14",
              rule: "domain-bounds",
              severity: "report",
              subject: res.id,
              detail: `metric=${metric} unit=${unit || "none"} has out-of-range value ${val}`,
            });
          }
        }
      }

      const km = metric.match(AT_K_RE) ?? metric.match(TOPK_RE);
      if (km && TOPK_TOKENS.some((t) => metric.includes(t))) {
        const k = Number(km[1]);
        const evalId = res.links?.find((l) => l.relation === "evaluation")?.target_id ?? "";
        const ev = evalMap.get(evalId);
        const sysId = ev?.links?.find((l) => l.relation === "system")?.target_id ?? evalId;
        const assId = ev?.links?.find((l) => l.relation === "assessment")?.target_id ?? "";
        const dataId = ev?.links?.find((l) => l.relation === "data")?.target_id ?? assId;
        const qual = (text(res, "metric_qualifier") ?? "").trim().toLowerCase();
        const cond = res.attributes?.scoring_conditions ? JSON.stringify(res.attributes.scoring_conditions) : "";
        const assStem = assId.replace(/-(?:top|at)-\d+.*$/, "").replace(/-\d+$/, "");
        const studyKey = (res.source_ids ?? []).slice().sort().join("+") || "none";
        const baseMetric = metric.replace(/[-_]?(?:at[-_]?)?\d+/g, "");
        const defaultDir = input.metrics.get(metric)?.defaultDirection ?? null;
        const effDir = (direction === "higher" || direction === "lower")
          ? direction
          : (defaultDir ?? (metric.includes("mces") || metric.includes("error") || metric.includes("loss") ? "lower" : "higher"));
        const gk = `${studyKey}|${sysId}|${dataId}|${assStem}|${baseMetric}|${qual}|${cond}|${effDir}`;
        const list = topkGroups.get(gk) ?? [];
        list.push({ k, val, id: res.id, metric, dir: effDir });
        topkGroups.set(gk, list);
      }
    }

    for (const [gk, items] of topkGroups) {
      if (items.length < 2) continue;
      const sorted = [...items].sort((a, b) => a.k - b.k);
      for (let i = 0; i < sorted.length - 1; i += 1) {
        const a = sorted[i];
        const b = sorted[i + 1];
        if (b.k <= a.k) continue;
        const bad = a.dir === "lower" ? b.val > a.val + 0.05 : a.val > b.val + 0.05;
        if (bad) {
          findings.push({
            check: "C14",
            rule: "topk-monotonicity",
            severity: "report",
            subject: `${a.id} vs ${b.id}`,
            detail: `${a.metric}=${a.val} vs ${b.metric}=${b.val} (direction=${a.dir}, group=${gk})`,
          });
        }
      }
    }
    return findings;
  },
};
