import { currentRecords } from "./current.js";
import {
  type EntityKind,
  isModelSubject,
  isBenchmarkSubject,
  isDatasetSubject,
  modelSubjectKinds,
  benchmarkSubjectKinds,
  datasetSubjectKinds,
} from "./entity-kinds.js";
import { assertNoPrivateFields as assertPublicCatalogue } from "./private-fields.js";
import { recordSearchText } from "./source-identity.js";
import { createEvidenceIndex } from "./evidence-table.js";
import { concernTargetsOf, evidencePath, sourceWideConcern } from "./concerns.js";
import { resolveComparisons } from "./published-comparisons.js";
import type { ResolvedComparison } from "./published-comparisons.js";
import { deriveResearchReadiness, getResearch, validateResearchData, type ResearchData, type ResearchReadiness, type ResearchCapability } from "./research.js";
import { sourceRecordIndex, sourceRecordsPage, sourceResultsPage, type SourceRecordsInput, type SourceResultsInput } from "./source-records.js";
/** The public catalogue contract shared by Firestore and static-release adapters. */
export interface CatalogueRecord {
  id: string;
  kind: EntityKind;
  name: string;
  description: string;
  status: string;
  facets: Record<string, string[]>;
  source_ids: string[];
  links: { relation: string; target_id: string }[];
  attributes: Record<string, unknown>;
}
export interface CatalogueSnapshot {
  schema_version: string;
  release_id: string;
  released_at: string;
  coverage: Record<string, unknown>;
  records: CatalogueRecord[];
  research?: ResearchData;
}
export interface ListInput {
  kind?: CatalogueRecord["kind"];
  q?: string;
  area?: string;
  status?: string;
  origin?: string;
  cursor?: string;
  limit?: number;
  readiness?: ResearchCapability;
}
export interface ResultsInput {
  id: string;
  metric?: string;
  origin?: string;
  configuration_id?: string;
  protocol_id?: string;
  dataset_id?: string;
  tested_entity_id?: string;
  cursor?: string;
  limit?: number;
}
export interface ResultRow {
  result: CatalogueRecord;
  evaluation: CatalogueRecord | null;
  models: CatalogueRecord[];
  benchmarks: CatalogueRecord[];
  methods: CatalogueRecord[];
  configurations: CatalogueRecord[];
  pipelines: CatalogueRecord[];
  services: CatalogueRecord[];
  tasks: CatalogueRecord[];
  protocols: CatalogueRecord[];
  evaluators: CatalogueRecord[];
  datasets: CatalogueRecord[];
  dataset_subsets: CatalogueRecord[];
  sources: CatalogueRecord[];
  origin: string;
  review_status: string;
}
export { assertPublicCatalogue };
/** Linked records are references, not recursively embedded profile pages. The
 * complete record remains available through get and the immutable downloads. */
export function recordReference(record: CatalogueRecord): CatalogueRecord {
  const {
    profile,
    comparison_panels,
    run_guide,
    run_recipes,
    benchmark_research,
    checkpoints,
    benchmark_tasks,
    ...attributes
  } = record.attributes;
  return { ...record, attributes };
}
export function compactResult(row: ResultRow): ResultRow {
  return Object.fromEntries(
    Object.entries(row).map(([key, value]) => [
      key,
      Array.isArray(value)
        ? value.map(recordReference)
        : value && typeof value === "object"
          ? recordReference(value as CatalogueRecord)
          : value,
    ]),
  ) as unknown as ResultRow;
}
export function evaluationIdentity(record: CatalogueRecord): string {
  return typeof record.attributes.evaluation_group_id === "string"
    ? record.attributes.evaluation_group_id
    : record.id;
}
function compactPanel(panel: ResolvedComparison): ResolvedComparison {
  return {
    ...panel,
    rows: panel.rows.map(compactResult),
    protocol: recordReference(panel.protocol),
    dataset: recordReference(panel.dataset),
    sources: panel.sources.map(recordReference),
  };
}
export function canonical(value: unknown): string {
  if (Array.isArray(value)) return JSON.stringify(value.map(canonical));
  if (value && typeof value === "object")
    return JSON.stringify(
      Object.entries(value)
        .filter(([, item]) => item !== undefined)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([key, v]) => [key, canonical(v)]),
    );
  return JSON.stringify(value);
}
/** Order-independent equality key. Sorts keys structurally and serialises once;
 * canonical() re-encodes nested strings at every level, which grows with depth. */
