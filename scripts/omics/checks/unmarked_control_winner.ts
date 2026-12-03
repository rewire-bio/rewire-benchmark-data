import { text, type Check, type CheckInput, type Finding } from "./finding";

const CONTROL_PHRASE_RE = /\b(oracle|ground[-_\s]?truth\s+formula|random\s+ranking|spectrum[-_\s]?blind|leaked|inflated|buggy|corrupt|shuffled)\b/i;
const MARKED_ROLE_RE = /control|baseline|ceiling|floor|ablation/i;

export const unmarkedControlWinner: Check = {
  id: "C16",
  title: "Unmarked oracle, null or leaked control configuration",
  rules: ["unmarked-control-config"],
  run(input: CheckInput): Finding[] {
    const evaluatedSystems = new Set<string>();
    for (const rec of input.records) {
      if (rec.kind !== "evaluation") continue;
      for (const link of rec.links ?? []) {
        if (link.relation === "system") evaluatedSystems.add(link.target_id);
      }
    }

    const findings: Finding[] = [];
    for (const rec of input.records) {
      if (rec.kind !== "configuration") continue;
      if (rec.status === "excluded" || rec.status === "disputed" || rec.status === "superseded") continue;
      if (!evaluatedSystems.has(rec.id)) continue;
      const role = text(rec, "method_role") ?? "";
      if (MARKED_ROLE_RE.test(role)) continue;

      const label = [rec.name ?? "", text(rec, "reported_name") ?? "", text(rec, "adaptation") ?? ""].join(" ");
      if (label.toLowerCase().includes("stability oracle")) continue;
      const hit = label.match(CONTROL_PHRASE_RE);
      if (hit) {
        findings.push({
          check: "C16",
          rule: "unmarked-control-config",
          severity: "report",
          subject: rec.id,
          detail: `configuration name/reported_name matches "${hit[0]}" without attributes.method_role marking it as a control or ablation`,
        });
      }
    }
    return findings;
  },
};
