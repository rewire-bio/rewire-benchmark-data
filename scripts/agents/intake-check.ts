/** Checks the intake agent runs on its batch before records -- add (#255). Exits 1 and lists the
 * problems when a record would fail a check that records -- add does not make:
 *   - normalizeAttributes would rewrite it (check C13 in scripts/omics/checks, and the case
 *     tests/attributes.test.ts fails CI on), for example a review carrying `date` beside `reviewed_at`;
 *   - its depth tier differs from the rule in docs/tiers.md;
 *   - it is an evaluation, result or claim (intake adds entities only until #274);
 *   - the release would refuse it (validateSnapshot, the check tests/release-validation.test.ts
 *     runs on the whole store), for example a model without entity_level.
 * And, per record, the checks records -- add makes only on the whole batch, stopping at the first
 * problem, and the ones rdf-kg-mcp's draft overlay made that nothing else does (recordChecks):
 *   - a controlled value that is not a concept of its vocabulary (validateVocabularies);
 *   - an ID already in the store, or twice in the batch;
 *   - a source_ids entry listed twice, that is not a source record (a stored record not in
 *     data/entities is evidence, so not a source), or that is neither in the batch nor in the store;
 *   - a link listed twice (same relation and target), a link to the record itself, or a link to
 *     another record of the batch that the relation rules do not allow (releaseProblems checks
 *     links to stored records);
 *   - a number JSON cannot carry exactly (an integer beyond 2^53, or one too large to be finite)
 *     and text with a lone surrogate.
 * Usage: npx tsx scripts/agents/intake-check.ts [--json] <batch.jsonl>... (an update checks its changed
 * record and its new sources together; the record of a changes line is expected in the store).
 * --json prints {records: {<id>: [problems]}, batch: [problems]} instead, so that a record with
 * problems can be dropped and the rest kept; `batch` holds problems no record of the batch is named in. */
import fs from "node:fs";
import path from "node:path";
import { attributeIssues, normalizeAttributes } from "../../shared/omics/attributes";
import { deriveTier, tierKinds } from "../../shared/omics/depth-tier";
import { spanSchema } from "../../shared/omics/locator";
import { isGrid, sliceSpan } from "../../shared/omics/layers/index";
import { readRegistry } from "../../shared/omics/layers/registry";
import type { LayerRecord } from "../../shared/omics/layers/types";
import { layerOf, walk } from "../../shared/archive/layers/index";
import type { ManifestRow } from "../../shared/archive/schema";
import { relationAllows } from "../../shared/omics/relations";
import { validateSnapshot } from "../../shared/omics/validation";
import { readManifest } from "../archive/manifest";
import { readObject } from "../archive/objects";
import { controlledValues, loadSchemes, type Scheme } from "../omics/vocab";
import { ZodError } from "zod";

type Rec = {
  id: string;
  kind: string;
  name?: string;
  description?: string;
  status?: string;
  source_ids?: string[];
  links: { relation: string; target_id: string }[];
  facets: { areas?: string[] };
  attributes: Record<string, unknown>;
};

/** What the per-record checks know of the store. Without `ids` the store is unknown, so an ID
 * already in it and a source in neither the batch nor the store are not reported. `changed` are
 * the IDs of records from a changes file, which must already be in the store. */
export type StoreFacts = { ids?: Set<string>; changed?: Set<string> };

let vocabularies: { mapping: Parameters<typeof controlledValues>[0]; schemes: Map<string, Scheme> } | undefined;
const vocab = () =>
  (vocabularies ??= { mapping: JSON.parse(fs.readFileSync("data/ontology/mapping.json", "utf8")), schemes: loadSchemes() });

const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;

/** Numbers and text that do not survive a round trip through JSON, by path. An integer is unsafe
 * when JSON.stringify, which writes the store, would write it as digits beyond 2^53: from 1e21 up
 * it writes an exponent, which other readers take as a floating-point number. */
