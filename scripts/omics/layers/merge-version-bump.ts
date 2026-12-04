/** Merge a rebuilt layer registry after a normaliser version bump while preserving
 * committed PDF text layers.
 *
 * Usage: npx tsx scripts/omics/layers/merge-version-bump.ts <registry-before>
 *
 * Runners carry an older pdftotext version than the one that built part of the
 * committed registry, so a full `layers -- build` rewrites or drops PDF rows.
 * This keeps committed `pdf-text-layer@1` rows (refreshing `source_ids`, `store`,
 * and `visibility` from the archive manifest) and takes every rebuilt row for
 * all other normalisers and any newly archived PDF objects.
 */
import fs from "node:fs";
import { pathToFileURL } from "node:url";
import { readManifest } from "../../archive/manifest";
import {
  layerRecordSchema,
  readRegistry,
  readUnsupported,
  writeRegistry,
  writeUnsupported,
  type BuildProblem,
  type LayerRecord,
} from "../../../shared/omics/layers/index";

const PDF_NORMALISER = "pdf-text-layer@1";

const keyOf = (objectSha: string, containerPath: string | null): string =>
  `${objectSha}\t${containerPath ?? ""}`;

function readRegistryFile(filePath: string): LayerRecord[] {
  return fs
    .readFileSync(filePath, "utf8")
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => layerRecordSchema.parse(JSON.parse(line)));
}

export function mergeVersionBump(beforePath: string, root = "."): {
  keptPdf: number;
  rebuiltRows: number;
  totalRows: number;
  unsupportedRows: number;
} {
  const manifest = readManifest(root);
  const before = readRegistryFile(beforePath);
  const after = readRegistry(root);
  const afterUnsupported = readUnsupported(root);

  const keptPdfRows: LayerRecord[] = [];
  const keptPdfKeys = new Set<string>();
  for (const row of before) {
    if (row.normaliser !== PDF_NORMALISER) continue;
    const mRow = manifest.get(row.object_sha256);
    if (!mRow) continue;
    keptPdfKeys.add(keyOf(row.object_sha256, row.container_path));
    keptPdfRows.push({
      ...row,
      source_ids: [...mRow.source_ids].sort(),
      store: mRow.store,
      visibility: mRow.visibility,
    });
  }

  const rebuiltRows = after.filter(
    (row) => row.normaliser !== PDF_NORMALISER || !keptPdfKeys.has(keyOf(row.object_sha256, row.container_path)),
  );
  const merged = [...keptPdfRows, ...rebuiltRows];
  writeRegistry(merged, root);

  const filteredUnsupported: BuildProblem[] = afterUnsupported.filter(
    (item) => !keptPdfKeys.has(keyOf(item.object_sha256, item.container_path)),
  );
  writeUnsupported(filteredUnsupported, root);

  return {
    keptPdf: keptPdfRows.length,
    rebuiltRows: rebuiltRows.length,
    totalRows: merged.length,
    unsupportedRows: filteredUnsupported.length,
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const beforePath = process.argv[2];
  if (!beforePath) {
    console.error("Usage: npx tsx scripts/omics/layers/merge-version-bump.ts <registry-before>");
    process.exit(2);
  }
  const summary = mergeVersionBump(beforePath, process.cwd());
  console.log(
    `merged registry: ${summary.keptPdf} kept pdf rows, ${summary.rebuiltRows} rebuilt rows, ` +
      `${summary.totalRows} total rows, ${summary.unsupportedRows} unsupported rows`,
  );
}
