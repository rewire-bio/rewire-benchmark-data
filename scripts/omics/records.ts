/** Canonical record store. Entity kinds are one JSONL file per kind under data/entities.
 * Evidence kinds (evaluations, results, claims) and the provenance log are sharded: a record
 * is in data/evidence/<kind>s/<shard>.jsonl and its provenance line in
 * data/provenance/records/<shard>.jsonl, where <shard> is the first hex digit of the SHA-256
 * of its ID (docs/collection.md, "Where records live"). Every file is sorted by ID. The
 * provenance hash locks each record, so a changed record fails the build until its change
 * is recorded. */
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";
import { recordSchema, validateRecords, type RecordEntry } from "./schema";
import { loadSchemes, validateVocabularies } from "./vocab";
import { validateConcerns } from "../../shared/omics/concerns";
import { validateAttributes } from "../../shared/omics/attributes";
import { validateDerivations } from "./derivations";
import { descriptionProblems, validateDescriptions } from "../../shared/omics/descriptions";

/** The mapping and vocabularies are repository configuration, not store content: a store under
 * another root (as in tests) is validated against this repository's schemes. */
const readMapping = () => JSON.parse(fs.readFileSync("data/ontology/mapping.json", "utf8"));

export const evidenceKinds = ["evaluation", "result", "claim"] as const;
/** Kinds whose records are split across shard files. */
export const shardedKinds: readonly string[] = evidenceKinds;
/** Hex digits of SHA-256(id) that name a record's shard: 1 gives 16 shards per kind. */
export const shardDigits = 1;
/** Folder of the sharded provenance log. */
export const provenanceDir = "data/provenance/records";
/** The provenance log as one logical file: the name release receipts give its digest. */
export const provenanceFile = "data/provenance/records.jsonl";

export type Provenance = {
  id: string;
  sha256: string;
  added_in: string;
  added_by: string;
  changed_by: { step: string; inputs: string; date?: string; review?: string }[];
};

const serialise = (record: RecordEntry) => JSON.stringify(record);
const sha256 = (text: string) => crypto.createHash("sha256").update(text).digest("hex");
export const recordSha256 = (record: RecordEntry) => sha256(serialise(record));
const byId = <T extends { id: string }>(a: T, b: T) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);

/** The shard a record ID belongs to. */
export const shardOf = (id: string) => sha256(id).slice(0, shardDigits);

/** A kind's store file or, for a sharded kind, its folder of shards. */
function kindPath(kind: string, root: string): string {
  const folder = (evidenceKinds as readonly string[]).includes(kind) ? "evidence" : "entities";
  const name = `${kind.replace(/_/g, "-")}s`;
  return path.join(root, "data", folder, shardedKinds.includes(kind) ? name : `${name}.jsonl`);
}

/** The file a record belongs in. */
export function recordFile(record: { kind: string; id: string }, root = "."): string {
  const base = kindPath(record.kind, root);
  return shardedKinds.includes(record.kind) ? path.join(base, `${shardOf(record.id)}.jsonl`) : base;
}

const jsonlIn = (dir: string) =>
  fs.existsSync(dir)
    ? fs.readdirSync(dir).filter((name) => name.endsWith(".jsonl")).sort().map((name) => path.join(dir, name))
    : [];

/** Every store file of one kind. */
export function kindFiles(kind: string, root = "."): string[] {
  const base = kindPath(kind, root);
  if (shardedKinds.includes(kind)) return jsonlIn(base);
  return fs.existsSync(base) ? [base] : [];
}

/** Every store file: the entity files, then each evidence kind's shards. */
export function recordFiles(root = "."): string[] {
  return ["entities", "evidence"].flatMap((folder) => {
    const dir = path.join(root, "data", folder);
    if (!fs.existsSync(dir)) return [];
    return fs.readdirSync(dir, { withFileTypes: true })
      .sort((a, b) => (a.name < b.name ? -1 : 1))
      .flatMap((entry) =>
        entry.isDirectory() ? jsonlIn(path.join(dir, entry.name))
        : entry.name.endsWith(".jsonl") ? [path.join(dir, entry.name)] : []);
  });
}

export const provenanceFileFor = (id: string, root = ".") => path.join(root, provenanceDir, `${shardOf(id)}.jsonl`);
export const provenanceFiles = (root = ".") => jsonlIn(path.join(root, provenanceDir));

