import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import zlib from "node:zlib";
import { afterAll, describe, expect, it } from "vitest";
import { upsertRow } from "../scripts/archive/manifest";
import { putObject } from "../scripts/archive/objects";
import type { ManifestRow } from "../shared/archive/schema";
import { buildDecider, extractSource, layersOfSource } from "../shared/omics/extract/index";
import { layersOfObject, writeRegistry } from "../shared/omics/layers/registry";
import type { LayerRecord } from "../shared/omics/layers/types";

/** extractSource on a small archive made here: a page with a table, a page with none, a
 * spreadsheet, a plain text file, and a layer that failed its sanity check. */
const root = fs.mkdtempSync(path.join(os.tmpdir(), "extract-source-"));
afterAll(() => fs.rmSync(root, { recursive: true, force: true }));

const TABLE = "<!doctype html><html><body><p>Scores of two models.</p><table><thead><tr><th>Model</th><th>AUROC</th></tr></thead><tbody><tr><td>Alpha-1</td><td>0.912</td></tr><tr><td>Beta-2</td><td>0.871</td></tr></tbody></table></body></html>";
const PROSE = "<!doctype html><html><body><p>The benchmark holds 1,200 sequences and no table is printed on this page at all.</p></body></html>";
const NOTES = "Plain notes on the benchmark, with one figure in them: 0.5 of the sequences are held out.\n";
const SHEET = zlib.gunzipSync(fs.readFileSync("data/omics/use-case-coverage-cnv-20261009/artifacts/nardone2025-table-s1.xlsx.gz"));

async function archive(bytes: Buffer, mediaType: string, sources: string[], change: (record: LayerRecord) => LayerRecord = (record) => record): Promise<LayerRecord[]> {
  const { key } = putObject(bytes, root);
  const row: ManifestRow = {
    sha256: key, bytes: bytes.length, media_type: mediaType, layer: "exact-bytes", origin: `https://example.org/${key.slice(0, 8)}`, requested_url: null,
    first_seen_at: "2026-12-01T00:00:00Z", store: "r2", mirrors: [], visibility: "public", archive_tier: "t0-public", observed_licence: "CC-BY-4.0", exposure: "policy",
    derived_from: null, derivation: null, previous_path: null, source_ids: sources,
  };
  await upsertRow(row, root);
  return layersOfObject(row, bytes).records.map(change);
}

describe("extractSource", () => {
  it("reads tables by their grid and sheets by their cells, and says why it skipped the rest", async () => {
    const records = [
      ...(await archive(Buffer.from(TABLE), "text/html", ["source-page"])),
      ...(await archive(Buffer.from(PROSE), "text/html", ["source-page", "source-prose"])),
      ...(await archive(Buffer.from(NOTES), "text/plain", ["source-prose"])),
      ...(await archive(SHEET, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ["source-sheet"])),
      ...(await archive(Buffer.from(`${NOTES}A second copy that failed its check.\n`), "text/plain", ["source-sheet"], (record) => ({ ...record, sanity: "fail" }))),
    ];
    writeRegistry(records, root);
    const decider = buildDecider([{ id: "model-alpha", kind: "model", name: "Alpha-1" }]);

    const page = extractSource("source-page", decider, root);
    expect(page.candidates.map((candidate) => candidate.printed_value)).toEqual(["0.912", "0.871"]);
    expect(page.tally.layers).toHaveLength(1);
    // The page without a table has no grid, in a source that does hold one.
    expect(page.tally.skipped.map((skip) => skip.reason)).toEqual(["no_grid_for_layer"]);
    expect(page.tally.candidates).toBe(2);
    expect(page.tally.complete + page.tally.needs_completion).toBe(2);
    const undecided = page.candidates.flatMap((candidate) => candidate.undecided);
    expect(Object.values(page.tally.undecided_by_field).reduce((sum, n) => sum + n, 0)).toBe(undecided.length);
    expect(Object.values(page.tally.undecided_by_reason).reduce((sum, n) => sum + n, 0)).toBe(undecided.length);

    // A source with no grid at all: neither layer has a geometry to read.
    const prose = extractSource("source-prose", decider, root);
    expect(prose.candidates).toEqual([]);
    expect(prose.tally.skipped.map((skip) => skip.reason)).toEqual(["no_grid_for_normaliser", "no_grid_for_normaliser"]);
    expect(prose.tally).toMatchObject({ source_id: "source-prose", candidates: 0, complete: 0, needs_completion: 0, undecided_by_field: {}, undecided_by_reason: {} });

    const sheet = extractSource("source-sheet", decider, root);
    expect(sheet.candidates.length).toBeGreaterThan(0);
    expect(sheet.tally.layers.length).toBeGreaterThan(0);
    expect(sheet.tally.skipped.map((skip) => skip.reason)).toEqual(["layer_sanity_fail"]);
    expect(sheet.candidates.every((candidate) => candidate.source_id === "source-sheet")).toBe(true);

    expect(layersOfSource("source-page", root).map((record) => record.normaliser)).toEqual(["html-text@1", "html-text@1"]);
    expect(layersOfSource("source-nowhere", root)).toEqual([]);
  });
});
