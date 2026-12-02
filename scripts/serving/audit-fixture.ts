/** Compare the two serving builders on a release that has audit files.
 * No current release republishes the audit history, so the audit tables (`audit_checks` and the
 * `audit` blob) are empty in every real comparison. This builds a fixture release with no records
 * and the audit files of a few whole runs from data/omics/audits, plus the published resolutions
 * and the checks they name, writes it with both builders and compares the two files.
 *   npx tsx scripts/serving/audit-fixture.ts <empty or missing directory>
 * Exits non-zero on any difference other than meta.generator_sha256.
 */
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { execFileSync } from "node:child_process";
import { buildRelease } from "../omics/release";
import { auditFiles, loadAudits } from "../omics/audit/release";
import { buildPreparedCatalogue } from "./sqlite";
import type { AuditBundle, AuditCheck, AuditIndexRow } from "../../shared/omics/audit";

// Whole runs, small enough to read, and large enough to fill more than one 550 kB check chunk.
const RUNS = [
  "audit-baseline-runs-2026-09-22",
  "audit-local-runs-2026-09-20",
  "audit-historical-2026-09-17-a757f4af4277-e684f582cb30",
  "audit-historical-2026-09-16-d74d282221a9-6e95d2aca7aa",
];

const directory = process.argv[2];
if (!directory) throw new Error("Usage: npx tsx scripts/serving/audit-fixture.ts <directory>");
if (fs.existsSync(directory) && fs.readdirSync(directory).length) throw new Error(`${directory} is not empty`);

const all = loadAudits();
const byId = new Map(all.checks.map((check) => [check.id, check]));
const wanted = new Set(all.checks.filter((check) => RUNS.includes(check.run_id)).map((check) => check.id));
// Every resolution, with the checks it names and their earlier checks, so the bundle stays valid.
const pending = all.resolutions.flatMap((r) => [...r.check_ids, ...r.followup_check_ids]);
while (pending.length) {
  const id = pending.pop()!;
  if (wanted.has(id)) continue;
  wanted.add(id);
  pending.push(...byId.get(id)!.prior_check_ids);
}
for (const id of [...wanted]) for (const prior of byId.get(id)!.prior_check_ids) wanted.add(prior);
const checks = all.checks.filter((check) => wanted.has(check.id));
const runIds = new Set(checks.map((check) => check.run_id));
// The resolutions' run is taken in part, so its counts are set to the part taken.
const runs = all.runs.filter((run) => runIds.has(run.id)).map((run) => {
  const scoped = checks.filter((check) => check.run_id === run.id);
  return { ...run, check_count: scoped.length, record_count: new Set(scoped.map((check) => check.record_id)).size };
});
const bundle: AuditBundle = { schema_version: "1.0", runs, checks, resolutions: all.resolutions };

const snapshot = buildRelease([], "2026-12-02T00:00:00Z", { entity_schema_version: "1.1" }).snapshot;
const releaseDir = path.join(directory, "release");
fs.mkdirSync(releaseDir, { recursive: true });
const catalogueBytes = Buffer.from(JSON.stringify(snapshot));
fs.writeFileSync(path.join(releaseDir, "catalogue.json"), catalogueBytes);
const { files } = auditFiles(bundle, snapshot.release_id);
for (const [name, text] of Object.entries(files)) fs.writeFileSync(path.join(releaseDir, name), text);

// The TypeScript builder, given the audit files as its command line reads them.
const readJson = (name: string) => JSON.parse(fs.readFileSync(path.join(releaseDir, name), "utf8"));
const chunks = new Map(
  fs.readdirSync(releaseDir).filter((name) => /^audit-checks-\d{6}\.json$/.test(name)).sort()
    .map((name) => [name.replace(/^audit-checks-|\.json$/g, ""), readJson(name) as AuditCheck[]] as const),
);
const typescript = path.join(directory, "typescript.sqlite");
buildPreparedCatalogue({
  snapshot,
  catalogueBytes,
  audit: { index: readJson("audit-index.json") as AuditIndexRow[], runs: readJson("audit-runs.json"), resolutions: readJson("audit-resolutions.json"), chunks },
  generatorSha256: "0".repeat(64),
  file: typescript,
});

// kb/serving.py, from a store database with no records and the same release directory.
const database = path.join(directory, "kb.sqlite");
execFileSync("python3", ["-c", [
  "import sqlite3, sys",
  "from unittest import mock",
  "sys.path.insert(0, 'kb')",
  "import migrate",
  "db = sqlite3.connect(sys.argv[1])",
  "with mock.patch.object(migrate, 'read_records', return_value=[]): migrate.load(db)",
  "migrate.derive(db)",
  "db.commit()",
].join("\n"), database], { stdio: "inherit" });
const kb = path.join(directory, `catalogue-${snapshot.release_id}.sqlite`);
execFileSync("python3", ["kb/serving.py", "--db", database, "--release-dir", releaseDir, "--out", kb], { stdio: "inherit" });

const sha = (file: string) => crypto.createHash("sha256").update(fs.readFileSync(file)).digest("hex").slice(0, 12);
console.log(`Fixture ${snapshot.release_id}: ${bundle.runs.length} runs, ${checks.length} checks, ${bundle.resolutions.length} resolutions, ` +
  `${chunks.size} check chunks; files ${sha(typescript)} (typescript) and ${sha(kb)} (kb)`);
try {
  execFileSync("python3", ["kb/tools/compare_serving.py", "--ignore-meta-key", "generator_sha256", typescript, kb], { stdio: "inherit" });
} catch {
  process.exit(1);
}