export function valueProblems(value: unknown, path = ""): string[] {
  const where = path || "(record)";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return [`${where}: ${value} is not a finite number`];
    if (Number.isInteger(value) && !Number.isSafeInteger(value) && Math.abs(value) < 1e21)
      return [`${where}: integer ${value} is outside the range JSON numbers carry exactly (2^53)`];
    return [];
  }
  if (typeof value === "string") return LONE_SURROGATE.test(value) ? [`${where}: text holds a lone surrogate`] : [];
  if (Array.isArray(value)) return value.flatMap((item, i) => valueProblems(item, `${path}[${i}]`));
  if (value && typeof value === "object")
    return Object.entries(value).flatMap(([key, item]) => {
      const at = path ? `${path}/${key}` : key;
      return [...valueProblems(key, at), ...valueProblems(item, at)];
    });
  return [];
}

/** The per-record checks, each problem prefixed with the record's ID. `storedTargets` gives the
 * kind of stored records, for sources the batch cites but does not add. */
export function recordChecks(records: Rec[], storedTargets: Map<string, { kind: string }> = new Map(), store: StoreFacts = {}): string[] {
  const problems: string[] = [];
  const { mapping, schemes } = vocab();
  const kindOf = new Map<string, string>([...storedTargets].map(([id, t]) => [id, t.kind]));
  const count = new Map<string, number>();
  for (const record of records) {
    kindOf.set(record.id, record.kind);
    count.set(record.id, (count.get(record.id) ?? 0) + 1);
  }
  for (const record of records) {
    const id = record.id;
    const changed = store.changed?.has(id) ?? false;
    if ((count.get(id) ?? 0) > 1) problems.push(`${id}: the batch holds this ID ${count.get(id)} times`);
    if (store.ids?.has(id) && !changed) problems.push(`${id}: already in the store; records add only adds new records`);
    if (store.ids && changed && !store.ids.has(id)) problems.push(`${id}: a change to a record the store does not hold`);
    const shaped = { ...record, facets: record.facets ?? {}, attributes: record.attributes ?? {} } as Parameters<typeof controlledValues>[1];
    for (const { field, scheme, value } of controlledValues(mapping, shaped)) {
      const concepts = schemes.get(scheme)?.concepts;
      if (!concepts) problems.push(`${id}: ${field} uses scheme "${scheme}", which has no data/vocab/${scheme}.ttl`);
      else if (typeof value !== "string" || !concepts.has(value))
        problems.push(`${id}: ${field} ${JSON.stringify(value)} is not a concept in the ${scheme} vocabulary`);
    }
    const listed = (record as unknown as { source_ids?: unknown }).source_ids;
    const sources: unknown[] = Array.isArray(listed) ? listed : [];
    sources.forEach((source, i) => {
      if (typeof source !== "string") return;
      if (sources.indexOf(source) !== i) problems.push(`${id}: source_ids[${i}] ${source} is listed twice`);
      else if (kindOf.has(source)) {
        if (kindOf.get(source) !== "source") problems.push(`${id}: source_ids[${i}] ${source} is a ${kindOf.get(source)}, not a source`);
      } else if (store.ids?.has(source)) problems.push(`${id}: source_ids[${i}] ${source} is a stored evidence record, not a source`);
      else if (store.ids) problems.push(`${id}: source_ids[${i}] ${source} is neither in the batch nor in the store`);
    });
    const seen = new Set<string>();
    (Array.isArray(record.links) ? record.links : []).forEach((link, i) => {
      if (!link || typeof link.relation !== "string" || typeof link.target_id !== "string") return;
      const key = JSON.stringify([link.relation, link.target_id]);
      if (seen.has(key)) problems.push(`${id}: links[${i}] ${link.relation} to ${link.target_id} is listed twice`);
      else if (link.target_id === id) problems.push(`${id}: links[${i}] ${link.relation} links the record to itself`);
      else if ((count.get(link.target_id) ?? 0) > 0) {
        const target = records.find((r) => r.id === link.target_id)!;
        if (!relationAllows(link.relation, record.kind, target.kind))
          problems.push(`${id}: links[${i}] relation ${link.relation} cannot link a ${record.kind} to a ${target.kind} (${link.target_id})`);
      }
      seen.add(key);
    });
    for (const p of valueProblems(record)) problems.push(`${id}: ${p}`);
  }
  return problems;
}

