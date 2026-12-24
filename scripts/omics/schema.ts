import { validateRunRecipes } from "../../shared/omics/run-recipe";
import { validateRunGuide } from "../../shared/omics/run-guide";
import { validateStructuredFacts } from "../../shared/omics/structured-facts";
import { assertNoPrivateFields } from "../../shared/omics/private-fields";
import { z } from "zod";
import { extensionsSchema } from "./extensions";
import { profileSchema, validateProfileSources } from "../../lib/omics-profile";
import { createCatalogueQuery } from "../../shared/omics/catalogue-query";
import { relationAllows, relations } from "../../shared/omics/relations";
import { validateBenchmarkResearch } from "../../shared/omics/benchmark-research";
import {
  entityKinds,
  validateDatasetReuseLink,
  modelSubjectKinds,
  benchmarkSubjectKinds,
  datasetSubjectKinds,
} from "../../shared/omics/entity-kinds";
export const kinds = entityKinds;
export const statuses = [
  "discovered",
  "needs_review",
  "source_checked",
  "reproduced",
  "disputed",
  "superseded",
  "excluded",
] as const;
export const recordIdPattern = /^[a-z0-9]+(?:-[a-z0-9]+)*$/;
export const recordSchema = z
  .object({
    id: z.string().regex(recordIdPattern),
    kind: z.enum(kinds),
    name: z.string().min(1),
    description: z.string(),
    status: z.enum(statuses),
    facets: z.record(z.string(), z.array(z.string())),
    source_ids: z.array(z.string()),
    links: z.array(
      z.object({
        relation: z.string().refine(
          value => (relations as readonly string[]).includes(value),
          "Unknown catalogue relationship",
        ),
        target_id: z.string().min(1),
      }),
    ),
    attributes: z.record(z.string(), z.unknown()),
  })
  .strict();
export type RecordEntry = z.infer<typeof recordSchema>;
export function validateRecords(input: unknown[]): RecordEntry[] {
  const records = input.map((x) => recordSchema.parse(x));
  const byId = new Map(records.map((r) => [r.id, r]));
  if (byId.size !== records.length) throw new Error("Duplicate record ID");
  for (const r of records) {
    assertNoPrivateFields(
      r,
      "Private field cannot enter a public catalogue release.",
    );
    for (const id of r.source_ids) {
      if (byId.get(id)?.kind !== "source")
        throw new Error(`Missing source ${id} for ${r.id}`);
    }
    for (const l of r.links) {
      if (!byId.has(l.target_id))
        throw new Error(`Dangling ${r.id} -> ${l.target_id}`);
      validateDatasetReuseLink(r, l, byId.get(l.target_id)!);
      if (!relationAllows(l.relation, r.kind, byId.get(l.target_id)!.kind))
        throw new Error(`Relationship ${l.relation} cannot link ${r.kind} ${r.id} to ${byId.get(l.target_id)!.kind} ${l.target_id}`);
    }
    const a = r.attributes;
    validateBenchmarkResearch(r, byId);
    validateRunGuide(r, byId);
    validateStructuredFacts(r, byId);
    validateRunRecipes(r, byId);
    if (a.profile !== undefined)
      validateProfileSources(profileSchema.parse(a.profile), byId);
    if (a.extensions !== undefined) extensionsSchema.parse(a.extensions);
    if (r.kind === "source") {
      const u = new URL(String(a.url));
      if (!["https:", "http:"].includes(u.protocol))
        throw new Error(`Invalid source URL ${r.id}`);
      if (!a.retrieved_at) throw new Error(`Undated source ${r.id}`);
      if (
        !a.version &&
        !(a.missing_metadata as Record<string, unknown> | undefined)?.version
      )
        throw new Error(`Unversioned source ${r.id}`);
    }
    if (r.kind === "result") {
      const ev = r.links.filter((l) => l.relation === "evaluation");
      if (ev.length !== 1 || byId.get(ev[0].target_id)?.kind !== "evaluation")
        throw new Error(`Invalid result evaluation ${r.id}`);
      if (
        typeof a.printed_value !== "string" ||
        !a.printed_value.trim() ||
        !a.metric ||
        !a.unit
      )
        throw new Error(`Incomplete result ${r.id}`);
      if (
        a.numeric_value !== null &&
        (typeof a.numeric_value !== "string" ||
          !a.numeric_value.trim() ||
          !Number.isFinite(Number(a.numeric_value)))
      )
        throw new Error(`Invalid numeric value ${r.id}`);
      if (
        ["source_checked", "reproduced"].includes(r.status) &&
        (!r.source_ids.length || !a.source_locator || !a.review)
      )
        throw new Error(`Missing result evidence ${r.id}`);
      if (
        r.status === "reproduced" &&
        byId.get(ev[0].target_id)?.attributes.origin !== "rewire_run"
      )
        throw new Error(`External result mislabelled reproduced ${r.id}`);
    }
    if (r.kind === "evaluation")
      for (const role of ["system", "assessment", "data"])
        if (r.links.filter((l) => l.relation === role).length !== 1)
          throw new Error(`Invalid evaluation ${role} ${r.id}`);
    if (r.kind === "claim" && !r.links.some((l) => l.relation === "subject"))
      throw new Error(`Claim has no subject ${r.id}`);
  }
  // Resolve every curated panel against the same graph used by the API. This
  // rejects stale IDs, mixed protocols and unreviewed results before release.
  if (records.some((record) => record.attributes.comparison_panels)) {
    const query = createCatalogueQuery({
      schema_version: "1.0",
      release_id: "validation",
      released_at: "",
      coverage: {},
      records,
    });
    for (const record of records.filter(
      (record) => record.attributes.comparison_panels,
    ))
      query.get({ id: record.id });
  }
  return records;
}
/**
 * The public records. By default the checked set, which boards, use-case claims, reviewed
 * judgements and discrepancy checks read (rule R15). With `unchecked`, a `needs_review` result is
 * public too (rule R14), and with it the needs_review records it rests on: the set the release's
 * record file and the graph hold.
 */
