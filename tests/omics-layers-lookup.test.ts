import { describe, expect, it } from "vitest";
import { coverageOf } from "../shared/omics/layers/coverage";
import { layerByHash, layersForObject, registry } from "../shared/omics/layers/index";

/** Looking a layer up by its object and by its own hash, and how a source that was never
 * fetched is counted. */
describe("the layer registry", () => {
  const record = registry()[0];

  it("lists every layer under one stored object", () => {
    const found = layersForObject(record.object_sha256);
    expect(found).toContainEqual(record);
    expect(found.every((layer) => layer.object_sha256 === record.object_sha256)).toBe(true);
    expect(layersForObject("0".repeat(64))).toEqual([]);
  });

  it("finds a layer by its own hash, or nothing", () => {
    expect(layerByHash(record.layer_sha256)?.layer_sha256).toBe(record.layer_sha256);
    expect(layerByHash("0".repeat(64))).toBeNull();
  });
});

describe("coverage of the sources", () => {
  it("counts a source no fetch receipt names as not captured", () => {
    const result = coverageOf(["source-never-fetched"], new Map(), []);
    expect(result.rows).toEqual([{
      source_id: "source-never-fetched", bucket: "no_capture", object_sha256: null, layer_sha256: null, sanity: null, characters: 0,
      source_class: "unknown", detail: "no fetch receipt names this source",
    }]);
  });
});
