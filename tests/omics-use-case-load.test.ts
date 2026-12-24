import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { afterAll, describe, expect, it } from "vitest";
import type { RecordEntry } from "../scripts/omics/schema";
import { loadUseCaseReview, loadUseCases, useCaseInputFiles, useCaseRoot } from "../scripts/omics/use-cases";
import { records } from "./helpers/records";

/** Loading the reviewed use cases from the store as it is, and from copies of its review folder
 * and its source records with one thing wrong in each. */
const made: string[] = [];
afterAll(() => {
  for (const dir of made) fs.rmSync(dir, { recursive: true, force: true });
});
type Review = { files: Record<string, string>; source_artifacts: Record<string, string>; reviewed_at: string };
const review: Review = JSON.parse(fs.readFileSync(path.join(useCaseRoot, "review.json"), "utf8"));
const folder = (change: (dir: string, review: Review) => void = () => {}) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "use-cases-"));
  made.push(dir);
  fs.cpSync(useCaseRoot, dir, { recursive: true });
  const copy = structuredClone(review);
  change(dir, copy);
  fs.writeFileSync(path.join(dir, "review.json"), JSON.stringify(copy));
  return dir;
};
const sourceId = Object.keys(review.source_artifacts)[0];
const withSource = (change: (source: RecordEntry) => RecordEntry | null): RecordEntry[] =>
  records.flatMap((record) => {
    if (record.id !== sourceId) return [record];
    const changed = change(structuredClone(record));
    return changed ? [changed] : [];
  });

describe("loading the reviewed use cases", () => {
  it("returns the use cases, their source records and the reviewed source text of the store", () => {
    const loaded = loadUseCases(records)!;
    expect(loaded.sources.map((source) => source.id)).toEqual(Object.keys(review.source_artifacts).sort());
    expect(loaded.review.reviewed_at).toBe(review.reviewed_at);
    expect(Object.keys(loaded.sourceFiles).sort()).toEqual(Object.values(review.files).map((digest) => `use-case-source-${digest}.md`).sort());
    for (const [file, digest] of Object.entries(review.files))
      expect(loaded.sourceFiles[`use-case-source-${digest}.md`]).toBe(fs.readFileSync(path.join(useCaseRoot, file), "utf8"));
    expect(loaded.inputs.use_cases.length).toBe(records.filter((record) => record.kind === "use_case" && record.status !== "needs_review").length);
  });

  it("returns nothing for a store without use cases", () => {
    expect(loadUseCases(records.filter((record) => record.kind !== "use_case"))).toBeUndefined();
  });

  it("refuses a review that does not bind every source file, and a file changed since the review", () => {
    const unbound = folder((_dir, changed) => {
      delete changed.files[Object.keys(changed.files)[0]];
    });
    expect(() => loadUseCases(records, unbound)).toThrow("Use-case review must bind every documentation source artifact");
    const edited = folder((dir) => fs.appendFileSync(path.join(dir, "sources/amfr-pilot-readme.md"), "\nOne more line.\n"));
    expect(() => loadUseCases(records, edited)).toThrow("Use-case source changed since review: sources/amfr-pilot-readme.md");
  });

  it("refuses a source record that is missing, not bound to the reviewed bytes, or without its public copy", () => {
    expect(() => loadUseCases(withSource(() => null))).toThrow(`Use-case source record is missing from the store: ${sourceId}`);
    const unbound = (change: (source: RecordEntry) => void) => () =>
      loadUseCases(withSource((source) => {
        change(source);
        return source;
      }));
    expect(unbound((source) => void (source.status = "needs_review"))).toThrow(`Use-case source is not bound to reviewed bytes: ${sourceId}`);
    expect(unbound((source) => void (source.attributes.artifact_sha256 = "0".repeat(64)))).toThrow("is not bound to reviewed bytes");
    expect(unbound((source) => void (source.attributes.retrieved_at = "2099-01-01T00:00:00Z"))).toThrow("is not bound to reviewed bytes");
    expect(unbound((source) => void (source.attributes.url = "https://example.org/copy.md"))).toThrow(`Use-case source must expose its public content-addressed copy: ${sourceId}`);
  });
});

describe("the review folder", () => {
  it("lists its input files and reads its receipt, or neither when it is not there", () => {
    const dir = folder();
    expect(useCaseInputFiles(dir)).toEqual([...Object.keys(review.files).map((file) => path.join(dir, file)), path.join(dir, "review.json")]);
    expect(loadUseCaseReview(dir)?.reviewed_at).toBe(review.reviewed_at);
    const nowhere = path.join(dir, "not-here");
    expect(useCaseInputFiles(nowhere)).toEqual([]);
    expect(loadUseCaseReview(nowhere)).toBeUndefined();
  });
});