const readLines = (file: string) => fs.readFileSync(file, "utf8").split("\n").filter(Boolean);
const readJsonl = (file: string) => readLines(file).map((line) => JSON.parse(line));

/** Every stored record of one kind, across its shards, sorted by ID. Not validated. */
export function readKind<T extends { id: string } = RecordEntry>(kind: string, root = "."): T[] {
  return kindFiles(kind, root).flatMap((file) => readJsonl(file) as T[]).sort(byId);
}

function writeGrouped(entries: [string, { id: string }][]) {
  const byFile = new Map<string, { id: string }[]>();
  for (const [file, row] of entries) byFile.set(file, [...(byFile.get(file) ?? []), row]);
  for (const [file, rows] of byFile) {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, [...rows].sort(byId).map((row) => JSON.stringify(row) + "\n").join(""));
  }
}

/** Write every record of one kind to the files the layout assigns them. */
export function writeKind(kind: string, records: { id: string; kind: string }[], root = "."): void {
  writeGrouped(records.map((record) => {
    if (record.kind !== kind) throw new Error(`${record.id} is a ${record.kind}, not a ${kind}`);
    return [recordFile(record, root), record];
  }));
}

export function readProvenance(root = "."): Map<string, Provenance> {
  const rows = new Map<string, Provenance>();
  for (const file of provenanceFiles(root))
    for (const row of readJsonl(file) as Provenance[]) {
      if (provenanceFileFor(row.id, root) !== file) throw new Error(`Provenance for ${row.id} is in the wrong file: ${file}`);
      rows.set(row.id, row);
    }
  return rows;
}

const idOf = (line: string) => (JSON.parse(line) as { id: string }).id;
/** SHA-256 of the files' lines in ID order: the bytes they would have as one unsharded file. */
const logicalDigest = (files: string[]) =>
  sha256(files.flatMap(readLines).map((line) => ({ id: idOf(line), line })).sort(byId).map(({ line }) => line + "\n").join(""));

/** Digests of the store as one file per kind plus one provenance file, whatever the sharding.
 * A sharded kind's digest is that of its lines in ID order, which is the file it was before it
 * was split, so release receipts and release IDs do not depend on the shard layout. */
export function storeDigests(root = "."): { file: string; sha256: string }[] {
  const logical = new Map<string, string[]>();
  for (const file of recordFiles(root)) {
    const parts = path.relative(root, file).split(path.sep);
    // data/evidence/results/0.jsonl is part of data/evidence/results.jsonl.
    const name = parts.length === 4 ? `${parts.slice(0, 3).join("/")}.jsonl` : parts.join("/");
    logical.set(name, [...(logical.get(name) ?? []), file]);
  }
  return [
    ...[...logical].sort(([a], [b]) => (a < b ? -1 : 1)).map(([file, files]) => ({ file, sha256: logicalDigest(files) })),
    { file: provenanceFile, sha256: logicalDigest(provenanceFiles(root)) },
  ];
}

/** Move every record and provenance line to the file the current layout assigns it, keeping
 * each line's bytes, and delete store files the layout no longer uses. Run after changing
 * shardedKinds or shardDigits, or to split an unsharded store. */
export function reshardStore(root = "."): number {
  const legacyProvenance = path.join(root, provenanceFile);
  const oldProvenance = [...provenanceFiles(root), ...(fs.existsSync(legacyProvenance) ? [legacyProvenance] : [])];
  const oldRecords = recordFiles(root);
  const records = oldRecords.flatMap(readLines).map((line) => {
    const { id, kind } = JSON.parse(line) as { id: string; kind: string };
    return { id, file: recordFile({ id, kind }, root), line };
  });
  const provenance = oldProvenance.flatMap(readLines).map((line) => {
    const id = idOf(line);
    return { id, file: provenanceFileFor(id, root), line };
  });
  const byFile = new Map<string, { id: string; line: string }[]>();
  for (const row of [...records, ...provenance]) byFile.set(row.file, [...(byFile.get(row.file) ?? []), row]);
  for (const file of [...oldRecords, ...oldProvenance]) if (!byFile.has(file)) fs.rmSync(file);
  for (const [file, rows] of byFile) {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, rows.sort(byId).map((row) => row.line + "\n").join(""));
  }
  for (const dir of new Set(oldRecords.map((file) => path.dirname(file))))
    if (fs.existsSync(dir) && !fs.readdirSync(dir).length) fs.rmdirSync(dir);
  return records.length;
}