function stableKey(value: unknown): string {
  const sorted = (v: unknown): unknown =>
    Array.isArray(v)
      ? v.map(sorted)
      : v && typeof v === "object"
        ? Object.fromEntries(
            Object.entries(v)
              .filter(([, item]) => item !== undefined)
              .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
              .map(([key, item]) => [key, sorted(item)]),
          )
        : v;
  return JSON.stringify(sorted(value));
}
function known(v: unknown): boolean {
  if (v === null || v === undefined) return false;
  if (typeof v === "string")
    return (
      !!v.trim() &&
      ![
        "unknown",
        "not_reported",
        "not reported",
        "unreported",
        "unextracted",
        "unavailable",
      ].includes(v.trim().toLowerCase())
    );
  if (Array.isArray(v)) return v.length > 0 && v.every(known);
  if (typeof v === "object")
    return Object.keys(v).length > 0 && Object.values(v).every(known);
  return true;
}
type PageInput = { cursor?: string; limit?: number };
/** Release-bound pagination, shared by the live query engine and prepared readers. */
export function paginate<T>(
  release_id: string,
  items: T[],
  input: PageInput,
  key: string,
  getId: (item: T) => string,
) {
    const limit = input.limit ?? 25;
    if (!Number.isInteger(limit) || limit < 1 || limit > 100)
      throw new Error("Page limit must be between 1 and 100");
    let start = 0;
    if (input.cursor) {
      let cursor: { release: string; key: string; after: string };
      try {
        cursor = JSON.parse(decodeURIComponent(input.cursor));
      } catch {
        throw new Error("Invalid catalogue cursor");
      }
      if (cursor.release !== release_id || cursor.key !== key)
        throw new Error("Cursor does not match release or filters");
      const index = items.findIndex((item) => getId(item) === cursor.after);
      if (index < 0) throw new Error("Cursor record is unavailable");
      start = index + 1;
    }
    const selected = items.slice(start, start + limit);
    return {
      release_id,
      items: selected,
      total: items.length,
      range_start: selected.length ? start + 1 : 0,
      range_end: start + selected.length,
      previous_cursor:
        start === 0
          ? null
          : start <= limit
            ? ""
            : encodeURIComponent(
                JSON.stringify({
                  release: release_id,
                  key,
                  after: getId(items[start - limit - 1]),
                }),
              ),
      next_cursor:
        start + limit < items.length
          ? encodeURIComponent(
              JSON.stringify({
                release: release_id,
                key,
                after: getId(selected[selected.length - 1]),
              }),
            )
          : null,
    };
  }
