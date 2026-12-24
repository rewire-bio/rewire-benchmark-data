import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { runRecipeSchema, validateRunRecipes } from "../shared/omics/run-recipe";
import { labelCache, readCache } from "../shared/omics/extract/label/cache";
import type { CatalogueRecord } from "../shared/omics/catalogue-query";
import { records, recordsById } from "./helpers/records";

/** Run recipes held to what their receipts show, and the label cache file. */
describe("a run recipe", () => {
  const withRecipes = records.filter((record) => Array.isArray(record.attributes.run_recipes));
  const executed = withRecipes
    .flatMap((record) => record.attributes.run_recipes as { instructions: { status: string; validation_receipt?: { scope: string } }[] }[])
    .find((recipe) => recipe.instructions.some((instruction) => instruction.validation_receipt))!;
  const change = (instruction: (found: (typeof executed)["instructions"][number]) => object) => ({
    ...executed,
    instructions: executed.instructions.map((found) => (found.validation_receipt ? instruction(found) : found)),
  });
  const messages = (recipe: unknown) => {
    const parsed = runRecipeSchema.safeParse(recipe);
    return parsed.success ? [] : parsed.error.issues.map((issue) => issue.message);
  };

  it("is accepted as the store holds it", () => {
    expect(messages(executed)).toEqual([]);
  });

  it("cannot claim the full protocol on a smoke receipt, or an execution without a receipt", () => {
    expect(messages(change((found) => ({ ...found, status: "smoke_tested", validation_receipt: { ...found.validation_receipt, scope: "full_protocol" } }))))
      .toContain("A smoke receipt cannot claim full-protocol execution");
    expect(messages(change((found) => ({ ...found, validation_receipt: undefined })))).toContain("Execution claims require a validation receipt");
  });

  it("applies only to an evaluation of the design record that owns it", () => {
    const evaluation = records.find((record) => record.kind === "evaluation" && record.attributes.reproduction !== undefined)!;
    const byId = recordsById as unknown as Map<string, CatalogueRecord>;
    expect(() => validateRunRecipes(evaluation as unknown as CatalogueRecord, byId)).not.toThrow();
    const elsewhere = { ...evaluation, links: evaluation.links.filter((link) => link.relation !== "assessment") };
    expect(() => validateRunRecipes(elsewhere as unknown as CatalogueRecord, byId)).toThrow("Recipe must belong to the evaluation's exact design record");
  });
});

describe("the label cache", () => {
  const entry = { answer: "accuracy" } as never;

  it("counts its entries and the questions it answered", () => {
    const cache = labelCache({ a: entry });
    expect([cache.entries, cache.hits]).toEqual([1, 0]);
    expect(cache.get("a")).toBe(entry);
    expect(cache.get("b")).toBeUndefined();
    cache.set("b", entry);
    expect([cache.entries, cache.hits]).toEqual([2, 1]);
    expect(labelCache().serialise()).toBeNull();
  });

  it("reads a file, starts empty without one or with an empty one, and refuses one that will not parse", () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "label-cache-"));
    const file = path.join(dir, "cache.json");
    expect(readCache(file).entries).toBe(0);
    fs.writeFileSync(file, " \n");
    expect(readCache(file).entries).toBe(0);
    fs.writeFileSync(file, labelCache({ a: entry }).serialise()!);
    expect(readCache(file).entries).toBe(1);
    fs.writeFileSync(file, "{ cut short");
    expect(() => readCache(file)).toThrow(`The label cache at ${file} will not parse, so a rerun would ask every question again`);
    fs.rmSync(dir, { recursive: true, force: true });
  });
});