/** Load every record, checking file placement, sort order and provenance. */
export function loadRecords(root = "."): RecordEntry[] {
  const provenance = readProvenance(root);
  const records: RecordEntry[] = [];
  for (const file of recordFiles(root)) {
    let previous = "";
    for (const value of readJsonl(file)) {
      const record = recordSchema.parse(value);
      if (recordFile(record, root) !== file)
        throw new Error(`${record.id} (${record.kind}) is in the wrong file: ${file}`);
      if (record.id <= previous) throw new Error(`${file} is not sorted by unique ID at ${record.id}`);
      previous = record.id;
      const row = provenance.get(record.id);
      if (!row) throw new Error(`${record.id} has no provenance entry in ${provenanceDir}`);
      if (row.sha256 !== recordSha256(record))
        throw new Error(`${record.id} changed without a provenance entry. Record the change in ${provenanceDir}.`);
      records.push(record);
    }
  }
  if (provenance.size !== records.length)
    throw new Error(`${provenanceDir} lists ${provenance.size} records; the store holds ${records.length}`);
  validateVocabularies(readMapping(), records, loadSchemes());
  validateAttributes(records);
  validateDerivations(records, root);
  validateDescriptions(records);
  validateConcerns(records);
  return validateRecords(records.sort(byId));
}

/** Write records and their provenance to the files the layout assigns them. */
export function writeStore(records: RecordEntry[], provenance: Map<string, Provenance>, root = ".") {
  writeGrouped(records.map((record) => [recordFile(record, root), record]));
  writeGrouped([...provenance.values()].map((row) => [provenanceFileFor(row.id, root), row]));
}

const isPlainObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

function deepEqual(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (a === null || b === null || typeof a !== typeof b) return false;
  if (Array.isArray(a) || Array.isArray(b)) {
    return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((v, i) => deepEqual(v, b[i]));
  }
  if (isPlainObject(a) && isPlainObject(b)) {
    const keysA = Object.keys(a);
    const keysB = Object.keys(b);
    if (keysA.length !== keysB.length) return false;
    return keysA.every((key) => Object.prototype.hasOwnProperty.call(b, key) && deepEqual(a[key], b[key]));
  }
  return false;
}

function differingFields(a: Record<string, unknown>, b: Record<string, unknown>, prefix = ""): string[] {
  const keys = [...new Set([...Object.keys(a), ...Object.keys(b)])].sort();
  const diffs: string[] = [];
  for (const key of keys) {
    const fieldPath = prefix ? `${prefix}.${key}` : key;
    const hasA = Object.prototype.hasOwnProperty.call(a, key);
    const hasB = Object.prototype.hasOwnProperty.call(b, key);
    if (!hasA || !hasB) {
      diffs.push(fieldPath);
      continue;
    }
    const va = a[key];
    const vb = b[key];
    if (deepEqual(va, vb)) continue;
    if (isPlainObject(va) && isPlainObject(vb)) diffs.push(...differingFields(va, vb, fieldPath));
    else diffs.push(fieldPath);
  }
  return diffs;
}

export type AddBatchResult = { added: number; skipped: number; addedIds: string[] };

/** Append a reviewed batch of new records. Records already in the store with
 * identical content are skipped; existing IDs with different content fail. */
export function addBatchDetailed(batchFile: string, batchDir: string, root = "."): AddBatchResult {
  const existing = loadRecords(root);
  const existingById = new Map(existing.map((record) => [record.id, record]));
  const provenance = readProvenance(root);
  const parsed = readJsonl(batchFile).map((value) => recordSchema.parse(value));
  const seenInBatch = new Map<string, RecordEntry>();
  const additions: RecordEntry[] = [];
  let skipped = 0;
  for (const record of parsed) {
    const prior = existingById.get(record.id) ?? seenInBatch.get(record.id);
    if (prior) {
      if (deepEqual(prior, record)) {
        skipped += 1;
        continue;
      }
      const diffs = differingFields(
        prior as unknown as Record<string, unknown>,
        record as unknown as Record<string, unknown>,
      );
      throw new Error(`Batch cannot replace or duplicate record: ${record.id} (differs in ${diffs.join(", ")})`);
    }
    seenInBatch.set(record.id, record);
    additions.push(record);
    provenance.set(record.id, {
      id: record.id, sha256: recordSha256(record), added_in: batchDir, added_by: "records:add", changed_by: [],
    });
  }
  if (!additions.length) return { added: 0, skipped, addedIds: [] };
  validateVocabularies(readMapping(), additions, loadSchemes());
  validateAttributes(additions);
  validateDescriptions([...existing, ...additions]);
  validateDerivations([...existing, ...additions], root);
  validateConcerns([...existing, ...additions]);
  validateRecords([...existing, ...additions]);
  writeStore([...existing, ...additions], provenance, root);
  return { added: additions.length, skipped, addedIds: additions.map((record) => record.id) };
}