/** One record's result table: filters, release-bound page, evaluation count and facets. */
export function resultPage(release_id: string, available: ResultRow[], input: ResultsInput) {
  const { cursor, limit, ...filters } = input;
  const selected = available.filter(
    (row) =>
      (!input.metric || row.result.attributes.metric === input.metric) &&
      (!input.origin || row.origin === input.origin) &&
      (!input.protocol_id ||
        row.protocols.some((record) => record.id === input.protocol_id)) &&
      (!input.dataset_id ||
        [...row.datasets, ...row.dataset_subsets].some(
          (record) => record.id === input.dataset_id,
        )) &&
      (!input.tested_entity_id ||
        [
          ...row.models,
          ...row.methods,
          ...row.configurations,
          ...row.pipelines,
          ...row.services,
        ].some((record) => record.id === input.tested_entity_id)) &&
      (!input.configuration_id ||
        row.evaluation?.id === input.configuration_id ||
        (row.evaluation &&
          evaluationIdentity(row.evaluation) === input.configuration_id)),
  );
  const selectedPage = paginate(
    release_id,
    selected,
    input,
    canonical(filters),
    (r) => r.result.id,
  );
  return {
    ...selectedPage,
    items: selectedPage.items.map(compactResult),
    evaluation_count: new Set(
      selected.flatMap((row) =>
        row.evaluation ? [evaluationIdentity(row.evaluation)] : [],
      ),
    ).size,
    facets: {
      protocols: [
        ...new Map(
          available
            .flatMap((row) => row.protocols)
            .map((record) => [
              record.id,
              { id: record.id, name: record.name },
            ]),
        ).values(),
      ],
      datasets: [
        ...new Map(
          available
            .flatMap((row) => [...row.datasets, ...row.dataset_subsets])
            .map((record) => [
              record.id,
              { id: record.id, name: record.name },
            ]),
        ).values(),
      ],
      tested_entities: [
        ...new Map(
          available
            .flatMap((row) => [
              ...row.models,
              ...row.methods,
              ...row.configurations,
              ...row.pipelines,
              ...row.services,
            ])
            .map((record) => [
              record.id,
              { id: record.id, name: record.name },
            ]),
        ).values(),
      ],
      metrics: [
        ...new Set(
          available.map((row) => String(row.result.attributes.metric)),
        ),
      ].sort(),
      origins: [...new Set(available.map((row) => row.origin))].sort(),
      configurations: [
        ...new Map(
          available.flatMap((row) =>
            row.evaluation
              ? [
                  [
                    evaluationIdentity(row.evaluation),
                    {
                      id: evaluationIdentity(row.evaluation),
                      name: String(
                        row.evaluation.attributes.evaluation_group_name ||
                          row.evaluation.name,
                      ),
                    },
                  ] as const,
                ]
              : [],
          ),
        ).values(),
      ],
    },
  };
}
export type EvidenceRow = ReturnType<ReturnType<typeof createEvidenceIndex>["forRecord"]>[number];
export interface EvidenceInput { id: string; q?: string; scope?: string; cursor?: string; limit?: number }
/** One record's evidence table: scope and text filter, release-bound page. */
export function evidencePage(release_id: string, rows: EvidenceRow[], input: EvidenceInput) {
  const { cursor, limit, ...filters } = input;
  const q = input.q?.trim().toLowerCase();
  const selected = rows.filter(
      (row) =>
        (!input.scope || row.evidence_scope === input.scope) &&
        (!q ||
          [
            row.property,
            row.value,
            row.source_title,
            row.source_locator,
            row.review_status,
          ]
            .join(" ")
            .toLowerCase()
            .includes(q)),
    );
  return paginate(
    release_id,
    selected,
    input,
    `evidence:${canonical(filters)}`,
    (row) => row.row_id,
  );
}
/** Whether results can be compared, and why not. */
export function compareResults(
  release_id: string,
  ids: string[],
  rowFor: (id: string) => ResultRow | undefined,
  inactiveAssessmentDatasetIds: ReadonlySet<string>,
  concerned: ReadonlySet<string> = new Set(),
) {
  const reasons = new Set<string>();
  if (ids.length < 2) reasons.add("Choose at least two results.");
  if (ids.length > 20) throw new Error("Compare at most 20 results");
  if (new Set(ids).size !== ids.length)
    reasons.add(
      "The same result cannot supply independent evidence twice.",
    );
  const selected = ids.map((id) => rowFor(id));
  if (selected.some((r) => !r))
    reasons.add("A selected result is unavailable.");
  const valid = selected.filter((r): r is ResultRow => !!r);
  for (const row of valid) {
    const numeric = row.result.attributes.numeric_value;
    if (
      typeof numeric !== "string" ||
      !numeric.trim() ||
      !Number.isFinite(Number(numeric))
    )
      reasons.add("A selected result has no finite numerical value.");
    if (
      row.sources.some(
        (source) =>
          sourceWideConcern(source),
      )
    )
      reasons.add(
        "A source has unresolved evidence concerns; this result cannot support a comparison.",
      );
    if (evidencePath(row.result, row.evaluation, row.benchmarks).some((id) => concerned.has(id)))
      reasons.add(
        "An evidence concern applies to this result; it cannot support a comparison.",
      );
    if (!["source_checked", "reproduced"].includes(row.result.status))
      reasons.add(
        "Only current, source-checked or reproduced results can be compared.",
      );
    if (!row.evaluation) reasons.add("An evaluation record is missing.");
    if (
      row.evaluation?.links.some(
        (link) =>
          (link.relation === "assessment" || link.relation === "data") &&
          inactiveAssessmentDatasetIds.has(link.target_id),
      )
    )
      reasons.add(
        "A linked assessment or dataset is disputed, superseded or excluded.",
      );
    if (
      ["superseded", "disputed", "excluded"].includes(
        row.evaluation?.status || "",
      )
    )
      reasons.add("An evaluation is disputed, superseded or excluded.");
    if (
      row.origin === "paper_compilation" ||
      row.evaluation?.links.some(
        (l) => l.relation === "original_evaluation",
      )
    )
      reasons.add(
        "A quoted result is not independent evidence; consult its original evaluation.",
      );
  }
  if (valid.some((r) => !r.datasets.length))
    reasons.add("Dataset identity is not fully linked.");
  else if (
    new Set(valid.map((r) => canonical(r.datasets.map((d) => d.id).sort())))
      .size > 1
  )
    reasons.add("Evaluations use different datasets.");
  function check(field: string, values: unknown[]) {
    if (values.some((v) => !known(v)))
      reasons.add(`${field.replace(/_/g, " ")} is not fully reported.`);
    else if (new Set(values.map(canonical)).size > 1)
      reasons.add(
        `${field.replace(/_/g, " ")} differs between evaluations.`,
      );
  }
  for (const field of ["metric", "unit", "metric_direction"])
    check(
      field,
      valid.map((r) => r.result.attributes[field]),
    );
  // A qualifier (per-class, zero-shot, median over targets) is part of what was measured;
  // results without one share the qualifier "none".
  check(
    "metric_qualifier",
    valid.map((r) => r.result.attributes.metric_qualifier ?? "none"),
  );
  for (const field of [
    "protocol_id",
    "dataset_version",
    "split",
    "population",
    "inputs",
    "adaptation",
    "metric_implementation",
    "aggregation",
    "budget",
  ])
    check(
      field,
      valid.map(
        (r) =>
          (
            r.evaluation?.attributes.comparison as
              Record<string, unknown> | undefined
          )?.[field],
      ),
    );
  const subsets = valid.map(
    (row) =>
      (
        row.evaluation?.attributes.comparison as
          Record<string, unknown> | undefined
      )?.subset,
  );
  if (subsets.some((value) => value !== undefined && value !== null))
    check("subset", subsets);
  return {
    release_id,
    compatible: reasons.size === 0,
    reasons: [...reasons],
  };
}
export interface ReadinessInput { id?: string; capability?: ResearchCapability; ready?: boolean; cursor?: string; limit?: number }
export function readinessPage(release_id: string, items: ResearchReadiness[], input: ReadinessInput = {}) {
  const { cursor, limit, ...filters } = input;
  if (input.ready !== undefined && !input.capability) throw new Error("Readiness state requires a capability");
  const selected = items.filter(item => (!input.id || input.id === item.record_id) &&
    (!input.capability || input.ready === undefined || item.capabilities[input.capability].ready === input.ready));
  return paginate(release_id, selected, input, canonical({ researchReadiness: filters }), item => item.record_id);
}
export interface InvestigationsInput { id?: string; record_id?: string; cursor?: string; limit?: number }
export function investigationsPage(release_id: string, research: ResearchData, input: InvestigationsInput = {}) {
  const { cursor, limit, ...filters } = input;
  const manifests = new Map(research.manifests.map(manifest => [manifest.id, manifest]));
  const selected = research.investigations.filter(report => {
    const manifest = manifests.get(report.manifest_id);
    return (!input.id || report.id === input.id) && (!input.record_id || manifest?.dataset_id === input.record_id || manifest?.evaluation_ids.includes(input.record_id));
  }).sort((a, b) => a.id.localeCompare(b.id));
  return paginate(release_id, selected, input, canonical({ investigations: filters }), report => report.id);
}
/** What list() needs for each visible record, prepared once. */
export interface ListEntry {
  record: CatalogueRecord;
  search_text: string;
  ready: Partial<Record<ResearchCapability, boolean>>;
  row_origins: string[];
  evaluation_count: number;
  result_count: number;
  /** Counts including records linked to this one as its configurations, versions,
   * aliases or benchmark components, whether or not the link has a reviewed
   * association claim. Absent in prepared files written before contract 3.2. */
  linked_evaluation_count?: number;
  linked_result_count?: number;
}
/** Catalogue search and filters. Facet counts exclude their own filter. */
export function listPage(
  release_id: string,
  entries: ListEntry[],
  input: ListInput,
  readinessFor: (ids: Set<string>) => ResearchReadiness[],
  materialise: (items: ListEntry[]) => CatalogueRecord[] = (items) => items.map((item) => item.record),
) {
  const { cursor, limit, ...filters } = input;
  const q = input.q?.trim().toLowerCase();
  const originMatches = (origin: unknown) =>
    input.origin === "literature"
      ? ["author_reported", "benchmark_reported", "independent_paper", "paper_compilation"].includes(String(origin))
      : input.origin === "rewire"
        ? origin === "rewire_run"
        : origin === input.origin;
  // Facet options must be counted against the records that survive the OTHER
  // active filters. Offering every value in the release regardless of the
  // selected kind sent roughly half of all kind-and-facet pairs to an empty
  // result, with no way for a reader to tell which choices led anywhere.
  const matches = (entry: ListEntry, skip: "status" | "area" | null) => {
    const r = entry.record;
    return (
      (!input.kind || r.kind === input.kind) &&
      (!input.readiness || entry.ready[input.readiness] === true) &&
      (skip === "status" || !input.status || r.status === input.status) &&
      (skip === "area" ||
        !input.area ||
        Object.values(r.facets).some((values) => values.includes(input.area!))) &&
      (!q || entry.search_text.includes(q)) &&
      (!input.origin ||
        !["result", "evaluation"].includes(r.kind) ||
        originMatches(r.attributes.origin) ||
        entry.row_origins.some((origin) => originMatches(origin)))
    );
  };
  const tally = (skip: "status" | "area", pick: (r: CatalogueRecord) => string[]) => {
    const counts: Record<string, number> = {};
    for (const entry of entries)
      if (matches(entry, skip))
        for (const key of pick(entry.record)) counts[key] = (counts[key] || 0) + 1;
    return counts;
  };
  const available = {
    areas: tally("area", (r) => r.facets.areas || []),
    statuses: tally("status", (r) => [r.status]),
  };
  const selected = entries.filter((entry) => matches(entry, null));
  const selectedPage = paginate(release_id, selected, input, canonical(filters), (entry) => entry.record.id);
  const items = materialise(selectedPage.items);
  const selectedIds = new Set(items.map((item) => item.id));
  return {
    ...selectedPage,
    items,
    research_readiness: items.some((item) => ["dataset", "dataset_subset", "evaluation"].includes(item.kind))
      ? readinessFor(selectedIds)
      : [],
    available,
    evaluation_summaries: Object.fromEntries(
      selectedPage.items.map((entry) => [
        entry.record.id,
        {
          evaluation_count: entry.evaluation_count,
          result_count: entry.result_count,
          linked_evaluation_count: entry.linked_evaluation_count ?? entry.evaluation_count,
          linked_result_count: entry.linked_result_count ?? entry.result_count,
        },
      ]),
    ),
  };
}
export function createCatalogueQuery(snapshot: CatalogueSnapshot) {
  assertPublicCatalogue(snapshot);
  if (snapshot.research) validateResearchData(snapshot.research, snapshot);
  let researchReadiness: ResearchReadiness[] | undefined;
  let researchReadinessById: Map<string, ResearchReadiness> | undefined;
  const readiness = () => researchReadiness ||= deriveResearchReadiness(snapshot);
  const readinessById = () => researchReadinessById ||= new Map(readiness().map(item => [item.record_id, item]));
  // Releases written before single-meaning relations are read under the current names.
  const records = currentRecords(snapshot.records)
    .filter((r) => r.status !== "excluded")
    .sort((a, b) => a.id.localeCompare(b.id));
  const byId = new Map(records.map((r) => [r.id, r]));
  // Retain only IDs for this gate: excluded records must never become API rows.
  const inactiveAssessmentDatasetIds = new Set(
    snapshot.records
      .filter(
        (record) =>
          (isBenchmarkSubject(record.kind) || isDatasetSubject(record.kind)) &&
          ["superseded", "disputed", "excluded"].includes(record.status),
      )
      .map((record) => record.id),
  );
  let sourceIndex: ReturnType<typeof sourceRecordIndex> | undefined;
  // Most public requests do not need the evidence table. Build it only on demand.
  let evidenceIndex: ReturnType<typeof createEvidenceIndex> | undefined;
  if (byId.size !== records.length) throw new Error("Duplicate catalogue IDs");
  const reverse = new Map<
    string,
    { relation: string; record: CatalogueRecord }[]
  >();
  for (const record of records)
    for (const link of record.links) {
      const list = reverse.get(link.target_id) || [];
      list.push({ relation: link.relation, record });
      reverse.set(link.target_id, list);
    }
  const linked = (record: CatalogueRecord | null, relation: string) =>
    (record?.links || [])
      .filter((l) => l.relation === relation)
      .flatMap((l) => {
        const r = byId.get(l.target_id);
        return r ? [r] : [];
      });
  const profileSources = (value: unknown): string[] => {
    if (!value || typeof value !== "object") return [];
    return Object.entries(value).flatMap(([key, child]) =>
      ["source_ids", "summary_source_ids"].includes(key) && Array.isArray(child)
        ? child.filter((id): id is string => typeof id === "string")
        : profileSources(child),
    );
  };
  const sources = (...items: (CatalogueRecord | null)[]) =>
    [
      ...new Set(
        items.flatMap((r) => [
          ...(r?.source_ids || []),
          ...profileSources(r?.attributes.profile),
          ...profileSources(r?.attributes.run_guide),
        ]),
      ),
    ].flatMap((id) => {
      const r = byId.get(id);
      return r?.kind === "source" ? [r] : [];
    });
  const rows: ResultRow[] = records
    .filter((r) => r.kind === "result")
    .map((result) => {
      const evaluation = linked(result, "evaluation")[0] || null;
      const subjects = linked(evaluation, "system");
      const assessments = linked(evaluation, "assessment");
      const datasets = linked(evaluation, "data");
      return {
        result,
        evaluation,
        // Compatibility role arrays retain exact targets, including old releases.
        models: subjects,
        benchmarks: assessments,
        methods: subjects.filter((r) => r.kind === "method"),
        configurations: subjects.filter((r) => r.kind === "configuration"),
        pipelines: subjects.filter((r) => r.kind === "pipeline"),
        services: subjects.filter((r) => r.kind === "service"),
        tasks: assessments.filter((r) => r.kind === "task"),
        protocols: assessments.filter((r) => r.kind === "protocol"),
        evaluators: assessments.filter((r) => r.kind === "evaluator"),
        datasets,
        dataset_subsets: datasets.filter((r) => r.kind === "dataset_subset"),
        sources: sources(result, evaluation),
        origin: String(evaluation?.attributes.origin || "unreported"),
        review_status: result.status,
      };
    });
  const associationClaims = new Set(
    records
      .filter(
        (r) =>
          r.kind === "claim" &&
          ["source_checked", "reproduced"].includes(r.status) &&
          r.source_ids.length > 0 &&
          !!r.attributes.source_locator,
      )
      .flatMap((r) =>
        r.links
          .filter((l) => l.relation === "subject")
          .map((l) => `${l.target_id}|${String(r.attributes.field)}`),
      ),
  );
  const rowsById = new Map(rows.map((row) => [row.result.id, row]));
  function verifiedAssociation(
    record: CatalogueRecord,
    link: { relation: string; target_id: string },
  ): boolean {
    const target = byId.get(link.target_id);
    if (
      !target ||
      !associationClaims.has(
        `${record.id}|links:${link.relation}:${link.target_id}`,
      )
    )
      return false;
    if (link.relation === "alias_of")
      return isModelSubject(record.kind) && record.kind === target.kind;
    if (["family", "variant_of", "configuration_of"].includes(link.relation))
      return isModelSubject(record.kind) && isModelSubject(target.kind);
    if (["part_of", "evaluates_task"].includes(link.relation))
      return (
        (isBenchmarkSubject(record.kind) || record.kind === "evaluation") &&
        isBenchmarkSubject(target.kind)
      );
    return false;
  }
  /**
   * Whether an edge carries results up from the record an evaluation ran on.
   *
   * A sourced evaluates_task claim says this benchmark evaluates that task, so
   * a result measured on the benchmark is a result on the task. It says nothing
   * about a result measured on some other member of the same suite: those
   * claims are reviewed as navigation, and say so themselves, "platform task
   * membership, not protocol equivalence".
   *
   * So evaluates_task is followed only from where the evaluation actually ran,
   * never after a containment hop. Without that, Open Problems label projection
   * results climbed to the suite through part_of and came back down a suite
   * level evaluates_task edge onto the batch integration task, which those runs
   * never touched.
   */
  function rollsUp(
    record: CatalogueRecord,
    link: { relation: string; target_id: string },
    depth: number,
  ): boolean {
    if (link.relation === "evaluates_task" && depth > 0) return false;
    return verifiedAssociation(record, link);
  }
  const visibleRecords = records.filter(
    (r) =>
      !r.links.some(
        (l) => l.relation === "alias_of" && verifiedAssociation(r, l),
      ),
  );
  // Roll up only sourced identity/membership edges. A pipeline using a model is not that model.
  function ancestors(
    id: string,
    seen = new Set<string>(),
    depth = 0,
  ): Set<string> {
    if (seen.has(id)) return seen;
    seen.add(id);
    const record = byId.get(id);
    for (const link of record?.links || [])
      if (rollsUp(record!, link, depth))
        ancestors(link.target_id, seen, depth + 1);
    return seen;
  }
  const rowIndex = new Map<string, ResultRow[]>();
  for (const row of rows) {
    const direct = [
      row.result.id,
      row.evaluation?.id,
      ...row.models.map((r) => r.id),
      ...row.benchmarks.map((r) => r.id),
      ...row.datasets.map((r) => r.id),
      ...linked(row.evaluation, "baseline").map((r) => r.id),
    ].filter((id): id is string => !!id);
    for (const id of new Set(direct.flatMap((id) => [...ancestors(id)]))) {
      const list = rowIndex.get(id) || [];
      list.push(row);
      rowIndex.set(id, list);
    }
  }
  // A verified alias is the same entity, so historical alias URLs must expose
  // the canonical entity's results too. Family/variant/uses_model edges are
  // deliberately excluded: their results must never flow back into siblings.
  const aliasNeighbors = new Map<string, Set<string>>();
  for (const record of records) for (const link of record.links) {
    if (link.relation !== "alias_of" || !verifiedAssociation(record, link)) continue;
    for (const [from, to] of [[record.id, link.target_id], [link.target_id, record.id]]) {
      const neighbors = aliasNeighbors.get(from) || new Set<string>();
      neighbors.add(to);
      aliasNeighbors.set(from, neighbors);
    }
  }
  const visitedAliases = new Set<string>();
  for (const id of aliasNeighbors.keys()) {
    if (visitedAliases.has(id)) continue;
    const component: string[] = [], pending = [id];
    while (pending.length) {
      const current = pending.pop()!;
      if (visitedAliases.has(current)) continue;
      visitedAliases.add(current);
      component.push(current);
      pending.push(...(aliasNeighbors.get(current) || []));
    }
    const shared = [...new Map(component.flatMap(member => rowIndex.get(member) || [])
      .map(row => [row.result.id, row])).values()].sort((a, b) => a.result.id.localeCompare(b.result.id));
    for (const member of component) rowIndex.set(member, shared);
  }
  // Records that hold results for this one as its configurations, versions, aliases
  // or benchmark components. Unlike ancestors(), this follows identity links
  // whether or not a reviewed claim backs them, so a family page can say how much
  // evidence sits on its linked configurations. The verified counts above stay the
  // only ones that roll results up. uses_model and evaluates_task are not identity.
  const identityChildRelations = new Set(["configuration_of", "variant_of", "family", "alias_of", "part_of"]);
  function identityMembers(id: string): Set<string> {
    const seen = new Set<string>([id]);
    const pending = [id];
    while (pending.length) {
      const target = byId.get(pending.pop()!);
      if (!target) continue;
      for (const { relation, record } of reverse.get(target.id) || []) {
        if (seen.has(record.id) || !identityChildRelations.has(relation)) continue;
        const sameFamily =
          relation === "part_of"
            ? isBenchmarkSubject(record.kind) && isBenchmarkSubject(target.kind)
            : relation === "alias_of"
              ? record.kind === target.kind
              : isModelSubject(record.kind) && isModelSubject(target.kind);
        if (!sameFamily) continue;
        seen.add(record.id);
        pending.push(record.id);
      }
    }
    return seen;
  }
  const evaluationKeys = (items: ResultRow[]) =>
    new Set(items.flatMap((row) => (row.evaluation ? [evaluationIdentity(row.evaluation)] : [])));
  const release_id = snapshot.release_id;
  // Per-record list inputs, prepared once per engine.
  let listEntries: ListEntry[] | undefined;
  const entries = (): ListEntry[] =>
    (listEntries ||= visibleRecords.map((record) => {
      const linkedRows = rowIndex.get(record.id) || [];
      // Each result counts once, however many paths lead to it.
      const withLinked = new Map(linkedRows.map((row) => [row.result.id, row]));
      for (const member of identityMembers(record.id))
        for (const row of rowIndex.get(member) || []) withLinked.set(row.result.id, row);
      const ready = readinessById().get(record.id);
      return {
        record,
        search_text: recordSearchText(record),
        ready: ready
          ? Object.fromEntries(
              Object.entries(ready.capabilities).map(([key, value]) => [key, value.ready === true]),
            )
          : {},
        row_origins: [...new Set(linkedRows.map((row) => row.origin))],
        evaluation_count: evaluationKeys(linkedRows).size,
        result_count: linkedRows.length,
        linked_evaluation_count: evaluationKeys([...withLinked.values()]).size,
        linked_result_count: withLinked.size,
      };
    }));
  function comparisons(id: string): ResolvedComparison[] {
    const record = byId.get(id);
    if (!record) return [];
    // A suite carries no figures of its own. Its tasks do, and each of those
    // panels has already had to prove a reviewed path up to the suite, so
    // showing them here is the same claim the task page makes.
    const childPanels = isBenchmarkSubject(record.kind)
      ? visibleRecords
          .filter(
            (r) =>
              r.id !== id &&
              isBenchmarkSubject(r.kind) &&
              r.attributes.comparison_panels !== undefined &&
              ancestors(r.id).has(id),
          )
          .sort((a, b) => a.id.localeCompare(b.id))
          .flatMap((r) => resolveComparisons(r, byId, rowsById))
      : [];
    const unique = new Map<string, ResolvedComparison>();
    for (const panel of [...resolveComparisons(record, byId, rowsById), ...childPanels]) {
      const existing = unique.get(panel.id);
      if (existing && existing !== panel && stableKey(existing) !== stableKey(panel))
        throw new Error(`Conflicting inherited comparison: ${panel.id}`);
      unique.set(panel.id, panel);
    }
    return [...unique.values()];
  }
  return {
    /** Exact public record lookup, without comparison or relationship expansion. */
    snapshot: (): CatalogueSnapshot => snapshot,
    record: (id: string): CatalogueRecord | null => byId.get(id) || null,
    /** Every result row, as results() pages build them before compaction. */
    resultRows: (): readonly ResultRow[] => rows,
    /** The per-record inputs list() filters, prepared once. */
    listEntries: (): readonly ListEntry[] => entries(),
    /** Whether a link is backed by a reviewed association claim, as used for rollups.
     * Nothing in this repository calls it: the website does (rewire-bio/rewire-database,
     * scripts/check-ssr-build.ts and its catalogue index test), which gets this file with each
     * release. tests/catalogue-query-edges.test.ts holds it here. */
    association: (
      recordId: string,
      relation: string,
      targetId: string,
    ): boolean => {
      const record = byId.get(recordId);
      return (
        !!record &&
        record.links.some(
          (link) => link.relation === relation && link.target_id === targetId,
        ) &&
        verifiedAssociation(record, { relation, target_id: targetId })
      );
    },
    release: () => ({
      release_id,
      schema_version: snapshot.schema_version,
      released_at: snapshot.released_at,
      coverage: snapshot.coverage,
      record_count: records.length,
      facets: {
        areas: [
          ...new Set(records.flatMap((r) => r.facets.areas || [])),
        ].sort(),
        statuses: [...new Set(records.map((r) => r.status))].sort(),
        counts: Object.fromEntries(
          [...new Set(records.map((r) => r.kind))].map((kind) => [
            kind,
            visibleRecords.filter((r) => r.kind === kind).length,
          ]),
        ),
      },
    }),
    list(input: ListInput = {}) {
      return listPage(release_id, entries(), input, (ids) =>
        readiness().filter((item) => ids.has(item.record_id)),
      );
    },
    researchReadiness(input: ReadinessInput = {}) {
      return readinessPage(release_id, readiness(), input);
    },
    investigations(input: InvestigationsInput = {}) {
      return investigationsPage(release_id, getResearch(snapshot), input);
    },
    evidence(input: EvidenceInput) {
      return evidencePage(release_id, (evidenceIndex ||= createEvidenceIndex(snapshot)).forRecord(input.id), input);
    },
    get({
      id,
      include_comparisons = true,
    }: {
      id: string;
      include_comparisons?: boolean;
    }) {
      const record = byId.get(id);
      if (!record) return null;
      const published = comparisons(id);
      return {
        release_id,
        record,
        direct: record.links.flatMap((l) => {
          const target = byId.get(l.target_id);
          return target
            ? [{ relation: l.relation, record: recordReference(target) }]
            : [];
        }),
        reverse: (reverse.get(id) || []).map((item) => ({
          ...item,
          record: recordReference(item.record),
        })),
        sources: sources(record, ...linked(record, "evaluation")),
        published_comparisons: (include_comparisons
          ? published
          : published.slice(0, 1)
        ).map(compactPanel),
        comparison_options: published.map(
          ({
            id,
            title,
            metric,
            protocol,
            dataset,
            context,
            source_ids,
            sources: panelSources,
          }) => ({
            id,
            title,
            metric,
            protocol: recordReference(protocol),
            dataset: recordReference(dataset),
            context,
            source_ids,
            sources: panelSources.map(recordReference),
          }),
        ),
        // Kept for older clients. Cross-protocol rankings are no longer offered.
        aggregate_comparisons: [],
      };
    },
    comparison({ id, panel_id }: { id: string; panel_id: string }) {
      const panel = comparisons(id).find((item) => item.id === panel_id);
      return { release_id, panel: panel ? compactPanel(panel) : null };
    },
    results(input: ResultsInput) {
      return resultPage(release_id, rowIndex.get(input.id) || [], input);
    },
    compare({ ids }: { ids: string[] }) {
      return compareResults(release_id, ids, (id) => rowsById.get(id), inactiveAssessmentDatasetIds, concernTargetsOf(byId));
    },
    /** Every source's citing record IDs by kind (source-records.ts), built on first use. */
    sourceIndex: () => (sourceIndex ||= sourceRecordIndex(records, rows)),
    /** What the catalogue took from one source: counts by kind and a page of IDs per kind. */
    sourceRecords(input: SourceRecordsInput) {
      const lists = (sourceIndex ||= sourceRecordIndex(records, rows)).get(input.id);
      const counts = Object.fromEntries([...(lists || [])].map(([kind, ids]) => [kind, ids.length]));
      return sourceRecordsPage(release_id, counts, (kind) => lists?.get(kind) || [], input);
    },
    /** One page of the results taken from a source, as table rows. */
    sourceResults(input: SourceResultsInput) {
      const ids = (sourceIndex ||= sourceRecordIndex(records, rows)).get(input.id)?.get("result") || [];
      return sourceResultsPage(release_id, ids, (id) => rowsById.get(id), input);
    },
  };
}
export type CatalogueQuery = ReturnType<typeof createCatalogueQuery>;
