import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PENDING_FILE, loadRecords, provenanceFileFor, readKind, recordFile, recordSha256, writeKind } from "../../scripts/omics/records";
import type { RecordEntry } from "../../scripts/omics/schema";
import { runScript } from "../helpers/run-script";

/** The records command over a small store in a temporary folder. The shape check runs two npm
 * commands, which are stood in: these tests cover what the command asks of them and that a
 * failed check puts the store back. */
const m = vi.hoisted(() => ({ ran: [] as string[][], ids: [] as string[], fail: null as null | { status?: number; message: string } }));
vi.mock("node:child_process", async (original) => ({
  ...(await original<typeof import("node:child_process")>()),
  execFileSync: (command: string, args: string[]) => {
    m.ran.push([command, ...args]);
    if (args[4] === "subset") m.ids = require("node:fs").readFileSync(args[5], "utf8").trim().split("\n");
    if (m.fail && m.ran.length === 1) throw Object.assign(new Error(m.fail.message), m.fail.status ? { status: m.fail.status } : {});
    return "";
  },
}));

const roots: string[] = [];
beforeEach(() => {
  m.ran = [];
  m.fail = null;
});
afterEach(() => {
  for (const root of roots.splice(0)) fs.rmSync(root, { recursive: true, force: true });
});

const record = (id: string, kind: RecordEntry["kind"], extra: Partial<RecordEntry> = {}): RecordEntry => ({
  id, kind, name: id, description: "", status: "source_checked", facets: {},
  source_ids: kind === "source" ? [] : ["test-source"], links: [],
  attributes: kind === "source" ? { url: "https://example.org/paper", version: "v1", retrieved_at: "2026-10-08T00:00:00Z" } : {},
  ...extra,
});

function store(records: RecordEntry[] = [record("test-source", "source"), record("a-model", "model")]): string {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "records-cli-"));
  roots.push(root);
  for (const entry of [...records].sort((a, b) => (a.id < b.id ? -1 : 1))) {
    const file = recordFile(entry, root);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.appendFileSync(file, JSON.stringify(entry) + "\n");
    const provenance = provenanceFileFor(entry.id, root);
    fs.mkdirSync(path.dirname(provenance), { recursive: true });
    fs.appendFileSync(provenance, JSON.stringify({ id: entry.id, sha256: recordSha256(entry), added_in: "test", added_by: "test", changed_by: [] }) + "\n");
  }
  return root;
}
const batchOf = (root: string, records: RecordEntry[], name = "batch.jsonl"): string => {
  const file = path.join(root, name);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, records.map((entry) => JSON.stringify(entry) + "\n").join(""));
  return file;
};
const records = (args: string[], cwd?: string) => runScript(path.resolve("scripts/omics/records.ts"), { args, cwd });
const models = (root: string) => fs.readFileSync(path.join(root, "data/entities/models.jsonl"), "utf8");

