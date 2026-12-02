/** npm run discrepancies:stage: place the release's discrepancies at
 * public/omics/discrepancies/<release_id>.json so package-website.mjs lists them and
 * serving:publish uploads public.omics.discrepancies.<release_id>.json.gz on serving/<release_id>.
 * Copies public/kg/discrepancies.json when already built for this release; otherwise derives it
 * from kb/build/kb.sqlite (built by npm run boards). */
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import { normaliseDiscrepancies } from "../../shared/omics/discrepancies";

const releaseId: string = JSON.parse(fs.readFileSync("public/omics/manifest.json", "utf8")).release_id;
const kgFile = "public/kg/discrepancies.json";
const outDir = "public/omics/discrepancies";
const outFile = `${outDir}/${releaseId}.json`;

fs.rmSync(outDir, { recursive: true, force: true });
fs.mkdirSync(outDir, { recursive: true });

const hasCurrentKg =
  fs.existsSync(kgFile) &&
  JSON.parse(fs.readFileSync(kgFile, "utf8"))?.release_id === releaseId;

if (hasCurrentKg) {
  fs.copyFileSync(kgFile, outFile);
} else {
  execFileSync(
    "python3",
    ["kb/discrepancies.py", "--db", "kb/build/kb.sqlite", "--release", releaseId, "--out", outFile],
    { stdio: "inherit" },
  );
}

const parsed = normaliseDiscrepancies(JSON.parse(fs.readFileSync(outFile, "utf8")));
if (parsed.release_id !== releaseId) {
  throw new Error(`${outFile} names release ${parsed.release_id}, expected ${releaseId}`);
}
console.log(`${outFile}: ${parsed.discrepancies.length} discrepancies staged for packaging.`);
