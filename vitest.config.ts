import { defineConfig } from "vitest/config";

// The three slowest files (two to twelve minutes each). A pull request that changes only records
// runs without them
// (npm run test:fast); one that changes code, main and releases run everything (npm test).
// The other release-building files cost about 30 seconds each and run everywhere.
const fullOnly = [
  "tests/prepared-catalogue.test.ts",
  "tests/omics-data.test.ts",
  "tests/omics-evidence-completion.test.ts",
];

// Workers default to the available cores; most test files load the full record store, so
// parallel files matter more than anything inside a test.
// Scripts that ran once and are kept because records cite them as the way their values were read:
// one adapter per benchmark, which no command runs (tests read the tables of two), and the store
// migrations. They are not run again, so they are left out of the coverage measure
// (npm run test:coverage). Everything else in scripts/, shared/ and lib/ is measured, tested or not.
const ranOnce = [
  ...["atom3d", "bend", "dart-eval", "flip", "geneb", "genomic-benchmarks", "gue", "hest", "mrnabench", "nabench"],
  ...["open-problems", "perturbench", "pfmbench", "proteingym", "tdc"],
  "proteinbench",
]
  .map((name) => `scripts/omics/extract/${name}.ts`)
  .concat("scripts/omics/extract-beacon.ts");
const migrations = ["scripts/omics/migrate-*.ts", "scripts/omics/fix-amp-mapping-hashes.ts"];
// The two halves of the paired measurement behind maintenance/reports/extract-vs-store-2026-11-19.md.
const measuredOnce = ["scripts/omics/extract/measure-store-spans.ts", "scripts/omics/extract/measure-vs-store.ts"];
// The run recipe generator, which docs/adr/0005-run-recipes.html records can no longer be re-run, and
// the builder of the 2026-09-19 acquisition batch, which reads that one dated folder.
const builtOnce = ["scripts/omics/recipes/**", "scripts/omics/acquisition/integrate.ts"];

export default defineConfig({
  test: {
    environment: "node",
    exclude: ["node_modules/**", "workbench/**", ...(process.env.TEST_SCOPE === "fast" ? fullOnly : [])],
    // Each test file in its own process, not a worker thread: tests of command entry files change
    // the working folder, which a thread may not do.
    pool: "forks",
    coverage: {
      provider: "v8",
      all: true,
      include: ["scripts/**", "shared/**", "lib/**"],
      exclude: ["**/*.test.ts", "**/tests/**", "**/*.d.ts", "**/*.d.mts", ...ranOnce, ...migrations, ...measuredOnce, ...builtOnce],
      reporter: ["text-summary", "json-summary", "json"],
      reportOnFailure: true,
      // Every measured line has a test but four in scripts/omics/spans/cli.ts that cannot run and
      // cannot be removed until the span figures are measured again: that file is one of the inputs
      // maintenance/reports/span-resolution-figures.json pins. 99.99% leaves room for those four
      // lines and no more than one other. .github/workflows/coverage-typescript.yml holds it.
      thresholds: { lines: 99.99 },
    },
  },
});