/** Problems by the batch record they name (the `${id}: ` prefix every per-record problem carries),
 * and the rest under `batch`: release validation messages that name no record of the batch, or
 * name a stored source the batch cites. Every batch record has an entry, empty when it passes. */
export function problemsByRecord(records: Rec[], problems: string[]): { records: Record<string, string[]>; batch: string[] } {
  const byRecord: Record<string, string[]> = Object.fromEntries(records.map((r) => [r.id, [] as string[]]));
  const batch: string[] = [];
  // The longest ID first, so an ID that starts another ID's problem text does not claim it.
  const ids = [...new Set(records.map((r) => r.id))].sort((a, b) => b.length - a.length);
  for (const problem of problems) {
    const id = ids.find((x) => problem.startsWith(`${x}: `));
    if (id === undefined) batch.push(problem);
    else byRecord[id].push(problem.slice(id.length + 2));
  }
  return { records: byRecord, batch };
}

/** What the release's snapshot validation says about the batch. `storedSources` are the stored
 * source records the batch cites but does not add, in source_ids or anywhere else in a record
 * (an existing record's profile cites sources of its own). */
export function releaseProblems(records: Rec[], storedSources: Rec[] = [], storedTargets: Map<string, { kind: string }> = new Map()): string[] {
  // Check links pointing outside the batch against stored target kinds, then supply minimal
  // stubs for those referenced stored targets so snapshot validation still verifies evaluation
  // link completeness without dragging stored links and sources into the batch check.
  const own = new Set(records.map((r) => r.id));
  const problems: string[] = [];
  const referencedTargets = new Map<string, string>();
  records = records.map((record) => {
    const stored = record.links.filter((l) => !own.has(l.target_id));
    for (const link of stored) {
      const target = storedTargets.get(link.target_id);
      if (!target) problems.push(`${record.id}: link ${link.relation} to ${link.target_id}, which is neither in the batch nor in the store`);
      else if (!relationAllows(link.relation, record.kind, target.kind))
        problems.push(`${record.id}: relation ${link.relation} cannot link a ${record.kind} to a ${target.kind} (${link.target_id})`);
      else if (target.kind !== "evaluation") referencedTargets.set(link.target_id, target.kind);
    }
    const keptLinks = record.links.filter((l) => own.has(l.target_id) || referencedTargets.has(l.target_id));
    return keptLinks.length === record.links.length ? record : { ...record, links: keptLinks };
  });
  if (problems.length) return problems;
  const text = records.map((r) => JSON.stringify(r)).join("\n");
  const cited = new Set([
    ...records.flatMap((r) => (r as unknown as { source_ids: string[] }).source_ids ?? []),
    ...storedSources.filter((s) => text.includes(`"${s.id}"`)).map((s) => s.id),
  ]);
  const stubAttributes = (kind: string): Record<string, unknown> => {
    if (kind === "model") return { entity_level: "checkpoint" };
    if (kind === "benchmark") return { entity_level: "suite" };
    if (kind === "baseline") return { applicability: "proposed" };
    return {};
  };
  const visible = [...records, ...storedSources.filter((s) => cited.has(s.id) && !own.has(s.id))];
  const seenVisible = new Set(visible.map((r) => r.id));
  for (const [targetId, targetKind] of referencedTargets) {
    if (seenVisible.has(targetId)) continue;
    seenVisible.add(targetId);
    visible.push({
      id: targetId,
      kind: targetKind,
      name: targetId,
      description: "",
      status: "discovered",
      facets: {},
      source_ids: [],
      links: [],
      attributes: stubAttributes(targetKind),
    });
  }
  try {
    validateSnapshot({ schema_version: "1.1", release_id: "2026-01-01-000000000000", released_at: "2026-01-01T00:00:00Z", records: visible, coverage: {} });
    return [];
  } catch (error) {
    if (error instanceof ZodError)
      return [...new Set(error.issues.map((i) => `${visible[Number(i.path[1])]?.id ?? i.path.join(".")}: release validation: ${i.message}`))];
    return [`release validation: ${(error as Error).message}`];
  }
}

export type IntakeOptions = { allowPromoted?: boolean; root?: string };

export type SpanVerifyCache = {
  registry: LayerRecord[];
  manifest: Map<string, ManifestRow>;
  layerTextByKey: Map<string, string>;
};