/** The marker an intake pull request leaves in its batch folder instead of changing the store.
 * Intake pull requests carry only their batch folder, so two of them never touch the same lines
 * (every intake ID starts `intake-<issue>-<date>`, so their store lines used to sit side by side
 * and every merge made the others conflict). The batch is added to the store after the merge by
 * apply-pending.yml, and by the pull request's own checks in their working tree. */
export const PENDING_FILE = "pending.json";

/** Batch folders under data/omics that hold a pending marker, in name order. */
export function pendingBatches(root = "."): string[] {
  const dir = path.join(root, "data", "omics");
  if (!fs.existsSync(dir)) return [];
  return fs.readdirSync(dir, { withFileTypes: true })
    .filter((entry) => entry.isDirectory() && fs.existsSync(path.join(dir, entry.name, PENDING_FILE)))
    .map((entry) => path.posix.join("data/omics", entry.name))
    .sort();
}

/** Add every pending batch to the store, oldest folder name first, and optionally take the
 * markers away. A batch whose records are all in the store already is skipped by records add
 * itself, so applying twice changes nothing. Returns what each batch added. */
export function applyPending(root = ".", { removeMarkers = false } = {}): { dir: string; added: number; skipped: number; addedIds: string[] }[] {
  const out: { dir: string; added: number; skipped: number; addedIds: string[] }[] = [];
  for (const dir of pendingBatches(root)) {
    const batch = path.join(root, dir, "batch.jsonl");
    if (!fs.existsSync(batch)) throw new Error(`${dir} has ${PENDING_FILE} but no batch.jsonl`);
    const result = addBatchDetailed(batch, dir, root);
    out.push({ dir, ...result });
    if (removeMarkers) fs.rmSync(path.join(root, dir, PENDING_FILE));
  }
  return out;
}

/** Append a reviewed batch of new records, returning how many were added. */
export function addBatch(batchFile: string, batchDir: string, root = "."): number {
  return addBatchDetailed(batchFile, batchDir, root).added;
}

/** Record a reviewed change to existing records after editing them in place. */
export function recordChanges(ids: string[], inputs: string, review: string, root = "."): void {
  const provenance = readProvenance(root);
  const records = new Map(
    recordFiles(root).flatMap((file) => readJsonl(file)).map((value) => {
      const record = recordSchema.parse(value);
      return [record.id, record] as const;
    }),
  );
  const date = new Date().toISOString().slice(0, 10);
  for (const id of ids) {
    const record = records.get(id);
    const row = provenance.get(id);
    if (!record || !row) throw new Error(`Unknown record: ${id}`);
    row.sha256 = recordSha256(record);
    row.changed_by.push({ step: "records:change", inputs, date, review });
  }
  writeStore([...records.values()], provenance, root);
}

/** One line of a changes file (rdf-kg-mcp draft_export, `changes.jsonl`): the whole changed
 * record, the digest of the line it was based on and the digest of the record as written. */
export type ChangeLine = { id: string; base_sha256: string; sha256: string; record: unknown };

/** The IDs a changes file names, in file order. */
export const changeIds = (changesFile: string) => (readJsonl(changesFile) as ChangeLine[]).map((line) => line?.id);

/** Apply a reviewed changes file to existing records and record the change. Each line must be
 * based on the record's current provenance digest (`base_sha256`), so a change made against an
 * older line is refused, and the record as the store writes it must have the digest the file
 * gives (`sha256`), so what is written is byte for byte what was reviewed. All lines are checked
 * before anything is written. Returns the changed IDs. */
