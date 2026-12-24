import { asProcess, runScript } from "./helpers/run-script";
import { mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { createSpanVerifyCache, intakeProblems, problemsByRecord, recordChecks, releaseProblems, RESOURCE_METRICS, valueProblems, verifyResultSpan } from "../scripts/agents/intake-check";
import { main } from "../scripts/agents/intake.mjs";
import { upsertRow } from "../scripts/archive/manifest";
import { putObject } from "../scripts/archive/objects";
import { layerOf, walk } from "../shared/archive/layers/index";
import type { ManifestRow } from "../shared/archive/schema";
import { sliceSpan } from "../shared/omics/layers/index";
import { layersOfObject, writeRegistry } from "../shared/omics/layers/registry";

// The per-record checks of scripts/agents/intake-check.ts, on a batch the intake agent wrote (a
// model and its source, since merged) and on changed copies of it. Each check has one record that
// passes and one that fails.
type Rec = Parameters<typeof intakeProblems>[0][number];
const batch = (): Rec[] =>
  readFileSync("tests/agents-intake-refresh-fixtures/batch.jsonl", "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l));
const MODEL = "intake-350-20261121-model-protcell";
const SOURCE = "intake-350-20261121-source-protcell-a-foundation-model-for-single-cell-proteomics-biorx";
const withModel = (change: (model: Rec & Record<string, unknown>) => void) => {
  const records = batch();
  change(records.find((r) => r.id === MODEL) as Rec & Record<string, unknown>);
  return records;
};
const roots: string[] = [];
afterEach(() => {
  for (const root of roots.splice(0)) rmSync(root, { recursive: true, force: true });
});

describe("intake-check keeps what it checked before", () => {
  it("passes a batch the intake agent wrote", () => {
    expect(intakeProblems(batch())).toEqual([]);
    expect(recordChecks(batch())).toEqual([]);
  });

  it("passes the batch of the intake agent's dry run on its fixtures", async () => {
    const root = mkdtempSync(join(tmpdir(), "intake-check-"));
    roots.push(root);
    const result = await main(["--dry-run", "--store-dir", "tests/agents-intake-fixtures/entities", "--root", root, "--no-store-checks"], {},
      { now: () => new Date("2026-11-19T09:00:00Z"), log: () => {} });
    const written = readFileSync(join(root, result.batchDir, "batch.jsonl"), "utf8").trim().split("\n").map((l) => JSON.parse(l));
    expect(written.length).toBe(4);
    expect(intakeProblems(written)).toEqual([]);
    expect(recordChecks(written)).toEqual([]);
  });

  it("still reports a model without entity_level through release validation", () => {
    const records = withModel((m) => delete m.attributes.entity_level);
    expect(intakeProblems(records).some((p) => p.includes("Model needs explicit entity_level"))).toBe(true);
  });
});

describe("per-record checks", () => {
  it("controlled values must be concepts of their vocabulary", () => {
    const records = withModel((m) => {
      (m.facets as Record<string, string[]>).areas = ["single-cell", "not-an-area"];
      m.attributes.entity_level = "galaxy";
    });
    expect(recordChecks(records)).toEqual([
      `${MODEL}: facets.areas "not-an-area" is not a concept in the area vocabulary`,
      `${MODEL}: attributes.entity_level "galaxy" is not a concept in the entity-level vocabulary`,
    ]);
    expect(intakeProblems(records)).toContain(`${MODEL}: facets.areas "not-an-area" is not a concept in the area vocabulary`);
  });

  it("an ID already in the store is refused, unless the record is a change to it", () => {
    const ids = new Set([MODEL]);
    expect(recordChecks(batch(), new Map(), { ids: new Set() })).toEqual([]);
    expect(recordChecks(batch(), new Map(), { ids })).toEqual([`${MODEL}: already in the store; records add only adds new records`]);
    expect(recordChecks(batch(), new Map(), { ids, changed: new Set([MODEL]) })).toEqual([]);
    expect(recordChecks(batch(), new Map(), { ids: new Set(["another-record"]), changed: new Set([MODEL]) })).toEqual([
      `${MODEL}: a change to a record the store does not hold`,
    ]);
  });

  it("an ID may appear once in the batch", () => {
    const records = batch();
    expect(recordChecks([...records, records[1]])).toEqual([
      `${SOURCE}: the batch holds this ID 2 times`,
      `${SOURCE}: the batch holds this ID 2 times`,
    ]);
  });

  it("a source is listed once and is a source record in the batch or the store", () => {
    const stored = new Map([["stored-source", { kind: "source" }], ["stored-model", { kind: "model" }]]);
    const cite = (ids: string[]) => withModel((m) => (m.source_ids = ids));
    expect(recordChecks(cite([SOURCE, "stored-source"]), stored, { ids: new Set(stored.keys()) })).toEqual([]);
    expect(recordChecks(cite([SOURCE, SOURCE]), stored)).toEqual([`${MODEL}: source_ids[1] ${SOURCE} is listed twice`]);
    expect(recordChecks(cite(["stored-model"]), stored)).toEqual([`${MODEL}: source_ids[0] stored-model is a model, not a source`]);
    expect(recordChecks(cite(["stored-result"]), stored, { ids: new Set(["stored-result"]) })).toEqual([
      `${MODEL}: source_ids[0] stored-result is a stored evidence record, not a source`,
    ]);
    expect(recordChecks(cite(["nowhere"]), stored, { ids: new Set(stored.keys()) })).toEqual([
      `${MODEL}: source_ids[0] nowhere is neither in the batch nor in the store`,
    ]);
    // Without the store's IDs a source it may hold is not reported.
    expect(recordChecks(cite(["nowhere"]), stored)).toEqual([]);
  });

  it("a link to another record of the batch is one the relation rules allow", () => {
    const variant = (target: string) => {
      const records = batch();
      const model = records.find((r) => r.id === MODEL)!;
      return [...records, { ...model, id: "intake-check-test-variant", links: [{ relation: "variant_of", target_id: target }] }];
    };
    expect(recordChecks(variant(MODEL))).toEqual([]);
    expect(recordChecks(variant(SOURCE))).toEqual([
      `intake-check-test-variant: links[0] relation variant_of cannot link a model to a source (${SOURCE})`,
    ]);
  });

  it("a link is listed once and does not point to its own record", () => {
    const link = (links: { relation: string; target_id: string }[]) => withModel((m) => (m.links = links));
    expect(recordChecks(link([{ relation: "variant_of", target_id: "a" }, { relation: "family", target_id: "a" }]))).toEqual([]);
    expect(recordChecks(link([{ relation: "variant_of", target_id: "a" }, { relation: "variant_of", target_id: "a" }]))).toEqual([
      `${MODEL}: links[1] variant_of to a is listed twice`,
    ]);
    expect(recordChecks(link([{ relation: "variant_of", target_id: MODEL }]))).toEqual([`${MODEL}: links[0] variant_of links the record to itself`]);
  });

  it("numbers JSON carries exactly and text without lone surrogates", () => {
    expect(valueProblems(JSON.parse('{"a": [9007199254740991, -9007199254740991, 1.5e300, 1e21, "\\ud83e\\uddec"]}'))).toEqual([]);
    expect(valueProblems(JSON.parse('{"a": [9007199254740993, 1e400, "\\ud800 x"], "\\udc00": 1}'))).toEqual([
      "a[0]: integer 9007199254740992 is outside the range JSON numbers carry exactly (2^53)",
      "a[1]: Infinity is not a finite number",
      "a[2]: text holds a lone surrogate",
      "\udc00: text holds a lone surrogate",
    ]);
    const records = withModel((m) => (m.attributes.parameter_count = 2 ** 60));
    expect(recordChecks(records)).toEqual([
      `${MODEL}: attributes/parameter_count: integer ${2 ** 60} is outside the range JSON numbers carry exactly (2^53)`,
    ]);
  });
});

describe("problems by record", () => {
  it("groups problems under the record they name and keeps the rest for the batch", () => {
    const records = batch();
    const grouped = problemsByRecord(records, [`${MODEL}: one`, `${SOURCE}: two`, `${MODEL}-other: three`, "release validation: four"]);
    expect(grouped).toEqual({ records: { [MODEL]: ["one"], [SOURCE]: ["two"] }, batch: [`${MODEL}-other: three`, "release validation: four"] });
    expect(problemsByRecord(records, [])).toEqual({ records: { [MODEL]: [], [SOURCE]: [] }, batch: [] });
  });

  it("--json prints them, and the store's IDs refuse a record it already holds", async () => {
    const dir = mkdtempSync(join(tmpdir(), "intake-check-"));
    roots.push(dir);
    const file = join(dir, "batch.jsonl");
    // The model under an ID the store does not hold; its source as merged, so already stored.
    writeFileSync(file, readFileSync("tests/agents-intake-refresh-fixtures/batch.jsonl", "utf8").replaceAll(`"${MODEL}"`, '"intake-check-test-model"'));
    const { stdout: out, status } = asProcess(await runScript("scripts/agents/intake-check.ts", { args: ["--json", file] }));
    expect(status).toBe(1);
    expect(JSON.parse(out)).toEqual({
      records: { "intake-check-test-model": [], [SOURCE]: ["already in the store; records add only adds new records"] },
      batch: [],
    });
  });

  it("refuses promoted kinds in default mode, and verifies spans strictly under --promoted", async () => {
    const root = mkdtempSync(join(tmpdir(), "intake-check-promoted-"));
    roots.push(root);
    const promotedSource = "intake-check-promoted-source";
    const otherSource = "intake-check-other-source";
    const promotedCfg = "configuration-00000000000000000001";
    const promotedProto = "protocol-00000000000000000001";
    const promotedSubset = "dataset-subset-0000000000000001";
    const promotedEval = "evaluation-00000000000000000001";
    const promotedResult = "result-00000000000000000001";

    const html = "<!doctype html><html><body><table><thead><tr><th>Model</th><th>AUROC</th></tr></thead><tbody><tr><td>SynthDNA-Base</td><td>0.912</td></tr></tbody></table></body></html>";
    const rawBytes = Buffer.from(html, "utf8");
    const { key: objSha } = putObject(rawBytes, root);
    const row: ManifestRow = {
      sha256: objSha,
      bytes: rawBytes.length,
      media_type: "text/html",
      layer: "exact-bytes",
      origin: "https://example.org/promoted.html",
      requested_url: null,
      first_seen_at: "2026-12-01T00:00:00Z",
      store: "r2",
      mirrors: [],
      visibility: "public",
      archive_tier: "t0-public",
      observed_licence: "CC-BY-4.0",
      exposure: "policy",
      derived_from: null,
      derivation: null,
      previous_path: null,
      source_ids: [promotedSource],
    };
    await upsertRow(row, root);
    const built = layersOfObject(row, rawBytes);
    writeRegistry(built.records, root);

    let layerText = "";
    let layerSha = "";
    const tree = layerOf(rawBytes, { mediaType: "text/html" });
    for (const { node } of walk(tree)) {
      if (node.layer) {
        layerText = node.layer.bytes.toString("utf8");
        layerSha = node.layer.output_sha256;
        break;
      }
    }
    const prefixText = layerText.slice(0, layerText.indexOf("0.912"));
    const cpStart = [...prefixText].length;
    const validSlice = sliceSpan(layerText, cpStart, cpStart + 5);

    const sourceRec = {
      ...batch().find((r) => r.id === SOURCE)!,
      id: promotedSource,
    };
    const validPromoted = (): Rec[] => [
      sourceRec,
      {
        id: promotedCfg,
        kind: "configuration",
        name: "SynthDNA-Base",
        description: "SynthDNA-Base; settings beyond the label are not extracted.",
        status: "needs_review",
        facets: {},
        source_ids: [promotedSource],
        links: [],
        attributes: {
          configuration_type: "reported_configuration",
          reported_name: "SynthDNA-Base",
          source_locator: "Table 1, row SynthDNA-Base",
          missing_metadata: { checkpoint_revision: { reason: "unextracted" }, parameters: { reason: "unextracted" } },
        },
      },
      {
        id: promotedProto,
        kind: "protocol",
        name: "Table 1: Enhancer classification",
        description: "Classification protocol for synthetic enhancers.",
        status: "needs_review",
        facets: {},
        source_ids: [promotedSource],
        links: [],
        attributes: {
          protocol: "Classification protocol for synthetic enhancers",
          pipeline_table: { created_from: "single_table", matched_to_shared_task: false, source_id: promotedSource, table_index: 0 },
          source_locator: "Table 1",
          task_link_exemption: "Created automatically by kb/promote.py from one table; not matched to any shared task.",
        },
      },
      {
        id: promotedSubset,
        kind: "dataset_subset",
        name: "Table 1 synthetic split",
        description: "Source-defined evaluation cohort for Table 1.",
        status: "needs_review",
        facets: {},
        source_ids: [promotedSource],
        links: [],
        attributes: {
          source_locator: "Table 1",
          missing_metadata: { split_manifest: { reason: "unextracted" } },
        },
      },
      {
        id: promotedEval,
        kind: "evaluation",
        name: "SynthDNA-Base: Table 1",
        description: "Evaluation of SynthDNA-Base under Table 1.",
        status: "needs_review",
        facets: {},
        source_ids: [promotedSource],
        links: [
          { relation: "assessment", target_id: promotedProto },
          { relation: "data", target_id: promotedSubset },
          { relation: "system", target_id: promotedCfg },
        ],
        attributes: {
          comparison: { protocol_id: promotedProto },
          origin: "unreported",
          protocol: "Table 1: Enhancer classification",
          source_locator: "Table 1",
          missing_metadata: {
            budget: { reason: "unreported" },
            checkpoint_revision: { reason: "unextracted" },
            split_manifest: { reason: "unextracted" },
          },
        },
      },
      {
        id: promotedResult,
        kind: "result",
        name: "SynthDNA-Base: AUROC on Table 1",
        description: "Promoted numeric cell 0.912 for auroc.",
        status: "needs_review",
        facets: {},
        source_ids: [promotedSource],
        links: [{ relation: "evaluation", target_id: promotedEval }],
        attributes: {
          candidate_id: "75b33dbd0e027d67",
          metric: "auroc",
          metric_direction: "higher",
          numeric_value: "0.912",
          printed_value: "0.912",
          source_locator: "Table 1, row SynthDNA-Base, column AUROC",
          span: {
            layer_sha256: layerSha,
            start: validSlice.start,
            end: validSlice.end,
            byte_start: validSlice.byte_start,
            byte_end: validSlice.byte_end,
            exact: validSlice.exact,
            prefix: "SynthDNA-Base ",
            suffix: "",
          },
          unit: "fraction",
          missing_metadata: {
            checkpoint_revision: { reason: "unextracted" },
            eligible_count: { reason: "unextracted" },
            reported_population: { reason: "unextracted" },
            scored_count: { reason: "unreported" },
            uncertainty: { reason: "unextracted" },
          },
        },
      },
    ];

    // Default mode rejects all promoted kinds identically to main.
    const defaultProblems = intakeProblems(validPromoted(), []);
    expect(defaultProblems.some((p) => p.includes(promotedCfg) && p.includes("not an entity the intake agent may add"))).toBe(true);
    expect(defaultProblems.some((p) => p.includes(promotedProto) && p.includes("not an entity the intake agent may add"))).toBe(true);
    expect(defaultProblems.some((p) => p.includes(promotedEval) && p.includes("not an entity the intake agent may add"))).toBe(true);
    expect(defaultProblems.some((p) => p.includes(promotedResult) && p.includes("not an entity the intake agent may add"))).toBe(true);

    // Promoted mode accepts a valid promoted batch bound to registered layer bytes.
    expect(intakeProblems(validPromoted(), [], new Map(), {}, { allowPromoted: true, root })).toEqual([]);
    expect(verifyResultSpan(validPromoted().find((r) => r.id === promotedResult)!, root)).toBeNull();

    // Missing span fails.
    const missingSpan = validPromoted().map((r) => {
      if (r.id !== promotedResult) return r;
      const attrs = { ...(r.attributes as Record<string, unknown>) };
      delete attrs.span;
      return { ...r, attributes: attrs };
    }) as Rec[];
    expect(intakeProblems(missingSpan, [], new Map(), {}, { allowPromoted: true, root }).length).toBeGreaterThan(0);

    // Wrong layer_sha256 fails.
    const wrongHash = validPromoted().map((r) => {
      if (r.id !== promotedResult) return r;
      const span = { ...(r.attributes.span as Record<string, unknown>), layer_sha256: "f".repeat(64) };
      return { ...r, attributes: { ...r.attributes, span } };
    }) as Rec[];
    expect(intakeProblems(wrongHash, [], new Map(), {}, { allowPromoted: true, root }).some((p) => p.includes("not registered"))).toBe(true);

    // Layer belonging to a different source_id fails.
    const wrongSource = validPromoted().map((r) =>
      r.id === promotedResult ? { ...r, source_ids: [otherSource] } : r,
    ) as Rec[];
    wrongSource.push({ ...sourceRec, id: otherSource });
    expect(intakeProblems(wrongSource, [], new Map(), {}, { allowPromoted: true, root }).some((p) => p.includes("not registered"))).toBe(true);

    // Shifted byte offsets fail in verifyResultSpan (while preserving byteSpan >= codePointSpan).
    const wrongByteOffsets = validPromoted().map((r) => {
      if (r.id !== promotedResult) return r;
      const span = {
        ...(r.attributes.span as Record<string, unknown>),
        byte_start: validSlice.byte_start + 1,
        byte_end: validSlice.byte_end + 1,
      };
      return { ...r, attributes: { ...r.attributes, span } };
    }) as Rec[];
    expect(intakeProblems(wrongByteOffsets, [], new Map(), {}, { allowPromoted: true, root }).some((p) => p.includes("byte offsets"))).toBe(true);

    // Shifted code point offsets fail exact slice match.
    const wrongCpOffsets = validPromoted().map((r) => {
      if (r.id !== promotedResult) return r;
      const span = {
        ...(r.attributes.span as Record<string, unknown>),
        start: validSlice.start + 1,
        end: validSlice.end + 1,
        byte_start: validSlice.byte_start + 1,
        byte_end: validSlice.byte_end + 1,
      };
      return { ...r, attributes: { ...r.attributes, span } };
    }) as Rec[];
    expect(intakeProblems(wrongCpOffsets, [], new Map(), {}, { allowPromoted: true, root }).some((p) => p.includes("does not match layer slice"))).toBe(true);

    // Text mismatch between slice and printed_value / span.exact fails.
    const textMismatch = validPromoted().map((r) => {
      if (r.id !== promotedResult) return r;
      return { ...r, attributes: { ...r.attributes, printed_value: "0.999" } };
    }) as Rec[];
    expect(intakeProblems(textMismatch, [], new Map(), {}, { allowPromoted: true, root }).some((p) => p.includes("printed_value"))).toBe(true);

    // Non-needs_review status fails.
    const checkedResult = validPromoted().map((r) =>
      r.id === promotedResult ? { ...r, status: "source_checked" } : r,
    ) as Rec[];
    expect(intakeProblems(checkedResult, [], new Map(), {}, { allowPromoted: true, root }).some((p) => p.includes("promoted result"))).toBe(true);

    // Bare evaluation without result fails even with --promoted.
    const bareEval = validPromoted().filter((r) => r.id !== promotedResult);
    expect(intakeProblems(bareEval, [], new Map(), {}, { allowPromoted: true, root }).some((p) => p.includes("promoted evaluation"))).toBe(true);

    // CLI passes with --promoted --root and fails without --promoted.
    const batchFile = join(root, "promoted.jsonl");
    writeFileSync(batchFile, validPromoted().map((r) => JSON.stringify(r)).join("\n") + "\n");
    expect(asProcess(await runScript("scripts/agents/intake-check.ts", { args: ["--promoted", "--root", root, batchFile] })).status).toBe(0);
    expect(asProcess(await runScript("scripts/agents/intake-check.ts", { args: ["--root", root, batchFile] })).status).toBe(1);

    // A result that cannot be checked at all says which part is missing.
    const result = () => validPromoted().find((r) => r.id === promotedResult)!;
    const withAttributes = (attributes: Record<string, unknown>): Rec => ({ ...result(), attributes: { ...result().attributes, ...attributes } });
    const span = result().attributes.span as Record<string, unknown>;
    expect(verifyResultSpan(withAttributes({ span: { ...span, layer_sha256: "short" } }), root)).toBe("promoted result requires a valid span");
    expect(verifyResultSpan(withAttributes({ printed_value: "" }), root)).toBe("promoted result requires a non-empty printed_value");
    expect(verifyResultSpan({ ...result(), source_ids: undefined }, root)).toBe("promoted result requires source_ids");
    // A span past the end of the layer.
    expect(verifyResultSpan(withAttributes({ span: { ...span, start: 100000, end: 100005, byte_start: 100000, byte_end: 100005 } }), root)).toMatch(/^span \[100000, 100005\) out of range for layer /);
    // The registry names a layer whose object the archive index does not list, cannot read, or no longer gives that layer.
    const cache = () => createSpanVerifyCache(root);
    const unlisted = cache();
    unlisted.manifest = new Map();
    expect(verifyResultSpan(result(), root, unlisted)).toBe(`object ${objSha} for span layer ${layerSha} is missing from archive manifest`);
    const elsewhere = "e".repeat(64);
    const unread = cache();
    unread.registry = unread.registry.map((entry) => ({ ...entry, object_sha256: elsewhere }));
    unread.manifest = new Map([[elsewhere, row]]);
    expect(verifyResultSpan(result(), root, unread)).toMatch(new RegExp(`^cannot read archived object ${elsewhere}: `));
    const otherLayer = "f".repeat(64);
    const moved = cache();
    moved.registry = moved.registry.map((entry) => ({ ...entry, layer_sha256: otherLayer }));
    expect(verifyResultSpan(withAttributes({ span: { ...span, layer_sha256: otherLayer } }), root, moved)).toBe(`re-deriving object ${objSha} did not reproduce layer ${otherLayer}`);
    // Whatever reading the object throws is reported, not raised: here the index row cannot give its media type.
    const broken = cache();
    broken.manifest = new Map([[objSha, Object.defineProperty({ ...row }, "media_type", { get: () => { throw new Error("row is damaged"); } })]]);
    expect(verifyResultSpan(result(), root, broken)).toBe(`cannot derive layer ${layerSha} from object ${objSha}: row is damaged`);
    // A kind that is neither an entity nor one the pipeline promotes stays refused.
    const claim = { ...sourceRec, id: "claim-0001", kind: "claim" } as Rec;
    expect(intakeProblems([...validPromoted(), claim], [], new Map(), {}, { allowPromoted: true, root })).toContain("claim-0001: kind claim is not an entity the intake agent may add");

    // Promoted resource metrics may never carry unit 'unitless'.
    const unitlessResource = validPromoted().map((r) => {
      if (r.id !== promotedResult) return r;
      return {
        ...r,
        attributes: { ...r.attributes, metric: "runtime", unit: "unitless", metric_direction: "lower" },
      };
    }) as Rec[];
    expect(
      intakeProblems(unitlessResource, [], new Map(), {}, { allowPromoted: true, root }).some((p) =>
        p.includes("must not have unit 'unitless'"),
      ),
    ).toBe(true);
  });

  it("enforces store-wide that no resource-metric result carries unit 'unitless'", () => {
    const files: string[] = [];
    const collect = (dir: string) => {
      for (const entry of readdirSync(dir, { withFileTypes: true })) {
        const full = join(dir, entry.name);
        if (entry.isDirectory()) collect(full);
        else if (entry.name.endsWith(".jsonl")) files.push(full);
      }
    };
    collect("data/evidence/results");
    collect("data/omics");
    const violations: string[] = [];
    for (const file of files) {
      for (const line of readFileSync(file, "utf8").split("\n")) {
        if (!line.includes('"unitless"') || !line.includes('"result"')) continue;
        const rec = JSON.parse(line) as Partial<Rec>;
        if (rec.kind !== "result") continue;
        const metric = String(rec.attributes?.metric ?? "");
        const unit = String(rec.attributes?.unit ?? "");
        if (RESOURCE_METRICS.has(metric) && unit === "unitless") violations.push(`${file}:${rec.id}:${metric}`);
      }
    }
    expect(violations).toEqual([]);
  });
});

describe("links from a batch to records the store holds", () => {
  const stored = new Map([
    ["stored-model", { kind: "model" }],
    ["stored-benchmark", { kind: "benchmark" }],
    ["stored-baseline", { kind: "baseline" }],
    ["stored-dataset", { kind: "dataset" }],
    ["stored-evaluation", { kind: "evaluation" }],
  ]);
  const linked = (links: { relation: string; target_id: string }[]) => withModel((model) => {
    model.links = links;
  });

  it("passes links the relation rules allow, with the stored record stood in for by its kind", () => {
    const records = linked([
      { relation: "family", target_id: "stored-model" },
      { relation: "applicable_to", target_id: "stored-benchmark" },
      { relation: "supersedes", target_id: "stored-baseline" },
      { relation: "supersedes", target_id: "stored-dataset" },
      { relation: "supersedes", target_id: "stored-evaluation" },
      { relation: "source", target_id: "stored-source" },
    ]);
    const source = { ...batch().find((r) => r.id === SOURCE)!, id: "stored-source" };
    expect(releaseProblems(records, [source], new Map([...stored, ["stored-source", { kind: "source" }]]))).toEqual([]);
  });

  it("names a link to a record in neither place, and a relation the kinds do not allow", () => {
    expect(releaseProblems(linked([{ relation: "family", target_id: "nowhere" }, { relation: "uses_data", target_id: "stored-dataset" }]), [], stored)).toEqual([
      `${MODEL}: link family to nowhere, which is neither in the batch nor in the store`,
      `${MODEL}: relation uses_data cannot link a model to a dataset (stored-dataset)`,
    ]);
  });

  it("reports what release validation refuses outside the record schema", () => {
    const benchmark = withModel((model) => {
      model.kind = "benchmark";
      model.attributes = { ...model.attributes, entity_level: "task" };
    });
    expect(releaseProblems(benchmark)).toEqual(["release validation: Benchmarks must be top-level suites or challenges"]);
  });
});

describe("intake-check as a command", () => {
  const run = async (args: string[]) => asProcess(await runScript("scripts/agents/intake-check.ts", { args }));

  it("asks for a folder after --root and for at least one file", async () => {
    const noRoot = await run(["--root"]);
    expect(noRoot.status).toBe(1);
    expect(noRoot.stderr).toContain("--root requires a directory argument");
    const noFile = await run(["--json"]);
    expect(noFile.status).toBe(1);
    expect(noFile.stderr).toContain("Usage: npx tsx scripts/agents/intake-check.ts");
  });

  it("checks the record of a changes line as a change to a stored record", async () => {
    const dir = mkdtempSync(join(tmpdir(), "intake-check-"));
    roots.push(dir);
    const file = join(dir, "changes.jsonl");
    const source = batch().find((r) => r.id === SOURCE)!;
    writeFileSync(file, `${JSON.stringify({ id: SOURCE, base_sha256: "a".repeat(64), sha256: "b".repeat(64), record: source })}\n`);
    const changed = await run(["--json", file]);
    expect(JSON.parse(changed.stdout).records[SOURCE]).toEqual([]);
    expect(changed.status).toBe(0);
    // The same record as a batch line is a new record, which the store already holds.
    writeFileSync(file, `${JSON.stringify(source)}\n`);
    expect((await run([file])).status).toBe(1);
  });
});
