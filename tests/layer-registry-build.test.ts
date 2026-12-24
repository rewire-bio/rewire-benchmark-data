import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createHash } from "node:crypto";
import zlib from "node:zlib";
import { describe, expect, it, vi } from "vitest";
import type { ManifestRow } from "../shared/archive/schema";
import {
  buildRegistry,
  layersOfObject,
  pdfPageCount,
  readRegistry,
  readUnsupported,
  registryPath,
  serialiseRegistry,
  serialiseUnsupported,
  unsupportedPath,
  writeRegistry,
  writeUnsupported,
} from "../shared/omics/layers/registry";

/** Building the registry from objects made here, so it does not need the archive's bytes:
 * tests/omics-layer-registry.test.ts covers the committed registry against the real store. */
const m = vi.hoisted(() => ({ refuse: "" }));
vi.mock("../shared/archive/layers/index", async (original) => {
  const real = await original<typeof import("../shared/archive/layers/index")>();
  return {
    ...real,
    layerOf: (...args: Parameters<typeof real.layerOf>) => {
      if (m.refuse) throw new Error(m.refuse);
      return real.layerOf(...args);
    },
  };
});

const sha = (bytes: Buffer) => createHash("sha256").update(bytes).digest("hex");
const row = (bytes: Buffer, mediaType: string | null = null): ManifestRow =>
  ({ sha256: sha(bytes), media_type: mediaType, source_ids: ["source-b", "source-a"], visibility: "public", store: "bucket" }) as unknown as ManifestRow;
const page = (cell: string, prose = "Results of the evaluation. ".repeat(20)) => Buffer.from(`<!doctype html><html><body><p>${prose}</p><table><tr><th>Model</th><th>AUROC</th></tr><tr><td>${cell}</td><td>0.91</td></tr></table></body></html>`);

describe("layersOfObject", () => {
  it("gives a page with a table a text layer and a grid, with the row's sources sorted", () => {
    const bytes = page("Alpha");
    const built = layersOfObject(row(bytes, "text/html"), bytes);
    expect(built.unsupported).toEqual([]);
    expect(built.unreadable).toEqual([]);
    expect(built.records).toHaveLength(2);
    expect(built.records.every((record) => record.object_sha256 === sha(bytes) && record.container_path === null)).toBe(true);
    expect(built.records[0]).toMatchObject({ source_ids: ["source-a", "source-b"], visibility: "public", store: "bucket", sanity: "pass" });
    expect(new Set(built.records.map((record) => record.normaliser)).size).toBe(2);
  });

  it("gives the grid the verdict of a text layer that is worse than its own", () => {
    const bytes = page("Alpha", "\uFFFD".repeat(4000));
    const [text, grid] = layersOfObject(row(bytes, "text/html"), bytes).records;
    expect(text.sanity).not.toBe("pass");
    expect(grid.sanity).toBe(text.sanity);
    expect(grid.sanity_reasons).toEqual([`the text layer this grid addresses is ${text.sanity}: ${text.sanity_reasons.join("; ")}`]);
  });

  it("reports an object with no layer, a container member by its path, and bytes the derivation refuses", () => {
    const image = Buffer.concat([Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]), Buffer.alloc(64)]);
    const plain = layersOfObject(row(image, "image/png"), image);
    expect(plain.records).toEqual([]);
    expect(plain.unsupported).toEqual([{ object_sha256: sha(image), container_path: null, reason: expect.any(String) }]);

    const packed = zlib.gzipSync(page("Alpha"));
    const member = layersOfObject(row(packed), packed);
    expect(member.records.map((record) => record.container_path)).toEqual(["content", "content"]);
    expect(member.records[0].derived_from).toBe(sha(page("Alpha")));

    m.refuse = "cannot classify";
    try {
      expect(layersOfObject(row(image), image)).toEqual({ records: [], unsupported: [], unreadable: [{ object_sha256: sha(image), container_path: null, reason: "cannot classify" }] });
    } finally {
      m.refuse = "";
    }
  });
});