export function createSpanVerifyCache(root = "."): SpanVerifyCache {
  return {
    registry: readRegistry(root),
    manifest: readManifest(root),
    layerTextByKey: new Map<string, string>(),
  };
}

/** Verify that a promoted result span binds cryptographically to a registered layer for its source. */
export function verifyResultSpan(
  record: Rec,
  root = ".",
  cache?: SpanVerifyCache,
): string | null {
  const parsed = spanSchema.safeParse(record.attributes.span);
  if (!parsed.success) {
    return "promoted result requires a valid span";
  }
  const span = parsed.data;
  const printed = record.attributes.printed_value;
  if (typeof printed !== "string" || printed.length === 0) {
    return "promoted result requires a non-empty printed_value";
  }
  const sourceIds = Array.isArray(record.source_ids) ? record.source_ids : [];
  if (sourceIds.length === 0) {
    return "promoted result requires source_ids";
  }

  const activeCache = cache ?? createSpanVerifyCache(root);
  const layerRec = activeCache.registry.find(
    (entry) =>
      !isGrid(entry)
      && entry.layer_sha256 === span.layer_sha256
      && entry.source_ids.some((sid) => sourceIds.includes(sid)),
  );
  if (!layerRec) {
    return `span layer_sha256 ${span.layer_sha256} is not registered for any of the result's source_ids`;
  }

  const textKey = `${layerRec.object_sha256}\u0000${layerRec.layer_sha256}`;
  let text = activeCache.layerTextByKey.get(textKey);
  if (text === undefined) {
    const row = activeCache.manifest.get(layerRec.object_sha256);
    if (!row) {
      return `object ${layerRec.object_sha256} for span layer ${span.layer_sha256} is missing from archive manifest`;
    }
    let rawBytes: Buffer;
    try {
      rawBytes = readObject(layerRec.object_sha256, root);
    } catch (error) {
      return `cannot read archived object ${layerRec.object_sha256}: ${(error as Error).message}`;
    }
    try {
      const tree = layerOf(rawBytes, { mediaType: row.media_type });
      for (const { node } of walk(tree)) {
        if (node.layer && node.layer.output_sha256 === layerRec.layer_sha256) {
          text = node.layer.bytes.toString("utf8");
          break;
        }
      }
    } catch (error) {
      return `cannot derive layer ${span.layer_sha256} from object ${layerRec.object_sha256}: ${(error as Error).message}`;
    }
    if (text === undefined) {
      return `re-deriving object ${layerRec.object_sha256} did not reproduce layer ${span.layer_sha256}`;
    }
    activeCache.layerTextByKey.set(textKey, text);
  }

  let sliced;
  try {
    sliced = sliceSpan(text, span.start, span.end);
  } catch (error) {
    return `span [${span.start}, ${span.end}) out of range for layer ${span.layer_sha256}: ${(error as Error).message}`;
  }
  if (sliced.exact !== span.exact) {
    return `span exact ${JSON.stringify(span.exact)} does not match layer slice ${JSON.stringify(sliced.exact)}`;
  }
  if (sliced.exact !== printed) {
    return `span exact ${JSON.stringify(sliced.exact)} does not match printed_value ${JSON.stringify(printed)}`;
  }
  if (sliced.byte_start !== span.byte_start || sliced.byte_end !== span.byte_end) {
    return `span byte offsets [${span.byte_start}, ${span.byte_end}) do not match layer byte offsets [${sliced.byte_start}, ${sliced.byte_end})`;
  }
  return null;
}

const INTAKE_ENTITY_KINDS = new Set(["model", "method", "benchmark", "dataset", "source"]);
const PROMOTED_AUX_KINDS = new Set(["configuration", "protocol", "dataset_subset"]);
const TASK_LINK_RELATIONS = new Set(["evaluates_task", "part_of", "parent"]);
export const RESOURCE_METRICS = new Set([
  "runtime",
  "accelerator-time",
  "cpu-time",
  "review-time-per-case",
  "peak-memory",
  "mean-memory",
  "reference-storage-size",
  "data-io-volume",
  "inference-throughput",
  "passing-design-clusters-per-accelerator-hour",
  "energy-efficiency",
  "power-draw",
  "compute-cost",
]);

