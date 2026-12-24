import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";
import { indexLayer } from "../shared/omics/spans/offsets";
import { readJson, resolveJsonPointer, step } from "../shared/omics/spans/json";

/** The JSON reader and pointer resolver on documents written here: empty containers, string
 * escapes, a step into a scalar, and a dotted key that reads two ways. */
describe("reading a JSON document", () => {
  it("reads empty objects and arrays", () => {
    const root = readJson('{"a": {}, "b": [ ], "c": [{}]}')!;
    const member = (key: string) => root.members!.find((found) => found.key === key)!.node;
    expect(member("a")).toMatchObject({ kind: "object", members: [] });
    expect(member("b")).toMatchObject({ kind: "array", items: [] });
    expect(member("c").items).toHaveLength(1);
  });

  it("decodes the escapes of a string, in keys and in values", () => {
    const root = readJson('{"caf\\u00e9 \\"x\\"": "a\\\\b\\/c\\b\\f\\n\\r\\t"}')!;
    expect(root.members![0].key).toBe('café "x"');
    expect(step(root, 'café "x"')).toMatchObject({ ok: true });
  });

  it("is no document with an escape JSON does not have, or a string that never ends", () => {
    expect(readJson('{"a": "\\q"}')).toBeNull();
    expect(readJson('{"a": "\\')).toBeNull();
    expect(readJson('{"a": tru}')).toBeNull();
  });

  it("cannot step into a number, a string or null", () => {
    const root = readJson('{"n": 1, "s": "x", "z": null}')!;
    for (const key of ["n", "s", "z"]) {
      const scalar = step(root, key);
      expect(scalar.ok && step(scalar.node, "anything")).toEqual({ ok: false, reason: "not_a_container", token: "anything" });
    }
  });
});

describe("a dotted key selector", () => {
  const layerOf = (value: unknown) => {
    const text = JSON.stringify(value);
    return indexLayer(text, createHash("sha256").update(text).digest("hex"), "text-utf8@1");
  };
  const column = (value: string) => ({ key: "key", value, role: "column" as const });

  it("resolves when exactly one reading of the dots is printed", () => {
    const layer = layerOf({ data: [{ model: "deepgene", "cat_MCC": { "DNA Methyl.": 0.61 } }] });
    const found = resolveJsonPointer(layer, { path: "/data", selectors: [{ key: "model", value: "deepgene", role: "row" }, column("cat_MCC.DNA Methyl.")] });
    expect(found.ok && found.span.exact).toBe("0.61");
  });

  it("is refused when the dots read both as one key and as a path", () => {
    const layer = layerOf({ scores: { "a.b": 1, a: { b: 2 } } });
    const both = resolveJsonPointer(layer, { path: "/scores", selectors: [column("a.b")] });
    expect(both).toMatchObject({ ok: false, reason: "column_ambiguous" });
    const neither = resolveJsonPointer(layer, { path: "/scores", selectors: [column("a.c")] });
    expect(neither).toMatchObject({ ok: false, reason: "column_not_found" });
  });
});
