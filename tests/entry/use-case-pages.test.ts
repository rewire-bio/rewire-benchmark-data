import fs from "node:fs";
import path from "node:path";
import { describe, expect, it, vi } from "vitest";
import { buildUseCaseArtifact, useCaseDeclaration, MAX_USE_CASE_RESPONSE_BYTES } from "../../shared/omics/use-cases";
import { fixture, reviewedInputs } from "../fixtures/use-case";
import { folderWith, runScript } from "../helpers/run-script";

const prepared = vi.hoisted(() => ({ opened: [] as string[], closed: 0, page: null as unknown }));
vi.mock("../../shared/omics/prepared-catalogue", () => ({
  openPreparedCatalogue: (file: string) => {
    prepared.opened.push(file);
    return { useCases: () => ({ get: () => prepared.page }), close: () => void prepared.closed++ };
  },
}));

const script = "scripts/release/check-use-case-pages.ts";

function release(withUseCases = true) {
  const { snapshot, useCase, draftMapping } = fixture();
  const inputs = reviewedInputs(snapshot, [useCase], [draftMapping]);
  snapshot.coverage = { use_cases: useCaseDeclaration(inputs) };
  const files: Record<string, string> = { "public/omics/catalogue.json": JSON.stringify(snapshot) };
  if (withUseCases) files[`public/omics/releases/${snapshot.release_id}/use-cases.json`] = JSON.stringify(buildUseCaseArtifact(snapshot, inputs));
  return { root: folderWith(files), id: snapshot.release_id as string };
}

describe("release/check-use-case-pages.ts", () => {
  it("says so when the release has no use cases", async () => {
    const { root, id } = release(false);
    const run = await runScript(script, { cwd: root });
    expect(run.code).toBe(0);
    expect(run.out).toBe(`${id} has no use cases.`);
  });

  it("pages every use case through the live query engine and prints each one's sizes", async () => {
    const { root, id } = release();
    const run = await runScript(script, { cwd: root });
    expect(run.error).toBeNull();
    expect(run.code).toBeNull();
    const lines = run.out.split("\n");
    expect(lines[0]).toBe(`Use-case pages of ${id} against the ${MAX_USE_CASE_RESPONSE_BYTES}-byte budget (live query engine):`);
    const [fixed, largest, pages, slug] = lines[2].split("\t");
    expect(slug).toBe("uc-1");
    expect(pages).toBe("2");
    expect(parseInt(fixed)).toBeLessThanOrEqual(parseInt(largest));
  });

  it("reads the prepared file when there is one, and fails a use case it does not serve or serves over budget", async () => {
    const { root, id } = release();
    fs.mkdirSync(path.join(root, "public/serving"));
    fs.writeFileSync(path.join(root, `public/serving/catalogue-${id}.sqlite`), "");
    prepared.page = null;
    const absent = await runScript(script, { cwd: root });
    expect(prepared.opened).toEqual([`public/serving/catalogue-${id}.sqlite`]);
    expect(absent.code).toBe(1);
    expect(absent.err).toContain("::error::Use case uc-1 cannot be served: not served");
    expect(absent.err).toContain("1 use case(s) cannot be served within the budget; do not publish this release.");
    expect(absent.out).toContain("(prepared file)");
    expect(prepared.closed).toBe(1);

    prepared.page = { mappings: [], evaluations_next_cursor: null, padding: "x".repeat(MAX_USE_CASE_RESPONSE_BYTES) };
    const large = await runScript(script, { cwd: root });
    expect(large.err).toMatch(/cannot be served: page of \d+ bytes at 20 per page/);
  });
});
