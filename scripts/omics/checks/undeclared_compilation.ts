import { text, type Check, type CheckInput, type Finding, type Rec } from "./finding";

function parseNumeric(raw: unknown): number | null {
  if (typeof raw === "number" && Number.isFinite(raw)) return raw;
  if (typeof raw === "string" && raw.trim() !== "") {
    const n = Number(raw);
    if (Number.isFinite(n)) return n;
  }
  return null;
}

export const undeclaredCompilation: Check = {
  id: "C15",
  title: "Undeclared cross-study table compilation",
  rules: ["undeclared-study-copy"],
  run(input: CheckInput): Finding[] {
    const recById = new Map([...input.sources, ...input.records].map((r) => [r.id, r]));

    // Build source equivalence via DOI and companion_of (union-find over sources)
    const parent = new Map<string, string>();
    const find = (x: string): string => {
      let cur = x;
      while ((parent.get(cur) ?? cur) !== cur) cur = parent.get(cur)!;
      return cur;
    };
    const unite = (a: string, b: string) => {
      const ra = find(a);
      const rb = find(b);
      if (ra !== rb) parent.set(rb, ra);
    };

    for (const s of input.sources) {
      parent.set(s.id, s.id);
    }

    const byDoi = new Map<string, string>();
    for (const s of input.sources) {
      const doi = text(s, "doi")?.trim().toLowerCase();
      if (doi) {
        const prev = byDoi.get(doi);
        if (prev) unite(prev, s.id);
        else byDoi.set(doi, s.id);
      }
      for (const l of s.links ?? []) {
        if (l.relation === "companion_of" && recById.has(l.target_id)) {
          if (!parent.has(l.target_id)) parent.set(l.target_id, l.target_id);
          unite(s.id, l.target_id);
        }
      }
    }

    const canonicalSystem = (sysId: string): string => {
      let cur = sysId;
      for (let i = 0; i < 4; i += 1) {
        const rec = recById.get(cur);
        if (!rec) break;
        const link = rec.links?.find((l) => l.relation === "configuration_of" || l.relation === "family" || l.relation === "alias_of");
        if (!link || !recById.has(link.target_id)) break;
        cur = link.target_id;
      }
      return cur;
    };

    const studyKeyForSources = (sourceIds: string[]): { key: string; rawSet: Set<string> } => {
      const roots = new Set<string>();
      const rawSet = new Set<string>();
      for (const sid of sourceIds) {
        rawSet.add(sid);
        roots.add(parent.has(sid) ? find(sid) : sid);
      }
      return { key: [...roots].sort().join(" + "), rawSet };
    };

    const studySigs = new Map<string, { bySysMetric: Map<string, Set<number>>; rawSources: Set<string> }>();
    for (const res of input.results) {
      if (res.status !== "source_checked" && res.status !== "reproduced") continue;
      const val = parseNumeric(res.attributes?.numeric_value);
      if (val === null) continue;
      const sigDigits = String(val).replace(/[^0-9]/g, "").replace(/^0+/, "");
      if (sigDigits.length < 3) continue;

      const evalId = res.links?.find((l) => l.relation === "evaluation")?.target_id ?? "";
      const ev = recById.get(evalId);
      if (!ev) continue;
      if (text(ev, "origin") === "paper_compilation") continue;

      const sysId = ev.links?.find((l) => l.relation === "system")?.target_id ?? "";
      if (!sysId) continue;
      const csys = canonicalSystem(sysId);
      const metric = text(res, "metric") ?? "";
      const srcs = (res.source_ids?.length ? res.source_ids : ev.source_ids) ?? [];
      if (!srcs.length) continue;

      const { key, rawSet } = studyKeyForSources(srcs);
      let entry = studySigs.get(key);
      if (!entry) {
        entry = { bySysMetric: new Map(), rawSources: new Set() };
        studySigs.set(key, entry);
      }
      for (const s of rawSet) entry.rawSources.add(s);
      const smKey = `${csys}|${metric}`;
      let vals = entry.bySysMetric.get(smKey);
      if (!vals) {
        vals = new Set();
        entry.bySysMetric.set(smKey, vals);
      }
      vals.add(Math.round(val * 10000) / 10000);
    }

    const keys = [...studySigs.keys()].sort();
    const findings: Finding[] = [];
    for (let i = 0; i < keys.length; i += 1) {
      const a = studySigs.get(keys[i])!;
      for (let j = i + 1; j < keys.length; j += 1) {
        const b = studySigs.get(keys[j])!;
        let disjoint = true;
        for (const s of a.rawSources) {
          if (b.rawSources.has(s)) {
            disjoint = false;
            break;
          }
        }
        if (!disjoint) continue;
        const sharedSystems = new Set<string>();
        let sharedCells = 0;
        let overlapMetrics = 0;
        let matchedMetrics = 0;
        for (const [smKey, valsA] of a.bySysMetric) {
          const valsB = b.bySysMetric.get(smKey);
          if (!valsB) continue;
          overlapMetrics += 1;
          let hits = 0;
          for (const v of valsA) {
            if (valsB.has(v)) hits += 1;
          }
          if (hits > 0) {
            matchedMetrics += 1;
            sharedCells += hits;
            sharedSystems.add(smKey.split("|", 1)[0]);
          }
        }
        const consistency = overlapMetrics > 0 ? matchedMetrics / overlapMetrics : 0;
        if (consistency >= 0.85 && (sharedSystems.size >= 3 || (sharedSystems.size >= 2 && sharedCells >= 6))) {
          findings.push({
            check: "C15",
            rule: "undeclared-study-copy",
            severity: "report",
            subject: `${keys[i]} vs ${keys[j]}`,
            detail: `${sharedSystems.size} canonical systems and ${sharedCells} >=3-sig-fig cells match (${matchedMetrics}/${overlapMetrics} overlapping pairs) without origin=paper_compilation`,
          });
        }
      }
    }
    return findings;
  },
};
