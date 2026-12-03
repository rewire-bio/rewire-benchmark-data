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
export default defineConfig({
  test: {
    environment: "node",
    exclude: ["node_modules/**", "workbench/**", ...(process.env.TEST_SCOPE === "fast" ? fullOnly : [])],
  },
});