export function applyChanges(changesFile: string, inputs: string, review: string, root = "."): string[] {
  const lines = readJsonl(changesFile) as ChangeLine[];
  if (!lines.length) throw new Error(`${changesFile} holds no changes`);
  const provenance = readProvenance(root);
  const records = new Map(
    recordFiles(root).flatMap((file) => readJsonl(file)).map((value) => {
      const record = recordSchema.parse(value);
      return [record.id, record] as const;
    }),
  );
  const seen = new Set<string>();
  for (const [i, line] of lines.entries()) {
    const where = `${changesFile} line ${i + 1}`;
    if (!line || typeof line.id !== "string" || typeof line.base_sha256 !== "string" || typeof line.sha256 !== "string" || !line.record)
      throw new Error(`${where}: expected {id, base_sha256, sha256, record}`);
    const { id } = line;
    if (seen.has(id)) throw new Error(`${where}: ${id} is changed twice`);
    seen.add(id);
    const stored = records.get(id);
    const row = provenance.get(id);
    if (!stored || !row) throw new Error(`${where}: unknown record ${id}; records add adds new records`);
    if (row.sha256 !== line.base_sha256)
      throw new Error(`${where}: ${id} has provenance digest ${row.sha256}, not base_sha256 ${line.base_sha256}. The record changed after this change was made; redo the change against the current record.`);
    if (recordSha256(stored) !== row.sha256) throw new Error(`${where}: ${id} was edited in place without a recorded change`);
    const next = recordSchema.parse(line.record);
    if (next.id !== id) throw new Error(`${where}: the record's id is ${next.id}, not ${id}`);
    if (next.kind !== stored.kind) throw new Error(`${where}: ${id} is a ${stored.kind}; a change cannot make it a ${next.kind}`);
    const written = recordSha256(next);
    if (written !== line.sha256)
      throw new Error(`${where}: ${id} as the store writes it has SHA-256 ${written}, not ${line.sha256}; its bytes would differ from the reviewed line`);
    if (written === row.sha256) throw new Error(`${where}: ${id} is unchanged`);
    records.set(id, next);
  }
  const date = new Date().toISOString().slice(0, 10);
  for (const line of lines) {
    const row = provenance.get(line.id)!;
    row.sha256 = line.sha256;
    row.changed_by.push({ step: "records:change", inputs, date, review });
  }
  writeStore([...records.values()], provenance, root);
  return lines.map((line) => line.id);
}

/** The SHACL shapes are the record contract (issue #42, R6). Validate the records just written,
 * the records that link to them and their link targets (`npm run kg -- subset`), not the whole
 * store: that takes minutes and runs once in CI (`npm run kg:shapes`). If any checked record
 * fails, put the store back exactly as it was. */
function writeCheckedAgainstShapes(ids: () => string[], write: () => void, what: string, root = ".") {
  const storeFiles = () => [...recordFiles(root), ...provenanceFiles(root)];
  const before = new Map(storeFiles().map((file) => [file, fs.readFileSync(file)]));
  const restore = () => {
    for (const file of storeFiles()) if (!before.has(file)) fs.rmSync(file);
    for (const [file, bytes] of before) fs.writeFileSync(file, bytes);
  };
  let dir = "";
  try {
    write();
    const checkedIds = ids();
    if (!checkedIds.length) return;
    dir = fs.mkdtempSync(path.join(os.tmpdir(), "records-shapes-"));
    fs.writeFileSync(path.join(dir, "ids.txt"), checkedIds.join("\n") + "\n");
    const subsetArgs = ["run", "-s", "kg", "--", "subset", path.join(dir, "ids.txt"), dir];
    if (root !== ".") subsetArgs.push("--root", root);
    execFileSync("npm", subsetArgs, { stdio: "inherit" });
    execFileSync("npm", ["run", "-s", "kg:build", "--", "--shapes-only", "--kg-dir", dir, "--context", path.join(dir, "context.txt")], { stdio: "inherit" });
  } catch (error) {
    restore();
    if (dir) fs.rmSync(dir, { recursive: true, force: true });
    if (!(error as { status?: number }).status) console.error(error);
    console.error(`${what} failed validation; the store is unchanged.`);
    process.exit(1);
  }
  if (dir) fs.rmSync(dir, { recursive: true, force: true });
}