describe("npm run records", () => {
  it("checks the store against its provenance", async () => {
    const root = store();
    expect((await records(["check", "--root", root])).out).toBe("2 records match their provenance.");
  });

  it("lists the descriptions the check rejects, as lines or as JSON", async () => {
    const root = store([record("test-source", "source"), record("a-model", "model", { description: "A model. " + "TODO ".repeat(3) })]);
    const listed = await records(["descriptions", "--root", root]);
    expect(listed.out).toMatch(/\n\d+ records, \d+ problems/);
    const asJson = JSON.parse((await records(["descriptions", "--json", "--root", root])).out);
    expect(Array.isArray(asJson)).toBe(true);
    for (const problem of asJson) {
      expect(listed.out).toContain(`${problem.id}\t${problem.rule}\t`);
      expect(listed.out).toContain(`  kind ${problem.kind}: `);
      expect(listed.out).toContain(`  rule ${problem.rule}: `);
    }
  });

  it("adds a batch, and says what was already there", async () => {
    const root = store();
    const batch = batchOf(root, [record("b-model", "model")]);
    expect((await records(["add", batch, "data/omics/test-batch", "--root", root])).out).toBe("Added 1 records.");
    expect((await records(["add", batch, "data/omics/test-batch", "--root", root])).out).toBe("Added 0 records; skipped 1 already present.");
    expect(loadRecords(root).map((entry) => entry.id)).toEqual(["a-model", "b-model", "test-source"]);
    expect(m.ran).toEqual([]);
  });

  it("checks what it added against the shapes when asked, and only then", async () => {
    const root = store();
    const batch = batchOf(root, [record("b-model", "model")]);
    expect((await records(["add", batch, "data/omics/test-batch", "--root", root, "--shapes"])).out).toBe("Added 1 records.");
    expect(m.ran).toHaveLength(2);
    expect(m.ran[0].slice(0, 5)).toEqual(["npm", "run", "-s", "kg", "--"]);
    expect(m.ran[0][5]).toBe("subset");
    expect(m.ran[0].slice(-2)).toEqual(["--root", root]);
    expect(m.ran[1].slice(0, 6)).toEqual(["npm", "run", "-s", "kg:build", "--", "--shapes-only"]);
    // The folder the ids were written to is removed once the check has passed.
    expect(fs.existsSync(path.dirname(m.ran[0][6]))).toBe(false);

    // Nothing new, so nothing to check.
    m.ran = [];
    await records(["add", batch, "data/omics/test-batch", "--root", root, "--shapes"]);
    expect(m.ran).toEqual([]);
  });

  it("puts the store back when the shapes reject what was written", async () => {
    const root = store();
    const before = models(root);
    const batch = batchOf(root, [record("b-model", "model"), record("a-claim", "claim", { links: [{ relation: "subject", target_id: "test-source" }] })]);
    m.fail = { status: 1, message: "shapes failed" };
    const refused = await records(["add", batch, "data/omics/test-batch", "--root", root, "--shapes"]);
    expect(refused.code).toBe(1);
    expect(refused.err).toBe("The batch failed validation; the store is unchanged.");
    expect(models(root)).toBe(before);
    expect(loadRecords(root).map((entry) => entry.id)).toEqual(["a-model", "test-source"]);
    expect(readKind("claim", root)).toEqual([]);

    // An error that is not a failed command is printed as well.
    m.ran = [];
    m.fail = { message: "npm is not installed" };
    const broken = await records(["add", batch, "data/omics/test-batch", "--root", root, "--shapes"]);
    expect(broken.err).toContain("npm is not installed");
    expect(broken.err).toContain("The batch failed validation; the store is unchanged.");

    // A batch the store itself refuses never reaches the shape check.
    m.ran = [];
    m.fail = null;
    const clash = batchOf(root, [record("a-model", "model", { name: "Another name" })], "clash.jsonl");
    const clashed = await records(["add", clash, "data/omics/clash", "--root", root, "--shapes"]);
    expect(clashed.code).toBe(1);
    expect(m.ran).toEqual([]);
    expect(models(root)).toBe(before);
  });

  it("records a change made in place, by id", async () => {
    const root = store();
    const rename = () => fs.writeFileSync(path.join(root, "data/entities/models.jsonl"), models(root).replace('"name":"a-model"', '"name":"renamed"'));
    rename();
    expect((await records(["change", "docs/reviews/test.md", "test-batch", "a-model", "--root", root])).out).toBe("Recorded changes to 1 records.");
    expect(loadRecords(root).find((entry) => entry.id === "a-model")!.name).toBe("renamed");

    fs.writeFileSync(path.join(root, "data/entities/models.jsonl"), models(root).replace('"name":"renamed"', '"name":"renamed again"'));
    expect((await records(["change", "docs/reviews/test.md", "test-batch", "a-model", "--root", root, "--shapes"])).out).toBe("Recorded changes to 1 records.");
    expect(m.ids).toEqual(["a-model"]);
  });

  it("applies a changes file, checked or not", async () => {
    const sha = (text: string) => crypto.createHash("sha256").update(text).digest("hex");
    const model = record("a-model", "model");
    const root = store([record("test-source", "source"), model]);
    const change = (name: string, from: RecordEntry) => {
      const changed = { ...from, name };
      const file = path.join(root, `${name}.jsonl`);
      fs.writeFileSync(file, JSON.stringify({ id: "a-model", base_sha256: recordSha256(from), sha256: sha(JSON.stringify(changed)), record: changed }) + "\n");
      return { file, changed };
    };
    const first = change("first", model);
    expect((await records(["change", "review.json", "data/omics/update-1", "--changes", first.file, "--root", root])).out).toBe(`Recorded changes to 1 records from ${first.file}.`);
    const second = change("second", first.changed);
    expect((await records(["change", "review.json", "data/omics/update-2", "--changes", second.file, "--root", root, "--shapes"])).out).toBe(`Recorded changes to 1 records from ${second.file}.`);
    expect(m.ran).toHaveLength(2);
    expect(loadRecords(root).find((entry) => entry.id === "a-model")!.name).toBe("second");
  });

  it("adds every pending batch and can take the markers away", async () => {
    const root = store();
    const pending = (name: string, entries: RecordEntry[]) => {
      batchOf(root, entries, `data/omics/${name}/batch.jsonl`);
      fs.writeFileSync(path.join(root, "data/omics", name, PENDING_FILE), "{}\n");
    };
    pending("intake-1", [record("b-model", "model")]);
    pending("intake-2", [record("a-model", "model"), record("c-model", "model")]);
    const applied = await records(["apply-pending", "--root", root]);
    expect(applied.out).toBe(
      ["data/omics/intake-1: added 1 records.", "data/omics/intake-2: added 1 records, skipped 1 already present.", "2 pending batches, 2 records added."].join("\n"),
    );
    const again = await records(["apply-pending", "--remove-markers", "--skip-shapes", "--root", root, "--shapes"]);
    expect(again.out).toContain("2 pending batches, 0 records added.");
    expect(fs.existsSync(path.join(root, "data/omics/intake-1", PENDING_FILE))).toBe(false);
    expect(m.ran).toEqual([]);

    pending("intake-3", [record("d-model", "model")]);
    expect((await records(["apply-pending", "--root", root, "--shapes"])).out).toContain("1 pending batches, 1 records added.");
    expect(m.ran).toHaveLength(2);
  });

  it("checks the shapes by default in the working folder, and reshards there", async () => {
    const root = store();
    const batch = batchOf(root, [record("b-model", "model")]);
    // In the working folder the attribute rules are read from the folder's own ontology and vocabularies.
    for (const shared of ["data/ontology", "data/vocab"]) fs.symlinkSync(path.resolve(shared), path.join(root, shared));
    const added = await records(["add", batch, "data/omics/test-batch"], root);
    expect([added.error, added.err]).toEqual([null, ""]);
    expect(added.out).toBe("Added 1 records.");
    expect(m.ids).toEqual(["b-model"]);
    expect(m.ran).toHaveLength(2);
    expect(m.ran[0]).not.toContain("--root");
    expect((await records(["reshard"], root)).out).toBe("Placed 3 records in their shard files.");
  });

  it("prints its usage for anything else", async () => {
    for (const args of [["nonsense"], ["add", "one"], ["reshard", "extra"], ["apply-pending", "--other"], ["change", "a", "b"], ["add", "a", "b", "--root"]]) {
      const run = await records(args);
      expect(run.err).toMatch(/^Usage: npm run records -- check \| descriptions/);
      expect(run.code).toBe(1);
    }
  });
});

describe("writing one kind", () => {
  it("writes the records to their files and refuses one of another kind", () => {
    const root = store();
    writeKind("model", [record("z-model", "model"), record("a-model", "model")], root);
    expect(readKind("model", root).map((entry) => entry.id)).toEqual(["a-model", "z-model"]);
    expect(() => writeKind("model", [record("a-method", "method")], root)).toThrow("a-method is a method, not a model");
  });
});