export function publicRecords(
  records: RecordEntry[],
  options: { unchecked?: boolean } = {},
): RecordEntry[] {
  const checked = ["source_checked", "reproduced", "superseded"];
  if (options.unchecked) checked.push("needs_review");
  const resultsByEval = new Map<string, RecordEntry[]>();
  const evalsByTarget = new Map<string, RecordEntry[]>();
  const partsByWhole = new Map<string, RecordEntry[]>();
  for (const r of records) {
    if (r.kind === "result") {
      for (const l of r.links) {
        if (l.relation === "evaluation") {
          const list = resultsByEval.get(l.target_id);
          if (list) list.push(r);
          else resultsByEval.set(l.target_id, [r]);
        }
      }
    } else if (r.kind === "evaluation") {
      for (const l of r.links) {
        const list = evalsByTarget.get(l.target_id);
        if (list) list.push(r);
        else evalsByTarget.set(l.target_id, [r]);
      }
    }
    for (const l of r.links) {
      if (l.relation === "part_of" || l.relation === "used_in") {
        const list = partsByWhole.get(l.target_id);
        if (list) list.push(r);
        else partsByWhole.set(l.target_id, [r]);
      }
    }
  }
  const blocked = new Set(
    records
      .filter(
        (r) =>
          r.status === "excluded" ||
          r.status === "disputed" ||
          (r.kind === "result" &&
            !checked.includes(r.status)),
      )
      .map((r) => r.id),
  );
  let changed = true;
  while (changed) {
    changed = false;
    for (const r of records) {
      if (blocked.has(r.id)) continue;
      const hasBlockedRef =
        r.source_ids.some((id) => blocked.has(id)) ||
        r.links.some((l) => blocked.has(l.target_id));
      const missingSupport =
        r.status === "needs_review" &&
        ((r.kind === "evaluation" &&
          !(resultsByEval.get(r.id) ?? []).some((res) => !blocked.has(res.id))) ||
          (["configuration", "protocol", "dataset_subset"].includes(r.kind) &&
            !(evalsByTarget.get(r.id) ?? []).some((ev) => !blocked.has(ev.id))) ||
          // a dataset or benchmark the pipeline wrote (rule R11): public only while a public
          // evaluation or a public part rests on it
          (["dataset", "benchmark"].includes(r.kind) &&
            r.id.startsWith("intake-") &&
            ![...(evalsByTarget.get(r.id) ?? []), ...(partsByWhole.get(r.id) ?? [])].some(
              (x) => !blocked.has(x.id),
            )));
      if (hasBlockedRef || missingSupport) {
        blocked.add(r.id);
        changed = true;
      }
    }
  }
  return records.filter((r) => !blocked.has(r.id));
}