function promotedContext(records: Rec[]) {
  const validResults = new Set<string>();
  const evalsWithValidResult = new Set<string>();
  for (const record of records) {
    if (record.kind !== "result") continue;
    const okStatus = record.status === "needs_review";
    const okCand = typeof record.attributes.candidate_id === "string" && record.attributes.candidate_id.trim().length > 0;
    const okSpan = spanSchema.safeParse(record.attributes.span).success;
    const okSources = Array.isArray(record.source_ids) && record.source_ids.length > 0;
    if (okStatus && okCand && okSpan && okSources) {
      validResults.add(record.id);
      for (const link of record.links) {
        if (link.relation === "evaluation") evalsWithValidResult.add(link.target_id);
      }
    }
  }
  const linkedByPromotedEval = new Set<string>();
  for (const record of records) {
    if (record.kind !== "evaluation") continue;
    const okStatus = record.status === "needs_review";
    const okSources = Array.isArray(record.source_ids) && record.source_ids.length > 0;
    if (okStatus && okSources && evalsWithValidResult.has(record.id)) {
      for (const link of record.links) {
        if (["system", "assessment", "data"].includes(link.relation)) linkedByPromotedEval.add(link.target_id);
      }
    }
  }
  return { validResults, evalsWithValidResult, linkedByPromotedEval };
}

export function intakeProblems(
  records: Rec[],
  storedSources: Rec[] = [],
  storedTargets: Map<string, { kind: string }> = new Map(),
  store: StoreFacts = {},
  options: IntakeOptions = {},
): string[] {
  const problems: string[] = [...releaseProblems(records, storedSources, storedTargets)];
  const after = normalizeAttributes(records);
  const allowPromoted = options.allowPromoted === true;
  const root = options.root ?? ".";
  const promoted = allowPromoted ? promotedContext(records) : null;
  const spanCache = allowPromoted && records.some((r) => r.kind === "result") ? createSpanVerifyCache(root) : undefined;
  records.forEach((record, i) => {
    if (!allowPromoted) {
      if (!INTAKE_ENTITY_KINDS.has(record.kind))
        problems.push(`${record.id}: kind ${record.kind} is not an entity the intake agent may add`);
    } else if (record.kind === "result") {
      const metric = typeof record.attributes.metric === "string" ? record.attributes.metric : "";
      const unit = typeof record.attributes.unit === "string" ? record.attributes.unit : "";
      if (RESOURCE_METRICS.has(metric) && unit === "unitless") {
        problems.push(`${record.id}: promoted result for resource metric ${metric} must not have unit 'unitless'`);
      }
      if (!promoted!.validResults.has(record.id)) {
        problems.push(`${record.id}: promoted result requires status needs_review, candidate_id, a valid span, and source_ids`);
      } else {
        const spanProblem = verifyResultSpan(record, root, spanCache);
        if (spanProblem) problems.push(`${record.id}: ${spanProblem}`);
      }
    } else if (record.kind === "evaluation") {
      const ok = record.status === "needs_review"
        && Array.isArray(record.source_ids) && record.source_ids.length > 0
        && promoted!.evalsWithValidResult.has(record.id);
      if (!ok) problems.push(`${record.id}: promoted evaluation requires status needs_review, source_ids, and a span-bound result`);
    } else if (PROMOTED_AUX_KINDS.has(record.kind)) {
      const okBase = record.status === "needs_review"
        && Array.isArray(record.source_ids) && record.source_ids.length > 0
        && promoted!.linkedByPromotedEval.has(record.id);
      if (!okBase) {
        problems.push(`${record.id}: promoted ${record.kind} requires status needs_review, source_ids, and a link from a promoted evaluation`);
      } else if (record.kind === "protocol" && !record.links.some((l) => TASK_LINK_RELATIONS.has(l.relation))) {
        const hasExemption = typeof record.attributes.task_link_exemption === "string" && record.attributes.task_link_exemption.trim().length > 0;
        const hasPipeline = typeof record.attributes.pipeline_table === "object" && record.attributes.pipeline_table !== null;
        if (!hasExemption || !hasPipeline)
          problems.push(`${record.id}: unlinked promoted protocol requires task_link_exemption and pipeline_table`);
      }
    } else if (!INTAKE_ENTITY_KINDS.has(record.kind)) {
      problems.push(`${record.id}: kind ${record.kind} is not an entity the intake agent may add`);
    }
    if (after[i] !== record) problems.push(`${record.id}: normalizeAttributes would rewrite its attributes (check C13)`);
    for (const issue of attributeIssues(record)) problems.push(`${record.id}: ${issue}`);
    const review = record.attributes.review as Record<string, unknown> | undefined;
    if (review && "date" in review) problems.push(`${record.id}: review carries date; use reviewed_at only`);
    if ((tierKinds as readonly string[]).includes(record.kind)) {
      const tier = deriveTier(record);
      if (tier === undefined || record.attributes.depth_tier !== tier)
        problems.push(`${record.id}: depth_tier ${String(record.attributes.depth_tier)} but the rule gives ${String(tier)}`);
    }
  });
  return [...problems, ...recordChecks(records, storedTargets, store)];
}

