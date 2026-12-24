import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { derivedTiers } from "../../scripts/omics/depth-tier";
import { readKind, writeKind } from "../../scripts/omics/records";
import { runScript } from "../helpers/run-script";

/** The depth-tier command on a store of seven records written here: one whose stored tier is
 * right, two that differ, one the rule cannot place, and a benchmark a genomic use case relies on. */
const made: string[] = [];
afterEach(() => {
  for (const dir of made.splice(0)) fs.rmSync(dir, { recursive: true, force: true });
});
const record = (kind: string, id: string, areas: string[], attributes: Record<string, unknown> = {}, links: { relation: string; target_id: string }[] = [], status = "source_checked") =>
  ({ id, kind, name: id, description: "", status, facets: { areas }, source_ids: [], links, attributes });
function store(): string {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "depth-tier-"));
  made.push(root);
  writeKind("model", [
    record("model", "model-dna", ["dna-genomes"], { depth_tier: 1 }),
    record("model", "model-protein", ["protein-function"], { depth_tier: 3 }),
    record("model", "model-unplaced", []),
  ], root);
  writeKind("method", [record("method", "method-cells", ["single-cell"])], root);
  writeKind("use_case", [record("use_case", "use-case-splicing", ["rna-transcriptomes"], { depth_tier: 1 })], root);
  writeKind("benchmark", [record("benchmark", "benchmark-cells", ["single-cell"], { depth_tier: 3 })], root);
  writeKind("protocol", [record("protocol", "protocol-held-out", [], {}, [{ relation: "part_of", target_id: "benchmark-cells" }])], root);
  writeKind("claim", [
    record("claim", "claim-relevant", [], { field: "links:assessed_by:protocol-held-out" }, [{ relation: "subject", target_id: "use-case-splicing" }]),
    record("claim", "claim-excluded", [], { field: "links:assessed_by:protocol-held-out" }, [{ relation: "subject", target_id: "use-case-splicing" }], "excluded"),
  ], root);
  return root;
}

describe("the depth-tier command", () => {
  it("derives each record's tier from its areas and from the use cases that rely on a benchmark", () => {
    const tiers = Object.fromEntries(derivedTiers(store()).map((row) => [row.record.id, row.tier]));
    expect(tiers).toEqual({ "model-dna": 1, "model-protein": 2, "model-unplaced": undefined, "method-cells": 3, "benchmark-cells": 1, "use-case-splicing": 1 });
  });

  it("check lists the records that differ from the rule and the ones it cannot place", async () => {
    const run = await runScript("scripts/omics/depth-tier.ts", { cwd: store(), args: ["check"] });
    expect(run.out.split("\n")).toEqual([
      "model-protein\tstored 3\trule 2",
      "method-cells\tstored none\trule 3",
      "benchmark-cells\tstored 3\trule 1",
      "model-unplaced\tno areas; set its depth tier by hand in scripts/omics/depth-tier.ts",
      "benchmark 1: 1",
      "method 3: 1",
      "model 1: 1",
      "model 2: 1",
      "model none: 1",
      "use_case 1: 1",
      "3 records differ from the rule; 1 cannot be placed.",
    ]);
    expect(run.code).toBeNull();
  });

  it("backfill writes the derived tier where it differs, and the changed IDs to the file named", async () => {
    const root = store();
    const before = fs.readFileSync(path.join(root, "data/entities/use-cases.jsonl"), "utf8");
    const run = await runScript("scripts/omics/depth-tier.ts", { cwd: root, args: ["backfill", "changed.txt"] });
    expect(run.out).toBe("Set the depth tier on 3 records; 1 cannot be placed. IDs in changed.txt.");
    expect(fs.readFileSync(path.join(root, "changed.txt"), "utf8")).toBe("benchmark-cells\nmethod-cells\nmodel-protein\n");
    const tier = (kind: string) => Object.fromEntries(readKind<ReturnType<typeof record>>(kind, root).map((r) => [r.id, r.attributes.depth_tier]));
    expect(tier("model")).toEqual({ "model-dna": 1, "model-protein": 2, "model-unplaced": undefined });
    expect(tier("method")).toEqual({ "method-cells": 3 });
    expect(tier("benchmark")).toEqual({ "benchmark-cells": 1 });
    // A kind with nothing to change is not rewritten.
    expect(fs.readFileSync(path.join(root, "data/entities/use-cases.jsonl"), "utf8")).toBe(before);

    const again = await runScript("scripts/omics/depth-tier.ts", { cwd: root, args: ["backfill", "changed.txt"] });
    expect(again.out).toBe("Set the depth tier on 0 records; 1 cannot be placed. IDs in changed.txt.");
    expect(fs.readFileSync(path.join(root, "changed.txt"), "utf8")).toBe("");
  });

  it("prints its usage for anything else", async () => {
    for (const args of [[], ["backfill"], ["tiers"]]) {
      const run = await runScript("scripts/omics/depth-tier.ts", { cwd: store(), args });
      expect(run.code).toBe(1);
      expect(run.err).toBe("Usage: npm run depth-tier -- check | backfill <ids-file>");
    }
  });
});
