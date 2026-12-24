import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { gzipSync } from "node:zlib";
import { expect, it } from "vitest";
import { asProcess, runScript } from "./helpers/run-script";

it("audits immutable inputs, classifies empty conditions and rejects broken references", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "rewire-display-audit-"));
  try {
    const record = {
      id: "example",
      kind: "protocol",
      name: "BEELINE Figure 2 · LI · {}",
      description: "Input conditions: {}.",
      attributes: {},
      links: [],
      source_ids: [],
    };
    const input = gzipSync(
      JSON.stringify({ release_id: "test", records: [record] }),
    );
    fs.writeFileSync(path.join(root, "catalogue.json.gz"), input);
    fs.writeFileSync(
      path.join(root, "evidence.jsonl.gz"),
      gzipSync(
        JSON.stringify({
          row_id: "row",
          record_id: "example",
          source_id: "",
          claim_id: "",
          source_url: "",
          artifact_url: "",
          extraction_artifact_url: "",
          field_path: "attributes.profile.gaps",
          value_json: '["Not reported"]',
        }) + "\n",
      ),
    );
    const run = async (output: string) =>
      asProcess(await runScript("scripts/omics/audit-display-data.mjs", { args: ["--release-dir", root, "--output", path.join(root, output)] }));
    expect((await run("first")).status).toBe(0);
    const summary = JSON.parse(
      fs.readFileSync(path.join(root, "first/summary.json"), "utf8"),
    );
    expect(summary.integrity_errors).toBe(0);
    expect(summary.records_with_presentation_cases).toBe(1);
    expect(summary.evidence_value_types.array).toBe(1);
    expect(fs.readFileSync(path.join(root, "catalogue.json.gz"))).toEqual(
      input,
    );
    expect((await run("first")).status).not.toBe(0);
    fs.writeFileSync(
      path.join(root, "catalogue.json.gz"),
      gzipSync(
        JSON.stringify({
          release_id: "test",
          records: [{ ...record, source_ids: ["missing-source"] }],
        }),
      ),
    );
    expect((await run("broken")).status).toBe(1);
    expect(
      JSON.parse(
        fs.readFileSync(path.join(root, "broken/findings.json"), "utf8"),
      ).integrity_issues[0].reason,
    ).toBe("dangling_source_id");
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

it("counts conditions, empty objects, undefined scores, address forms and every integrity fault of a release", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "rewire-display-audit-"));
  try {
    const base = { description: "", links: [], source_ids: [] };
    const result = (id: string, attributes: Record<string, unknown>) => ({ ...base, id, kind: "result", name: id, attributes: { printed_value: "0.9", metric: "AUROC", unit: "", numeric_value: 0.9, ...attributes } });
    const condition = '{"reference_network": "STRING", "gene_selection": "TFs + 500"}';
    const records = [
      { ...base, id: "protocol-a", kind: "protocol", name: `BEELINE 2020 Figure 2 · LI · {}: ${condition}`, attributes: { comparison: { inputs: "{}" }, notes: {}, recipe: { code: "print({})", shell: "echo []" }, review: { evidence: "The table prints {}." } } },
      { ...base, id: "source-a", kind: "source", name: "A source", attributes: { url: "https://example.org/a", artifact_url: "/files/a.pdf", website: "ftp://example.org/a", homepage_url: "has space", code_url: 7, data_url: null, other_url: "", missing_metadata: { licence_url: "unreported" }, bad_url: "https://" } },
      result("result-undefined", { printed_value: "undefined", numeric_value: null, undefined_reason: "No positive in the fold." }),
      result("result-text", { numeric_value: " 1.5e-3 " }),
      result("result-bad", { numeric_value: "about one", unit: 3 }),
      { ...base, id: "result-bare", kind: "result", name: "result-bare" },
      { ...base, id: "Bad ID", kind: "model", name: " ", description: 5, attributes: {}, links: [{ target_id: "nowhere" }] },
      { ...base, id: "source-a", kind: "source", name: "The same id again", attributes: {} },
    ];
    fs.writeFileSync(path.join(root, "catalogue.json.gz"), gzipSync(JSON.stringify({ release_id: "test", records })));
    const row = (extra: Record<string, unknown>) => JSON.stringify({ row_id: "row", record_id: "protocol-a", source_id: "", claim_id: "", source_url: "", artifact_url: "", extraction_artifact_url: "", field_path: "attributes.comparison.inputs", value_json: '"{}"', ...extra });
    fs.writeFileSync(path.join(root, "evidence.jsonl.gz"), gzipSync([
      row({}),
      "",
      row({ row_id: "narrative", field_path: "attributes.profile.gaps", value_json: '["Not reported"]', source_id: "source-a", source_title: " ", source_url: "https://example.org/a", artifact_url: "/files/a.pdf", extraction_artifact_url: "not a url" }),
      row({ row_id: "object", record_id: "not-in-release", field_path: "attributes.x", value_json: '{"a":1}', claim_id: "claim-nowhere" }),
      row({ row_id: "null", value_json: "null" }),
      row({ row_id: "untyped", value_json: 5 }),
      row({ row_id: "garbled", value_json: "{" }),
    ].join("\n") + "\n"));
    const out = path.join(root, "out");
    const run = asProcess(await runScript("scripts/omics/audit-display-data.mjs", { args: ["--release-dir", root, "--output", out] }));
    expect(run.status).toBe(1);
    const read = (name: string) => JSON.parse(fs.readFileSync(path.join(out, name), "utf8"));
    const summary = read("summary.json");
    expect(summary.condition_forms).toEqual({ "populated-condition": 1, "empty-condition": 1 });
    expect(summary.evidence_condition_forms).toEqual({ "empty-condition": 1 });
    expect(summary.empty_direct_attribute_objects).toBe(1);
    expect(summary.valid_undefined_scores).toBe(1);
    expect(summary.result_numeric_types).toEqual({ null: 1, string: 2, undefined: 1 });
    expect(summary.catalogue_url_counts).toEqual({ "valid-http": 1, "valid-root-relative": 1, "unsupported-scheme-or-relative": 1, "invalid-whitespace": 1, "invalid-type": 1, "missing-null": 1, "missing-empty": 1, "missing-metadata-note": 1, "invalid-url": 1 });
    expect(summary.evidence_value_types).toEqual({ string: 1, array: 1, object: 1, null: 1 });
    expect(summary.record_status_counts).toEqual({ "integrity-error": 5, "valid-undefined-measurement": 1, "no-targeted-presentation-pattern": 1 });
    const reasons = read("findings.json").integrity_issues.map((i: { reason: string }) => i.reason);
    for (const reason of [
      "duplicate_record_ids", "malformed_url_syntax", "invalid_numeric_value", "invalid_result_display_type", "invalid_display_field_type_or_empty_label", "invalid_record_id",
      "dangling_record_link", "dangling_evidence_record", "dangling_evidence_reference", "empty_linked_source_title", "invalid_typed_json: value_json is not a string",
    ]) expect(reasons).toContain(reason);
    expect(reasons.some((r: string) => r.startsWith("invalid_typed_json: ") && r !== "invalid_typed_json: value_json is not a string")).toBe(true);
    const kinds = new Set(read("candidate-hits.json").map((c: { classification: string }) => c.classification));
    expect([...kinds].sort()).toEqual(["candidate-requires-context", "known-condition-presentation", "literal-executable-instruction", "literal-source-audit-evidence", "valid-undefined-measurement"]);
    // An evidence address that is sound is counted and not listed.
    expect(read("urls.json").filter((u: { source: string }) => u.source === "evidence").map((u: { value: string }) => u.value)).toEqual(["not a url"]);
    expect(fs.readFileSync(path.join(out, "record-status.csv"), "utf8").split("\n")[0]).toBe('"id","kind","status","condition_strings","empty_attribute_objects","narrative_evidence_rows","structured_evidence_rows","valid_undefined_score","integrity_errors"');
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});