/** Every record ID in the store: the provenance log lists each record once, evidence included. */
export function storedIds(root = "."): Set<string> {
  const dir = path.join(root, "data", "provenance", "records");
  const ids = new Set<string>();
  if (!fs.existsSync(dir)) return ids;
  for (const file of fs.readdirSync(dir).filter((f) => f.endsWith(".jsonl")))
    for (const line of fs.readFileSync(path.join(dir, file), "utf8").split("\n"))
      if (line) ids.add((JSON.parse(line) as { id: string }).id);
  return ids;
}

if (process.argv[1]?.endsWith("intake-check.ts")) {
  const args = process.argv.slice(2);
  let json = false;
  let allowPromoted = false;
  let root = ".";
  const files: string[] = [];
  for (let i = 0; i < args.length; i++) {
    const a = args[i];
    if (a === "--json") json = true;
    else if (a === "--promoted") allowPromoted = true;
    else if (a === "--root") {
      if (i + 1 >= args.length) {
        console.error("--root requires a directory argument");
        process.exit(1);
      }
      root = args[++i];
    } else files.push(a);
  }
  if (!files.length) {
    console.error("Usage: npx tsx scripts/agents/intake-check.ts [--json] [--promoted] [--root <dir>] <batch.jsonl>...");
    process.exit(1);
  }
  // A changes file (records change --changes) holds {id, base_sha256, sha256, record} lines; check the records.
  const changed = new Set<string>();
  const unwrap = (value: Rec & { record?: Rec; base_sha256?: string }) => {
    if (!(value.record && value.base_sha256)) return value;
    changed.add(value.record.id);
    return value.record;
  };
  const records = files.flatMap((file) => fs.readFileSync(file, "utf8").split("\n").filter(Boolean).map((line) => unwrap(JSON.parse(line)) as Rec));
  const sourcesFile = path.join(root, "data", "entities", "sources.jsonl");
  const stored = fs.existsSync(sourcesFile)
    ? fs.readFileSync(sourcesFile, "utf8").split("\n").filter(Boolean).map((line) => JSON.parse(line) as Rec)
    : [];
  // The kind of every stored entity, for links from the batch to records already in the store.
  const targets = new Map<string, { kind: string }>();
  const entitiesDir = path.join(root, "data", "entities");
  for (const file of fs.existsSync(entitiesDir) ? fs.readdirSync(entitiesDir).filter((f) => f.endsWith(".jsonl")) : [])
    for (const line of fs.readFileSync(path.join(entitiesDir, file), "utf8").split("\n"))
      if (line) {
        const { id, kind } = JSON.parse(line) as Rec;
        targets.set(id, { kind });
      }
  const problems = intakeProblems(records, stored, targets, { ids: storedIds(root), changed }, { allowPromoted, root });
  if (json) console.log(JSON.stringify(problemsByRecord(records, problems), null, 1));
  else for (const p of problems) console.error(p);
  const summary = problems.length ? `${problems.length} problems in ${records.length} records.` : `${records.length} records pass the intake checks.`;
  if (json) console.error(summary);
  else console.log(summary);
  process.exit(problems.length ? 1 : 0);
}
