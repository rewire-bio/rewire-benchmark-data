import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { PENDING_FILE, addBatch, addBatchDetailed, applyChanges, applyPending, pendingBatches, loadRecords, provenanceFileFor, readKind, recordChanges, recordFile, recordSha256, reshardStore, shardOf, storeDigests } from "../scripts/omics/records";
import type { RecordEntry } from "../scripts/omics/schema";
import { recordsById } from "./helpers/records";

const roots: string[] = [];
afterEach(() => { for (const root of roots.splice(0)) fs.rmSync(root, { recursive: true, force: true }); });

const record = (id: string, kind: RecordEntry["kind"], extra: Partial<RecordEntry> = {}): RecordEntry => ({
  id, kind, name: id, description: "", status: "source_checked", facets: {},
  source_ids: kind === "source" ? [] : ["test-source"], links: [],
  attributes: kind === "source" ? { url: "https://example.org/paper", version: "v1", retrieved_at: "2026-10-08T00:00:00Z" } : {},
  ...extra,
});

const claim = (id: string) => record(id, "claim", { links: [{ relation: "subject", target_id: "test-source" }] });

function store(records: RecordEntry[]) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "canonical-store-"));
  roots.push(root);
  const sorted = [...records].sort((a, b) => (a.id < b.id ? -1 : 1));
  for (const r of sorted) {
    const file = recordFile(r, root);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.appendFileSync(file, JSON.stringify(r) + "\n");
    const provenance = provenanceFileFor(r.id, root);
    fs.mkdirSync(path.dirname(provenance), { recursive: true });
    fs.appendFileSync(provenance, JSON.stringify({
      id: r.id, sha256: recordSha256(r), added_in: "test", added_by: "test", changed_by: [],
    }) + "\n");
  }
  return root;
}