if (process.argv[1]?.endsWith("records.ts")) {
  const rawArgs = process.argv.slice(2);
  const command = rawArgs[0];
  let root = ".";
  let forceShapes = false;
  const args: string[] = [];
  for (let at = 1; at < rawArgs.length; at += 1) {
    if (rawArgs[at] === "--root" && at + 1 < rawArgs.length) {
      root = rawArgs[++at];
    } else if (rawArgs[at] === "--shapes") {
      forceShapes = true;
    } else {
      args.push(rawArgs[at]);
    }
  }
  const checkShapes = root === "." || forceShapes;
  const usage = "Usage: npm run records -- check | descriptions [--json] | add <batch.jsonl> <batch-dir> | change <review-path> <batch-dir> <id>... | change <review-path> <batch-dir> --changes <changes.jsonl> | apply-pending [--remove-markers] [--skip-shapes] | reshard";
  if (command === "check") console.log(`${loadRecords(root).length} records match their provenance.`);
  else if (command === "descriptions") {
    // Every description the check rejects, with counts by kind and rule (issue #88).
    const problems = descriptionProblems(recordFiles(root).flatMap((file) => readJsonl(file)) as RecordEntry[]);
    if (args.includes("--json")) console.log(JSON.stringify(problems, null, 2));
    else {
      const count = (key: (p: (typeof problems)[number]) => string) =>
        [...problems.reduce((m, p) => m.set(key(p), (m.get(key(p)) ?? 0) + 1), new Map<string, number>())].sort();
      for (const p of problems) console.log(`${p.id}\t${p.rule}\t${p.description}`);
      console.log(`\n${new Set(problems.map((p) => p.id)).size} records, ${problems.length} problems`);
      for (const [k, n] of count((p) => p.kind)) console.log(`  kind ${k}: ${n}`);
      for (const [k, n] of count((p) => p.rule)) console.log(`  rule ${k}: ${n}`);
    }
  }
  else if (command === "add" && args.length === 2) {
    let result: AddBatchResult = { added: 0, skipped: 0, addedIds: [] };
    if (checkShapes) {
      writeCheckedAgainstShapes(
        () => result.addedIds,
        () => { result = addBatchDetailed(args[0], args[1], root); },
        "The batch",
        root,
      );
    } else {
      result = addBatchDetailed(args[0], args[1], root);
    }
    console.log(
      result.skipped
        ? `Added ${result.added} records; skipped ${result.skipped} already present.`
        : `Added ${result.added} records.`,
    );
  }
  else if (command === "change" && args[2] === "--changes" && args.length === 4) {
    // A changes file (rdf-kg-mcp draft_export): the store is edited here, not in place beforehand.
    let changed: string[] = [];
    if (checkShapes) {
      writeCheckedAgainstShapes(
        () => changeIds(args[3]),
        () => { changed = applyChanges(args[3], args[1], args[0], root); },
        "The changed records",
        root,
      );
    } else {
      changed = applyChanges(args[3], args[1], args[0], root);
    }
    console.log(`Recorded changes to ${changed.length} records from ${args[3]}.`);
  }
  else if (command === "change" && args.length >= 3 && !args.includes("--changes")) {
    if (checkShapes) {
      writeCheckedAgainstShapes(
        () => args.slice(2),
        () => recordChanges(args.slice(2), args[1], args[0], root),
        "The changed records",
        root,
      );
    } else {
      recordChanges(args.slice(2), args[1], args[0], root);
    }
    console.log(`Recorded changes to ${args.length - 2} records.`);
  } else if (command === "apply-pending" && args.every((a) => a === "--remove-markers" || a === "--skip-shapes")) {
    const removeMarkers = args.includes("--remove-markers");
    let results: ReturnType<typeof applyPending> = [];
    if (checkShapes && !args.includes("--skip-shapes")) {
      writeCheckedAgainstShapes(
        () => results.flatMap((r) => r.addedIds),
        () => { results = applyPending(root, { removeMarkers }); },
        "The pending batches",
        root,
      );
    } else {
      results = applyPending(root, { removeMarkers });
    }
    for (const r of results) console.log(`${r.dir}: added ${r.added} records${r.skipped ? `, skipped ${r.skipped} already present` : ""}.`);
    console.log(`${results.length} pending batches, ${results.reduce((n, r) => n + r.added, 0)} records added.`);
  } else if (command === "reshard" && !args.length) {
    console.log(`Placed ${reshardStore()} records in their shard files.`);
  } else {
    console.error(usage);
    process.exit(1);
  }
}