describe("buildRegistry", () => {
  it("reads each object, reports the ones it cannot, and sorts the rows", () => {
    const held = [page("Alpha"), page("Beta"), Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0])];
    const missing = Buffer.from("not held");
    const store = new Map(held.map((bytes) => [sha(bytes), bytes]));
    const progress: [string, number][] = [];
    const read = (id: string) => {
      const bytes = store.get(id);
      if (!bytes) throw new Error(`object ${id} is not held`);
      return bytes;
    };
    const rows = [row(held[0], "text/html"), row(missing), row(held[1], "text/html"), row(held[2], "image/png")];
    const built = buildRegistry(rows, read, (id, done) => progress.push([id, done]));
    expect(progress).toEqual(rows.map((item, index) => [item.sha256, index + 1]));
    expect(built.unreadable).toEqual([{ object_sha256: sha(missing), container_path: null, reason: `object ${sha(missing)} is not held` }]);
    expect(built.unsupported.map((problem) => problem.object_sha256)).toEqual([sha(held[2])]);
    expect(built.records).toHaveLength(4);
    expect(built.records.map((record) => record.layer_sha256)).toEqual(built.records.map((record) => record.layer_sha256).sort());
    expect(buildRegistry(rows, read).records).toEqual(built.records);
  });

  it("orders a layer reached from two objects by object, then by path inside the container", () => {
    const inner = page("Alpha");
    const first = zlib.gzipSync(inner, { level: 1 });
    const second = zlib.gzipSync(inner, { level: 9 });
    const store = new Map([inner, first, second].map((bytes) => [sha(bytes), bytes]));
    const built = buildRegistry([row(second), row(inner, "text/html"), row(first)], (id) => store.get(id)!);
    const text = built.records.filter((record) => record.layer_sha256 === built.records[0].layer_sha256);
    expect(text.map((record) => record.object_sha256)).toEqual([...new Set([sha(inner), sha(first), sha(second)])].sort());
    expect(serialiseRegistry([...built.records].reverse())).toBe(serialiseRegistry(built.records));
  });
});

describe("a container holding the same file twice", () => {
  it("orders the two rows of one layer by their path inside the container", () => {
    const inner = page("Alpha");
    const entry = (name: string) => {
      const header = Buffer.alloc(512);
      header.write(name, 0, 100, "utf8");
      header.write(inner.length.toString(8).padStart(11, "0"), 124, 12, "latin1");
      header.write("0", 156, 1, "latin1");
      header.write("ustar", 257, 5, "latin1");
      return Buffer.concat([header, inner, Buffer.alloc((512 - (inner.length % 512)) % 512)]);
    };
    const tar = Buffer.concat([entry("z/copy.html"), entry("a/copy.html"), Buffer.alloc(1024)]);
    const built = buildRegistry([row(tar)], () => tar);
    const text = built.records.filter((record) => record.layer_sha256 === built.records[0].layer_sha256);
    expect(text.map((record) => record.container_path)).toEqual(["a/copy.html", "z/copy.html"]);
  });
});

describe("the registry files", () => {
  it("writes and reads back the registry and the list of objects without a layer", () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "layer-registry-"));
    expect(readRegistry(root)).toEqual([]);
    expect(readUnsupported(root)).toEqual([]);
    const bytes = page("Alpha");
    const { records } = layersOfObject(row(bytes, "text/html"), bytes);
    writeRegistry(records, root);
    expect(readRegistry(root)).toEqual([...records].sort((a, b) => (a.layer_sha256 < b.layer_sha256 ? -1 : 1)));
    expect(fs.readFileSync(registryPath(root), "utf8")).toBe(serialiseRegistry(records));
    expect(serialiseRegistry([])).toBe("");

    const problems = [
      { object_sha256: "b".repeat(64), container_path: null, reason: "no reader" },
      { object_sha256: "a".repeat(64), container_path: "z.bin", reason: "no reader" },
      { object_sha256: "a".repeat(64), container_path: "a.bin", reason: "second" },
      { object_sha256: "a".repeat(64), container_path: "a.bin", reason: "first" },
      { object_sha256: "a".repeat(64), container_path: "a.bin", reason: "first" },
      { object_sha256: "a".repeat(64), container_path: null, reason: "whole object" },
    ];
    writeUnsupported(problems, root);
    expect(readUnsupported(root).map((problem) => [problem.object_sha256[0], problem.container_path, problem.reason])).toEqual([
      ["a", null, "whole object"],
      ["a", "a.bin", "first"],
      ["a", "a.bin", "first"],
      ["a", "a.bin", "second"],
      ["a", "z.bin", "no reader"],
      ["b", null, "no reader"],
    ]);
    expect(fs.readFileSync(unsupportedPath(root), "utf8")).toBe(serialiseUnsupported(problems));
    expect(serialiseUnsupported([])).toBe("");
  });

  it("names the line of a registry row that is not a layer record", () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), "layer-registry-"));
    fs.mkdirSync(path.dirname(registryPath(root)), { recursive: true });
    fs.writeFileSync(registryPath(root), '\n{"layer_sha256":"short"}\n');
    expect(() => readRegistry(root)).toThrow(/^data\/omics\/layers\/registry\.jsonl line 1: /);
  });
});

describe("pdfPageCount", () => {
  it("is null for bytes pdfinfo cannot read", () => {
    expect(pdfPageCount(Buffer.from("not a pdf"))).toBeNull();
  });
});
