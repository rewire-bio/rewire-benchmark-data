import { execFileSync } from "node:child_process";
import { describe, expect, it } from "vitest";
import { publicRecords, type RecordEntry } from "../scripts/omics/schema";
import { currentRecords } from "../shared/omics/current";
import { buildUseCaseArtifact, deriveUseCaseInputs } from "../shared/omics/use-cases";
import { fixture } from "./fixtures/catalogue";

function rec(
  id: string,
  kind: RecordEntry["kind"],
  status: RecordEntry["status"],
  links: RecordEntry["links"] = [],
  source_ids: string[] = kind === "source" ? [] : ["src-1"],
): RecordEntry {
  return {
    id,
    kind,
    name: id,
    description: "Test record.",
    status,
    facets: { areas: ["genomics"] },
    source_ids,
    links,
    attributes: {},
  };
}

function promotedBatch(resultStatus: RecordEntry["status"] = "needs_review"): RecordEntry[] {
  return [
    rec("src-1", "source", "source_checked"),
    rec("prot-1", "protocol", "needs_review"),
    rec("sub-1", "dataset_subset", "needs_review", [{ relation: "used_in", target_id: "prot-1" }]),
    rec("cfg-1", "configuration", "needs_review"),
    rec("eval-1", "evaluation", "needs_review", [
      { relation: "system", target_id: "cfg-1" },
      { relation: "assessment", target_id: "prot-1" },
      { relation: "data", target_id: "sub-1" },
    ]),
    rec("res-1", "result", resultStatus, [{ relation: "evaluation", target_id: "eval-1" }]),
  ];
}

function pythonPublicIds(records: RecordEntry[], unchecked = false): string[] {
  const payload = JSON.stringify({
    rows: records.map((r) => [r.id, r.kind, r.name, r.status]),
    sources: records.flatMap((r) => r.source_ids.map((s) => [r.id, s])),
    links: records.flatMap((r) => r.links.map((l) => [r.id, l.relation, l.target_id])),
    unchecked,
  });
  const out = execFileSync(
    "python3",
    [
      "-c",
      "import json, sys; sys.path.insert(0, 'kb'); from queries import public_ids; d = json.load(sys.stdin); print(json.dumps(sorted(public_ids(d['rows'], d['sources'], d['links'], unchecked=d['unchecked']))))",
    ],
    { input: payload, encoding: "utf8" },
  );
  return JSON.parse(out) as string[];
}

