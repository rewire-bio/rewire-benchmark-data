/** End-to-end tests for kb/ingest.py using the TypeScript archive, layers, extract, and records tools. */
import { execFile, execFileSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import zlib from "node:zlib";
import { createHash } from "node:crypto";
import { promisify } from "node:util";
import { afterEach, describe, expect, it } from "vitest";
import { verifyObjects, readManifest } from "../scripts/archive/manifest";
import { loadRecords } from "../scripts/omics/records";
import { hasPdftotext } from "../shared/archive/layers/index";

const execFileAsync = promisify(execFile);

const roots: string[] = [];
const servers: http.Server[] = [];

afterEach(async () => {
  roots.splice(0).forEach((root) => fs.rmSync(root, { recursive: true, force: true }));
  await Promise.all(servers.splice(0).map((server) => new Promise((resolve) => server.close(resolve))));
});

const repoRoot = path.resolve(__dirname, "..");

function initStore(): string {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "kb-ingest-ts-"));
  roots.push(root);
  fs.writeFileSync(path.join(root, ".gitignore"), "/data/archive/cache/\nkb/build/\n");
  fs.mkdirSync(path.join(root, "data/entities"), { recursive: true });
  fs.writeFileSync(path.join(root, "data/entities/sources.jsonl"), "");
  execFileSync("git", ["init", "-q"], { cwd: root });
  execFileSync("git", ["config", "user.email", "test@rewire.it"], { cwd: root });
  execFileSync("git", ["config", "user.name", "Test Runner"], { cwd: root });
  execFileSync("git", ["add", "."], { cwd: root });
  execFileSync("git", ["commit", "-q", "-m", "init"], { cwd: root });
  return root;
}

async function serve(handler: http.RequestListener): Promise<string> {
  const server = http.createServer(handler);
  servers.push(server);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const addr = server.address();
  if (!addr || typeof addr === "string") throw new Error("no server address");
  return `http://127.0.0.1:${addr.port}`;
}