describe("canonical record store", () => {
  it("loads sorted records from one file per kind", () => {
    const root = store([record("test-source", "source"), record("b-model", "model"), record("a-model", "model")]);
    expect(loadRecords(root).map((r) => r.id)).toEqual(["a-model", "b-model", "test-source"]);
    expect(fs.existsSync(path.join(root, "data/entities/models.jsonl"))).toBe(true);
  });

  it("fails when a record changes without a recorded change", () => {
    const root = store([record("test-source", "source"), record("a-model", "model")]);
    const file = path.join(root, "data/entities/models.jsonl");
    fs.writeFileSync(file, fs.readFileSync(file, "utf8").replace('"name":"a-model"', '"name":"renamed"'));
    expect(() => loadRecords(root)).toThrow("changed without a provenance entry");
    recordChanges(["a-model"], "test-batch", "docs/reviews/test.md", root);
    expect(loadRecords(root).find((r) => r.id === "a-model")!.name).toBe("renamed");
  });

  // Changes files from rdf-kg-mcp draft_export (rdf-kg-mcp #10): {id, base_sha256, sha256, record}.
  describe("records change --changes", () => {
    const sha = (text: string) => crypto.createHash("sha256").update(text).digest("hex");
    // Attribute keys in an order no sort gives, so a re-sort would show.
    const model = record("a-model", "model", { attributes: { version: "v1", access: "open", checkpoint_revision: "abc" } as RecordEntry["attributes"] });
    const setup = () => {
      const root = store([record("test-source", "source"), model, record("b-model", "model")]);
      const file = path.join(root, "data/entities/models.jsonl");
      return { root, file, before: fs.readFileSync(file, "utf8") };
    };
    const changesFile = (root: string, lines: object[]) => {
      const file = path.join(root, "changes.jsonl");
      fs.writeFileSync(file, lines.map((l) => JSON.stringify(l) + "\n").join(""));
      return file;
    };
    const changed = { ...model, attributes: { version: "v1", access: "archived", checkpoint_revision: "abc", licence: "MIT" } };
    const line = (extra: object = {}) => ({ id: "a-model", base_sha256: recordSha256(model), sha256: sha(JSON.stringify(changed)), record: changed, ...extra });

    it("writes the reviewed bytes, keeps every other line and records the change", () => {
      const { root, file, before } = setup();
      expect(applyChanges(changesFile(root, [line()]), "data/omics/update-1", "data/omics/update-1/review.json", root)).toEqual(["a-model"]);
      const after = fs.readFileSync(file, "utf8").split("\n");
      expect(after[0]).toBe(JSON.stringify(changed));
      expect(after[0]).toContain('"attributes":{"version":"v1","access":"archived","checkpoint_revision":"abc","licence":"MIT"}');
      expect(after.slice(1)).toEqual(before.split("\n").slice(1));
      const row = JSON.parse(fs.readFileSync(provenanceFileFor("a-model", root), "utf8").split("\n").find((l) => l.includes('"a-model"'))!);
      expect(row.sha256).toBe(sha(after[0]));
      expect(row.changed_by.at(-1)).toMatchObject({ step: "records:change", inputs: "data/omics/update-1", review: "data/omics/update-1/review.json" });
      expect(loadRecords(root).find((r) => r.id === "a-model")!.attributes.access).toBe("archived");
    });

    it("refuses a stale base and leaves the store as it was", () => {
      const { root, file, before } = setup();
      const stale = line({ base_sha256: sha("an older line") });
      expect(() => applyChanges(changesFile(root, [stale]), "b", "r", root)).toThrow("The record changed after this change was made");
      expect(fs.readFileSync(file, "utf8")).toBe(before);
    });

    it("refuses bytes that differ from the reviewed line, unknown ids, kind changes and repeats", () => {
      const { root, file, before } = setup();
      const cases: [object[], string][] = [
        [[line({ sha256: sha(JSON.stringify({ ...changed, attributes: { access: "archived", checkpoint_revision: "abc", licence: "MIT", version: "v1" } })) })], "its bytes would differ"],
        [[line({ id: "ghost" })], "unknown record ghost"],
        [[line({ record: { ...changed, kind: "method" } })], "cannot make it a method"],
        [[line(), line()], "is changed twice"],
        [[line({ record: model, sha256: recordSha256(model) })], "is unchanged"],
        [[{ id: "a-model" }], "expected {id, base_sha256, sha256, record}"],
      ];
      for (const [lines, message] of cases) expect(() => applyChanges(changesFile(root, lines), "b", "r", root), message).toThrow(message);
      expect(fs.readFileSync(file, "utf8")).toBe(before);
    });
  });

  it("skips identical records when adding a batch twice and leaves store and provenance unchanged", () => {
    const root = store([record("test-source", "source"), record("a-model", "model")]);
    const batch = path.join(root, "batch.jsonl");
    const cModel = record("c-model", "model");
    fs.writeFileSync(batch, JSON.stringify(cModel) + "\n");
    expect(addBatchDetailed(batch, "data/omics/test-batch", root)).toEqual({
      added: 1, skipped: 0, addedIds: ["c-model"],
    });
    expect(loadRecords(root)).toHaveLength(3);

    const modelBytesBefore = fs.readFileSync(recordFile(cModel, root));
    const provBytesBefore = fs.readFileSync(provenanceFileFor("c-model", root));
    expect(addBatchDetailed(batch, "data/omics/test-batch-2", root)).toEqual({
      added: 0, skipped: 1, addedIds: [],
    });
    expect(addBatch(batch, "data/omics/test-batch-2", root)).toBe(0);
    expect(fs.readFileSync(recordFile(cModel, root))).toEqual(modelBytesBefore);
    expect(fs.readFileSync(provenanceFileFor("c-model", root))).toEqual(provBytesBefore);
  });

  it("adds every pending batch in folder order, takes the markers away, and changes nothing the second time", () => {
    const root = store([record("test-source", "source"), record("a-model", "model")]);
    const batch = (name: string, records: RecordEntry[], pending = true) => {
      const dir = path.join(root, "data", "omics", name);
      fs.mkdirSync(dir, { recursive: true });
      fs.writeFileSync(path.join(dir, "batch.jsonl"), records.map((r) => JSON.stringify(r) + "\n").join(""));
      if (pending) fs.writeFileSync(path.join(dir, PENDING_FILE), "{}\n");
    };
    batch("intake-2-20261216", [record("c-model", "model")]);
    batch("intake-1-20261216", [record("b-model", "model")]);
    batch("not-pending", [record("d-model", "model")], false);
    expect(pendingBatches(root)).toEqual(["data/omics/intake-1-20261216", "data/omics/intake-2-20261216"]);

    expect(applyPending(root).map((r) => [r.dir, r.added])).toEqual([
      ["data/omics/intake-1-20261216", 1],
      ["data/omics/intake-2-20261216", 1],
    ]);
    expect(loadRecords(root).map((r) => r.id)).toEqual(["a-model", "b-model", "c-model", "test-source"]);
    expect(JSON.parse(fs.readFileSync(provenanceFileFor("b-model", root), "utf8").split("\n").find((l) => l.includes('"b-model"'))!).added_in)
      .toBe("data/omics/intake-1-20261216");

    const before = fs.readFileSync(recordFile(record("b-model", "model"), root), "utf8");
    expect(applyPending(root, { removeMarkers: true }).map((r) => r.added)).toEqual([0, 0]);
    expect(fs.readFileSync(recordFile(record("b-model", "model"), root), "utf8")).toBe(before);
    expect(pendingBatches(root)).toEqual([]);
  });

  it("refuses a pending marker without a batch", () => {
    const root = store([record("test-source", "source")]);
    const dir = path.join(root, "data", "omics", "intake-3-20261216");
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, PENDING_FILE), "{}\n");
    expect(() => applyPending(root)).toThrow(/has pending.json but no batch.jsonl/);
  });

  it("rejects a duplicate ID whose content differs and names the differing fields", () => {
    const root = store([record("test-source", "source"), record("a-model", "model")]);
    const batch = path.join(root, "batch.jsonl");
    const modified = record("a-model", "model", {
      name: "renamed-model",
      attributes: { version: "v2" },
    });
    fs.writeFileSync(batch, JSON.stringify(modified) + "\n");
    const storeBefore = fs.readFileSync(recordFile(modified, root));
    const provBefore = fs.readFileSync(provenanceFileFor("a-model", root));
    expect(() => addBatch(batch, "data/omics/test-batch", root)).toThrow(/cannot replace or duplicate record: a-model \(differs in attributes\.version, name\)/);
    expect(fs.readFileSync(recordFile(modified, root))).toEqual(storeBefore);
    expect(fs.readFileSync(provenanceFileFor("a-model", root))).toEqual(provBefore);
  });

  it("adds new records while skipping already-present identical ones in the same batch", () => {
    const existing = record("a-model", "model");
    const root = store([record("test-source", "source"), existing]);
    const batch = path.join(root, "batch.jsonl");
    const fresh = record("d-model", "model");
    fs.writeFileSync(batch, [existing, fresh].map((r) => JSON.stringify(r) + "\n").join(""));
    expect(addBatchDetailed(batch, "data/omics/mixed-batch", root)).toEqual({
      added: 1, skipped: 1, addedIds: ["d-model"],
    });
    expect(loadRecords(root)).toHaveLength(3);
    const provA = JSON.parse(fs.readFileSync(provenanceFileFor("a-model", root), "utf8").split("\n").find((l) => l.includes('"a-model"'))!);
    const provD = JSON.parse(fs.readFileSync(provenanceFileFor("d-model", root), "utf8").split("\n").find((l) => l.includes('"d-model"'))!);
    expect(provA.added_in).toBe("test");
    expect(provD.added_in).toBe("data/omics/mixed-batch");
  });

  it("rejects records in the wrong file", () => {
    const root = store([record("test-source", "source"), record("a-model", "model")]);
    fs.appendFileSync(path.join(root, "data/entities/models.jsonl"), JSON.stringify(record("z-task", "task")) + "\n");
    expect(() => loadRecords(root)).toThrow("wrong file");
  });

  it("shards evidence kinds and provenance by the first hex digit of SHA-256(id)", () => {
    const claims = ["c-1", "c-2", "c-3", "c-4", "c-5"].map(claim);
    const root = store([record("test-source", "source"), ...claims]);
    for (const r of claims) {
      expect(recordFile(r, root)).toBe(path.join(root, "data/evidence/claims", `${shardOf(r.id)}.jsonl`));
      expect(fs.readFileSync(recordFile(r, root), "utf8")).toContain(`"id":"${r.id}"`);
      expect(fs.readFileSync(path.join(root, "data/provenance/records", `${shardOf(r.id)}.jsonl`), "utf8")).toContain(`"id":"${r.id}"`);
    }
    expect(new Set(claims.map((r) => shardOf(r.id))).size).toBeGreaterThan(1);
    expect(recordFile(record("a-model", "model"), root)).toBe(path.join(root, "data/entities/models.jsonl"));
    expect(readKind("claim", root).map((r) => r.id)).toEqual(claims.map((r) => r.id));
    expect(loadRecords(root)).toHaveLength(6);
  });

  it("rejects an evidence record in another shard", () => {
    const claims = ["c-1", "c-2", "c-3", "c-4", "c-5"].map(claim);
    const root = store([record("test-source", "source"), ...claims]);
    const stray = claims.find((r) => shardOf(r.id) !== shardOf(claims[0].id))!;
    fs.appendFileSync(recordFile(claims[0], root), JSON.stringify(stray) + "\n");
    expect(() => loadRecords(root)).toThrow("wrong file");
  });

  it("reshards an unsharded store without changing its digests", () => {
    const claims = ["c-1", "c-2", "c-3", "c-4", "c-5"].map(claim);
    const all = [record("test-source", "source"), ...claims];
    const root = store(all);
    const sharded = storeDigests(root);
    // Rewrite it as the single files the store used before sharding.
    const lines = (rows: { id: string }[]) => rows.map((r) => JSON.stringify(r) + "\n").join("");
    fs.rmSync(path.join(root, "data/evidence/claims"), { recursive: true });
    fs.rmSync(path.join(root, "data/provenance/records"), { recursive: true });
    fs.writeFileSync(path.join(root, "data/evidence/claims.jsonl"), lines(claims));
    const provenance = all.map((r) => ({ id: r.id, sha256: recordSha256(r), added_in: "test", added_by: "test", changed_by: [] }))
      .sort((a, b) => (a.id < b.id ? -1 : 1));
    fs.writeFileSync(path.join(root, "data/provenance/records.jsonl"), lines(provenance));
    expect(sharded.find((d) => d.file === "data/evidence/claims.jsonl")!.sha256)
      .toBe(crypto.createHash("sha256").update(lines(claims)).digest("hex"));
    expect(sharded.find((d) => d.file === "data/provenance/records.jsonl")!.sha256)
      .toBe(crypto.createHash("sha256").update(lines(provenance)).digest("hex"));
    expect(reshardStore(root)).toBe(6);
    expect(fs.existsSync(path.join(root, "data/evidence/claims.jsonl"))).toBe(false);
    expect(fs.existsSync(path.join(root, "data/provenance/records.jsonl"))).toBe(false);
    expect(storeDigests(root)).toEqual(sharded);
    expect(loadRecords(root)).toHaveLength(6);
  });

  it("keeps reviewed identity changes in the stored record", () => {
    const configuration = recordsById.get("atom3d-method-karimi-et-al-2019")!;
    expect(configuration.name).toBe("DeepAffinity (unified RNN/RNN-CNN; DSSP-derived SPS)");
    expect(configuration.attributes.source_label).toBe("[Karimi et al., 2019]");
  });
});
