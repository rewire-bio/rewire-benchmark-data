import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { intakeProblems, problemsByRecord, recordChecks, valueProblems } from "../scripts/agents/intake-check";
import { main } from "../scripts/agents/intake.mjs";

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

  it("--json prints them, and the store's IDs refuse a record it already holds", () => {
    const dir = mkdtempSync(join(tmpdir(), "intake-check-"));
    roots.push(dir);
    const file = join(dir, "batch.jsonl");
    // The model under an ID the store does not hold; its source as merged, so already stored.
    writeFileSync(file, readFileSync("tests/agents-intake-refresh-fixtures/batch.jsonl", "utf8").replaceAll(`"${MODEL}"`, '"intake-check-test-model"'));
    let out = "";
    let status = 0;
    try {
      out = execFileSync("npx", ["tsx", "scripts/agents/intake-check.ts", "--json", file], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] });
    } catch (error) {
      ({ stdout: out, status } = error as { stdout: string; status: number });
    }
    expect(status).toBe(1);
    expect(JSON.parse(out)).toEqual({
      records: { "intake-check-test-model": [], [SOURCE]: ["already in the store; records add only adds new records"] },
      batch: [],
    });
  });

  it("accepts promoted evaluations and results with span + candidate_id, while still refusing bare ones", () => {
    const promotedSource = "intake-check-promoted-source";
    const promotedCfg = "configuration-00000000000000000001";
    const promotedProto = "protocol-00000000000000000001";
    const promotedSubset = "dataset-subset-0000000000000001";
    const promotedEval = "evaluation-00000000000000000001";
    const promotedResult = "result-00000000000000000001";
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
            layer_sha256: "f".repeat(64),
            start: 100,
            end: 105,
            byte_start: 100,
            byte_end: 105,
            exact: "0.912",
            prefix: "SynthDNA-Base ",
            suffix: " 0.874",
          },
          unit: "unitless",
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

    expect(intakeProblems(validPromoted(), new Set())).toEqual([]);

    const missingSpan = validPromoted().map((r) => {
      if (r.id !== promotedResult) return r;
      const attrs = { ...(r.attributes as Record<string, unknown>) };
      delete attrs.span;
      return { ...r, attributes: attrs };
    }) as Rec[];
    expect(intakeProblems(missingSpan, new Set()).length).toBeGreaterThan(0);

    const reviewedResult = validPromoted().map((r) =>
      r.id === promotedResult ? { ...r, status: "reviewed" } : r,
    ) as Rec[];
    expect(intakeProblems(reviewedResult, new Set()).some((p) => p.includes("promoted result") || p.includes("must not contain"))).toBe(true);

    const bareEval = validPromoted()
      .filter((r) => r.id !== promotedResult)
      .map((r) => r);
    expect(intakeProblems(bareEval, new Set()).some((p) => p.includes("evaluation") || p.includes("must not contain"))).toBe(true);
  });
});