describe("kb/ingest.py with archive, layers, extract, and records CLIs", () => {
  it("ingests the fixture paper twice with byte-identical candidates and receipt hash", () => {
    const root = initStore();
    const out1 = path.join(root, "kb/build/out1");
    const out2 = path.join(root, "kb/build/out2");
    const fixture = path.join(repoRoot, "kb/tests/fixtures/ingest_paper");

    execFileSync("python3", ["kb/ingest.py", fixture, "--root", root, "--out", out1, "--date", "2026-12-01"], {
      cwd: repoRoot,
    });
    const receipt1 = JSON.parse(fs.readFileSync(path.join(out1, "ingest.json"), "utf8"));
    expect(receipt1.study_key).toBe("doi:10.9999/rewire.fixture.ingest.1");
    expect(receipt1.totals).toEqual({ sources: 1, tables: 3, candidate_cells: 27 });
    expect(receipt1.used_for_tables[0].copy_kind).toBe("jats_xml");
    expect(receipt1.tool_versions.pipeline).toBe("ts-archive-layers-extract");

    const records = loadRecords(root);
    expect(records).toHaveLength(1);
    const verified = verifyObjects(root);
    expect(verified.missing).toEqual([]);
    expect(verified.corrupt).toEqual([]);

    execFileSync("git", ["add", "data/entities", "data/provenance", "data/archive/objects", "data/omics/layers"], {
      cwd: root,
    });
    execFileSync("git", ["commit", "-q", "-m", "run1"], { cwd: root });

    execFileSync("python3", ["kb/ingest.py", fixture, "--root", root, "--out", out2, "--date", "2026-12-02"], {
      cwd: repoRoot,
    });
    const receipt2 = JSON.parse(fs.readFileSync(path.join(out2, "ingest.json"), "utf8"));
    expect(fs.readFileSync(path.join(out2, "candidates.jsonl"))).toEqual(
      fs.readFileSync(path.join(out1, "candidates.jsonl")),
    );
    expect(receipt2.output_sha256).toBe(receipt1.output_sha256);
    expect(fs.readFileSync(path.join(out2, "ingest.json"))).toEqual(fs.readFileSync(path.join(out1, "ingest.json")));
    expect(loadRecords(root)).toHaveLength(1);

    const status = execFileSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).trim();
    expect(status).toBe("");

    const prom1 = path.join(root, "kb/build/prom1");
    const prom2 = path.join(root, "kb/build/prom2");
    execFileSync(
      "python3",
      ["kb/promote.py", out1, "--root", root, "--out", prom1, "--store-commit", "ts-test-commit", "--no-label"],
      { cwd: repoRoot },
    );
    execFileSync(
      "python3",
      ["kb/promote.py", out1, "--root", root, "--out", prom2, "--store-commit", "ts-test-commit", "--no-label"],
      { cwd: repoRoot },
    );
    expect(fs.readFileSync(path.join(prom2, "batch.jsonl"))).toEqual(fs.readFileSync(path.join(prom1, "batch.jsonl")));
    expect(fs.readFileSync(path.join(prom2, "promote.json"))).toEqual(fs.readFileSync(path.join(prom1, "promote.json")));

    const promReceipt = JSON.parse(fs.readFileSync(path.join(prom1, "promote.json"), "utf8"));
    expect(promReceipt.totals.records).toBe(26);
    expect(promReceipt.totals.results_created).toBe(14);
    expect(promReceipt.tables.map((t: { shape: string }) => t.shape)).toEqual([
      "systems_in_rows",
      "systems_in_columns",
      "refused",
    ]);

    execFileSync(
      "npx",
      ["tsx", "scripts/agents/intake-check.ts", "--promoted", "--root", root, path.join(prom1, "batch.jsonl")],
      { cwd: repoRoot, encoding: "utf8" },
    );

    const addOut1 = execFileSync(
      "npx",
      ["tsx", "scripts/omics/records.ts", "add", "--root", root, path.join(prom1, "batch.jsonl"), "fixture-promote-1"],
      { cwd: repoRoot, encoding: "utf8" },
    );
    expect(addOut1).toContain("Added 26 records.");
    expect(loadRecords(root)).toHaveLength(27);

    execFileSync("git", ["add", "data"], { cwd: root });
    execFileSync("git", ["commit", "-q", "-m", "promoted"], { cwd: root });

    const prom3 = path.join(root, "kb/build/prom3");
    execFileSync(
      "python3",
      ["kb/promote.py", out1, "--root", root, "--out", prom3, "--store-commit", "ts-test-commit", "--no-label"],
      { cwd: repoRoot },
    );
    expect(fs.readFileSync(path.join(prom3, "batch.jsonl"))).toEqual(fs.readFileSync(path.join(prom1, "batch.jsonl")));
    const promReceipt3 = JSON.parse(fs.readFileSync(path.join(prom3, "promote.json"), "utf8"));
    expect(promReceipt3.totals.needs_parent).toBe(3);
    expect(promReceipt3.totals.configurations_new).toBe(0);

    const addOut2 = execFileSync(
      "npx",
      ["tsx", "scripts/omics/records.ts", "add", "--root", root, path.join(prom3, "batch.jsonl"), "fixture-promote-1"],
      { cwd: repoRoot, encoding: "utf8" },
    );
    expect(addOut2).toContain("Added 0 records; skipped 26 already present.");
    expect(execFileSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).trim()).toBe("");
  });

  it("refuses a paywalled page honestly without spoofing and ingests a PDF with zero candidates", async () => {
    const root = initStore();
    const pdfBytes = zlib.gunzipSync(
      fs.readFileSync(path.join(repoRoot, "data/omics/lit-rna-other-20261011-khoo2026/artifacts/2610.02249v1.pdf.gz")),
    );
    const pdfHash = createHash("sha256").update(pdfBytes).digest("hex");
    let seenUserAgent = "";
    const base = await serve((req, res) => {
      seenUserAgent = String(req.headers["user-agent"] ?? "");
      if (req.url === "/gated") {
        res.writeHead(403, { "Content-Type": "text/html" });
        res.end("<html><body><p>Purchase access to continue</p></body></html>");
        return;
      }
      if (req.url === "/paper.pdf") {
        res.writeHead(200, { "Content-Type": "application/pdf" });
        res.end(pdfBytes);
        return;
      }
      res.writeHead(404);
      res.end("not found");
    });

    const outGated = path.join(root, "kb/build/gated");
    // Must be async so the in-process HTTP server can answer requests while Python runs.
    await execFileAsync("python3", ["kb/ingest.py", `${base}/gated`, "--root", root, "--out", outGated, "--date", "2026-12-02"], {
      cwd: repoRoot,
    });
    const gatedReceipt = JSON.parse(fs.readFileSync(path.join(outGated, "ingest.json"), "utf8"));
    expect(seenUserAgent).toContain("rewire-benchmark-data");
    expect(gatedReceipt.refusals.some((r: { reason: string }) => r.reason === "not retrievable by program")).toBe(true);
    expect(gatedReceipt.totals.candidate_cells).toBe(0);

    const outPdf = path.join(root, "kb/build/pdf");
    await execFileAsync("python3", ["kb/ingest.py", `${base}/paper.pdf`, "--root", root, "--out", outPdf, "--date", "2026-12-02"], {
      cwd: repoRoot,
    });
    const pdfReceipt = JSON.parse(fs.readFileSync(path.join(outPdf, "ingest.json"), "utf8"));
    expect(pdfReceipt.totals.sources).toBe(1);
    expect(pdfReceipt.totals.candidate_cells).toBe(0);
    expect(pdfReceipt.sources[0].artifact_sha256).toBe(pdfHash);
    expect(readManifest(root).has(pdfHash)).toBe(true);
    const expectedPdfReason = hasPdftotext()
      ? (r: { reason: string }) => r.reason === "no_grid_for_normaliser"
      : (r: { reason: string }) => r.reason.includes("pdftotext is not installed");
    expect(pdfReceipt.refusals.some(expectedPdfReason)).toBe(true);
  });
});