describe("publicRecords", () => {
  it("keeps a promoted-shaped needs_review batch out until a result is checked", () => {
    expect(publicRecords(promotedBatch("needs_review")).map((r) => r.id)).toEqual(["src-1"]);
    expect(publicRecords(promotedBatch("source_checked")).map((r) => r.id)).toEqual([
      "src-1",
      "prot-1",
      "sub-1",
      "cfg-1",
      "eval-1",
      "res-1",
    ]);
  });

  it("handles disputed results, mixed results, and non-promoted kinds", () => {
    expect(publicRecords(promotedBatch("disputed")).map((r) => r.id)).toEqual(["src-1"]);

    const mixed = [
      ...promotedBatch("needs_review"),
      rec("res-2", "result", "source_checked", [{ relation: "evaluation", target_id: "eval-1" }]),
    ];
    expect(publicRecords(mixed).map((r) => r.id)).toEqual([
      "src-1",
      "prot-1",
      "sub-1",
      "cfg-1",
      "eval-1",
      "res-2",
    ]);

    const otherKinds = [
      rec("src-1", "source", "source_checked"),
      rec("mod-1", "model", "needs_review"),
      rec("ds-1", "dataset", "needs_review"),
      rec("base-1", "baseline", "needs_review", [{ relation: "implemented_by", target_id: "mod-1" }]),
      rec("clm-1", "claim", "needs_review", [{ relation: "subject", target_id: "mod-1" }]),
      rec("uc-1", "use_case", "needs_review"),
    ];
    expect(publicRecords(otherKinds).map((r) => r.id)).toEqual([
      "src-1",
      "mod-1",
      "ds-1",
      "base-1",
      "clm-1",
      "uc-1",
    ]);
  });

  it("keeps a dataset or benchmark the pipeline wrote only while a public evaluation or part rests on it", () => {
    // rule R11
    const written = (resultStatus: RecordEntry["status"]): RecordEntry[] => {
      const batch = promotedBatch(resultStatus);
      batch[1].links = [{ relation: "part_of", target_id: "intake-benchmark-b" }];
      batch[2].links.push({ relation: "part_of", target_id: "intake-dataset-a" });
      batch[2].links.push({ relation: "used_in", target_id: "intake-benchmark-f" });
      return [
        ...batch,
        rec("intake-dataset-a", "dataset", "needs_review"),
        rec("intake-benchmark-b", "benchmark", "needs_review"),
        rec("intake-dataset-c", "dataset", "needs_review"),
        rec("intake-subset-d", "dataset_subset", "needs_review", [
          { relation: "part_of", target_id: "intake-dataset-c" },
          { relation: "used_in", target_id: "intake-benchmark-g" },
        ]),
        rec("intake-benchmark-f", "benchmark", "needs_review"),
        rec("intake-benchmark-g", "benchmark", "needs_review"),
        rec("dataset-e", "dataset", "needs_review"),
      ];
    };
    const checked = written("source_checked");
    expect(publicRecords(checked).map((r) => r.id).sort()).toEqual(
      ["src-1", "prot-1", "sub-1", "cfg-1", "eval-1", "res-1", "intake-dataset-a", "intake-benchmark-b", "dataset-e", "intake-benchmark-f"].sort(),
    );
    expect(publicRecords(checked).map((r) => r.id).sort()).toEqual(pythonPublicIds(checked));
    const unchecked = written("needs_review");
    expect(publicRecords(unchecked).map((r) => r.id).sort()).toEqual(["dataset-e", "src-1"]);
    expect(publicRecords(unchecked).map((r) => r.id).sort()).toEqual(pythonPublicIds(unchecked));
  });

  it("matches kb/queries.py public_ids on the fixture store", () => {
    const baseFixture = currentRecords(fixture().records) as RecordEntry[];
    const tsIds = publicRecords(baseFixture).map((r) => r.id).sort();
    expect(tsIds).toEqual(pythonPublicIds(baseFixture));

    const combined: RecordEntry[] = [
      ...baseFixture,
      ...promotedBatch("needs_review"),
      rec("src-bad", "source", "disputed"),
      rec("res-bad-src", "result", "source_checked", [{ relation: "evaluation", target_id: "eval-2" }], ["src-bad"]),
      rec("eval-2", "evaluation", "needs_review", [
        { relation: "system", target_id: "cfg-2" },
        { relation: "assessment", target_id: "prot-2" },
        { relation: "data", target_id: "sub-2" },
      ]),
      rec("cfg-2", "configuration", "needs_review"),
      rec("prot-2", "protocol", "needs_review"),
      rec("sub-2", "dataset_subset", "needs_review"),
    ];
    const combinedTsIds = publicRecords(combined).map((r) => r.id).sort();
    expect(combinedTsIds).toEqual(pythonPublicIds(combined));
    expect(combinedTsIds).not.toContain("eval-1");
    expect(combinedTsIds).not.toContain("cfg-1");
    expect(combinedTsIds).not.toContain("prot-1");
    expect(combinedTsIds).not.toContain("sub-1");
    expect(combinedTsIds).not.toContain("res-1");
    expect(combinedTsIds).not.toContain("eval-2");
    expect(combinedTsIds).not.toContain("cfg-2");
    expect(combinedTsIds).not.toContain("prot-2");
    expect(combinedTsIds).not.toContain("sub-2");
  });

  it("holds a result the pipeline wrote, and what it rests on, in the record file and the graph", () => {
    const batch = promotedBatch("needs_review");
    const all = publicRecords(batch, { unchecked: true }).map((r) => r.id).sort();
    expect(all).toEqual(["cfg-1", "eval-1", "prot-1", "res-1", "src-1", "sub-1"]);
    expect(all).toEqual(pythonPublicIds(batch, true));
    expect(publicRecords(promotedBatch("disputed"), { unchecked: true }).map((r) => r.id)).toEqual(["src-1"]);
    const store = currentRecords(fixture().records) as RecordEntry[];
    const wide = publicRecords([...store, ...batch], { unchecked: true }).map((r) => r.id).sort();
    expect(wide).toEqual(pythonPublicIds([...store, ...batch], true));
  });

  it("changes nothing a board, a use-case claim or a judgement reads when unchecked records are added", () => {
    const store = currentRecords(fixture().records) as RecordEntry[];
    const before = publicRecords(store);
    const after = publicRecords([...store, ...promotedBatch("needs_review")]);
    expect(after.map((r) => r.id).filter((id) => id !== "src-1")).toEqual(before.map((r) => r.id));
    const inputs = (published: RecordEntry[]) =>
      JSON.stringify(deriveUseCaseInputs({ records: store as never, published: published.filter((r) => r.id !== "src-1") as never }));
    expect(inputs(after)).toEqual(inputs(before));
  });

  it("keeps non-public needs_review evaluations out of draft use-case mappings", () => {
    const review = {
      method: ["automated-source-review"],
      reviewer_note: "fixture",
      reviewed_at: "2026-12-02T00:00:00Z",
      note: "Fixture review.",
    };
    const records: RecordEntry[] = [
      { ...rec("src-1", "source", "source_checked"), attributes: { url: "https://example.org/p", version: "1", retrieved_at: "2026-12-02" } },
      rec("prot-1", "protocol", "source_checked"),
      rec("ds-1", "dataset", "source_checked"),
      rec("cfg-pub", "configuration", "source_checked"),
      rec("eval-pub", "evaluation", "source_checked", [
        { relation: "system", target_id: "cfg-pub" },
        { relation: "assessment", target_id: "prot-1" },
        { relation: "data", target_id: "ds-1" },
      ]),
      rec("res-pub", "result", "source_checked", [{ relation: "evaluation", target_id: "eval-pub" }]),
      rec("cfg-nr", "configuration", "needs_review"),
      rec("eval-nr", "evaluation", "needs_review", [
        { relation: "system", target_id: "cfg-nr" },
        { relation: "assessment", target_id: "prot-1" },
        { relation: "data", target_id: "ds-1" },
      ]),
      rec("res-nr", "result", "needs_review", [{ relation: "evaluation", target_id: "eval-nr" }]),
      {
        ...rec("uc-1", "use_case", "source_checked", [{ relation: "assessed_by", target_id: "prot-1" }]),
        facets: { areas: ["genomics"], contexts: ["research"] },
        attributes: {
          slug: "test-uc",
          question: "Which model?",
          decision: "Rank",
          intended_users: ["Researchers"],
          inputs: ["seq"],
          output: "AUROC",
          setting: "Zero-shot",
          exclusions: [],
          clinical_scope: "Research",
          evidence_gaps: [],
          citation_locators: [{ source_id: "src-1", locator: "Section 1" }],
          review,
        },
      },
      {
        ...rec("clm-1", "claim", "needs_review", [{ relation: "subject", target_id: "uc-1" }]),
        attributes: {
          field: "links:assessed_by:prot-1",
          value: "prot-1",
          endpoint: "AUROC",
          relevance: "direct",
          rationale: "Draft mapping.",
          citation_locators: [{ source_id: "src-1", locator: "Table 1" }],
          reason: "Pending review.",
        },
      },
    ];
    const published = publicRecords(records);
    expect(published.map((r) => r.id)).not.toContain("eval-nr");
    const inputs = deriveUseCaseInputs({ records: records as never, published: published as never });
    expect(inputs.mappings[0].lifecycle).toBe("draft");
    expect(inputs.mappings[0].evaluation_ids).toEqual(["eval-pub"]);
    const artifact = buildUseCaseArtifact(
      { schema_version: "1.1", release_id: "2026-12-02-000000000000", released_at: "2026-12-02T00:00:00Z", records: published as never, coverage: {} },
      inputs,
    );
    expect(artifact.mappings[0].evaluation_ids).toEqual(["eval-pub"]);
  });
});
