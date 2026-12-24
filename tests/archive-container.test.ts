import zlib from "node:zlib";
import { describe, expect, it } from "vitest";
import { defaultLimits, expandContainer, zipEntryNames } from "../shared/archive/layers/container";

/** Containers written by hand, byte by byte, so each thing the readers refuse has a case. */
const limits = (over: Partial<typeof defaultLimits>) => ({ ...defaultLimits, ...over });

/** A gzip stream with header fields `gzip -n` leaves out: an extra field, a file name. */
function gzipWith(data: string, options: { name?: string; extra?: Buffer; unterminatedName?: boolean }): Buffer {
  const plain = zlib.gzipSync(Buffer.from(data));
  const header = Buffer.from(plain.subarray(0, 10));
  const fields: Buffer[] = [];
  if (options.extra) {
    header[3] |= 0x04;
    const length = Buffer.alloc(2);
    length.writeUInt16LE(options.extra.length);
    fields.push(length, options.extra);
  }
  if (options.name !== undefined) {
    header[3] |= 0x08;
    fields.push(Buffer.from(options.name, "latin1"), Buffer.from([0]));
  }
  return Buffer.concat([header, ...fields, plain.subarray(10)]);
}

type TarEntry = { name: string; data?: string; type?: string; prefix?: string; size?: string };
function tar(entries: TarEntry[], end = true): Buffer {
  const blocks: Buffer[] = [];
  for (const entry of entries) {
    const data = Buffer.from(entry.data ?? "");
    const header = Buffer.alloc(512);
    header.write(entry.name, 0, 100, "utf8");
    header.write(entry.size ?? data.length.toString(8).padStart(11, "0"), 124, 12, "latin1");
    if (entry.type !== "") header.write(entry.type ?? "0", 156, 1, "latin1");
    header.write("ustar", 257, 5, "latin1");
    if (entry.prefix) header.write(entry.prefix, 345, 155, "utf8");
    blocks.push(header, data, Buffer.alloc((512 - (data.length % 512)) % 512));
  }
  if (end) blocks.push(Buffer.alloc(1024));
  return Buffer.concat(blocks);
}

type ZipEntry = { name: string; data?: string; method?: number; stored?: Buffer; compressed?: number; uncompressed?: number; localAt?: number; noLocal?: boolean };
function zip(entries: ZipEntry[], options: { count?: number; directoryAt?: number; comment?: string } = {}): Buffer {
  const locals: Buffer[] = [];
  const central: Buffer[] = [];
  let offset = 0;
  for (const entry of entries) {
    const data = Buffer.from(entry.data ?? "");
    const method = entry.method ?? 0;
    const stored = entry.stored ?? (method === 8 ? zlib.deflateRawSync(data) : data);
    const name = Buffer.from(entry.name);
    const local = Buffer.alloc(30);
    local.writeUInt32LE(entry.noLocal ? 0 : 0x04034b50, 0);
    local.writeUInt16LE(name.length, 26);
    const directory = Buffer.alloc(46);
    directory.writeUInt32LE(0x02014b50, 0);
    directory.writeUInt16LE(method, 10);
    directory.writeUInt32LE(entry.compressed ?? stored.length, 20);
    directory.writeUInt32LE(entry.uncompressed ?? data.length, 24);
    directory.writeUInt16LE(name.length, 28);
    directory.writeUInt32LE(entry.localAt ?? offset, 42);
    central.push(directory, name);
    locals.push(local, name, stored);
    offset += 30 + name.length + stored.length;
  }
  const directory = Buffer.concat(central);
  const comment = Buffer.from(options.comment ?? "");
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(options.count ?? entries.length, 10);
  end.writeUInt32LE(directory.length, 12);
  end.writeUInt32LE(options.directoryAt ?? offset, 16);
  end.writeUInt16LE(comment.length, 20);
  return Buffer.concat([...locals, directory, end, comment]);
}

describe("gzip", () => {
  it("names the member after the header's file name, or content when it has none", () => {
    expect(expandContainer(zlib.gzipSync("abc")).members.map((member) => [member.path, member.bytes.toString()])).toEqual([["content", "abc"]]);
    expect(expandContainer(gzipWith("abc", { name: "table.tsv" })).members[0].path).toBe("table.tsv");
    expect(expandContainer(gzipWith("abc", { name: "table.tsv", extra: Buffer.from("extra") })).members[0].path).toBe("table.tsv");
  });

  it("reports a stream that does not expand, or expands past the member limit", () => {
    const broken = expandContainer(Buffer.concat([zlib.gzipSync("abc").subarray(0, 12), Buffer.from("not deflate")]));
    expect(broken.members).toEqual([]);
    expect(broken.problems[0]).toMatch(/^gzip expansion failed: /);
    expect(expandContainer(zlib.gzipSync("x".repeat(100)), limits({ maxMemberBytes: 10 })).problems[0]).toMatch(/^gzip expansion failed: /);
  });
});

describe("tar", () => {
  it("reads files, with the ustar prefix and a GNU long name, and skips what is not a file", () => {
    const out = expandContainer(
      tar([
        { name: "a.txt", data: "alpha" },
        { name: "dir/", type: "5" },
        { name: "b.txt", data: "beta", prefix: "deep/folder" },
        { name: "././@LongLink", data: "a/very/long/name.txt\0", type: "L" },
        { name: "truncated", data: "gamma" },
        { name: "old.txt", data: "delta", type: "" },
      ]),
    );
    expect(out.kind).toBe("tar");
    expect(out.problems).toEqual([]);
    expect(out.members.map((member) => [member.path, member.bytes.toString()])).toEqual([
      ["a.txt", "alpha"],
      ["deep/folder/b.txt", "beta"],
      ["a/very/long/name.txt", "gamma"],
      ["old.txt", "delta"],
    ]);
    expect(out.members[0].sha256).toMatch(/^[a-f0-9]{64}$/);
  });

  it("stops at a size it cannot read and at a member that runs past the end", () => {
    expect(expandContainer(tar([{ name: "a.txt", data: "alpha" }, { name: "b.txt", size: "zzz" }])).problems).toEqual(["tar header at offset 1024 has an unreadable size field"]);
    expect(expandContainer(tar([{ name: "b.txt", size: "00000007777" }], false)).problems).toEqual(["tar member b.txt runs past the end of the archive"]);
    expect(expandContainer(tar([{ name: "ok", data: "x" }, { name: "", size: "00000007777" }], false)).problems).toEqual(["tar member (unnamed) runs past the end of the archive"]);
    expect(expandContainer(tar([{ name: "empty", size: "" }])).members.map((member) => member.bytes.length)).toEqual([0]);
  });

  it("keeps to the limits on members, member size and total size", () => {
    const three = tar([{ name: "a", data: "12345" }, { name: "b", data: "1234567890" }, { name: "c", data: "12345" }]);
    expect(expandContainer(three, limits({ maxMembers: 1 }))).toMatchObject({ members: [{ path: "a" }], problems: ["tar holds more than 1 members; the rest were not read"] });
    const sized = expandContainer(three, limits({ maxMemberBytes: 6 }));
    expect(sized.members.map((member) => member.path)).toEqual(["a", "c"]);
    expect(sized.problems).toEqual(["tar member b is 10 bytes, over the 6 byte member limit"]);
    expect(expandContainer(three, limits({ maxTotalBytes: 12 }))).toMatchObject({ members: [{ path: "a" }], problems: ["tar expands past the 12 byte total limit at member b"] });
  });
});

describe("zip", () => {
  it("reads stored and deflated members and skips folders, with a trailing comment", () => {
    const out = expandContainer(zip([{ name: "folder/" }, { name: "folder/a.txt", data: "alpha" }, { name: "b.txt", data: "beta beta beta", method: 8 }], { comment: "made by hand" }));
    expect(out.kind).toBe("zip");
    expect(out.problems).toEqual([]);
    expect(out.members.map((member) => [member.path, member.bytes.toString()])).toEqual([["folder/a.txt", "alpha"], ["b.txt", "beta beta beta"]]);
  });

  it("reports a directory it cannot find or read", () => {
    expect(expandContainer(Buffer.from("PK\u0003\u0004 not a zip at all, only the first two letters"))).toEqual({ kind: "zip", members: [], problems: ["no zip end of central directory record"] });
    expect(expandContainer(zip([{ name: "a", data: "x" }], { directoryAt: 0xffffffff })).problems).toEqual(["zip64 central directory, no reader"]);
    expect(expandContainer(zip([{ name: "a", data: "x" }], { count: 2 })).problems).toEqual(["zip central directory entry 1 is not where the record says"]);
    expect(expandContainer(zip([{ name: "a", data: "x" }], { directoryAt: 1 })).problems).toEqual(["zip central directory entry 0 is not where the record says"]);
  });

  it("reports each member it cannot read and carries on", () => {
    const out = expandContainer(
      zip([
        { name: "zip64", data: "x", compressed: 0xffffffff },
        { name: "nowhere", data: "x", localAt: 0x7fffffff },
        { name: "unsigned", data: "x", noLocal: true },
        { name: "short", data: "x", compressed: 0x100000 },
        { name: "lzma", data: "x", method: 14 },
        { name: "garbled", data: "x", method: 8, stored: Buffer.from([0xff, 0xff, 0xff, 0xff]) },
        { name: "good", data: "kept" },
      ]),
    );
    expect(out.problems).toEqual([
      "zip member zip64 uses zip64 fields, no reader",
      "zip member nowhere has no local header at the recorded offset",
      "zip member unsigned has no local header at the recorded offset",
      "zip member short is truncated",
      "zip member lzma uses compression method 14, no reader",
      expect.stringMatching(/^zip member garbled did not expand: /),
    ]);
    expect(out.members.map((member) => member.path)).toEqual(["good"]);
  });

  it("keeps to the limits on members, member size and total size", () => {
    const three = zip([{ name: "a", data: "12345" }, { name: "b", data: "1234567890" }, { name: "c", data: "12345" }]);
    expect(expandContainer(three, limits({ maxMembers: 1 }))).toMatchObject({ members: [{ path: "a" }], problems: ["zip holds more than 1 members; the rest were not read"] });
    const sized = expandContainer(three, limits({ maxMemberBytes: 6 }));
    expect(sized.members.map((member) => member.path)).toEqual(["a", "c"]);
    expect(sized.problems).toEqual(["zip member b is 10 bytes, over the 6 byte member limit"]);
    expect(expandContainer(three, limits({ maxTotalBytes: 12 }))).toMatchObject({ members: [{ path: "a" }], problems: ["zip expands past the 12 byte total limit at member b"] });
  });

  it("lists member names without expanding them", () => {
    const names = [{ name: "docProps/app.xml" }, { name: "xl/workbook.xml" }, { name: "xl/styles.xml" }];
    expect(zipEntryNames(zip(names))).toEqual(["docProps/app.xml", "xl/workbook.xml", "xl/styles.xml"]);
    expect(zipEntryNames(zip(names), 2)).toEqual(["docProps/app.xml", "xl/workbook.xml"]);
    expect(zipEntryNames(zip(names, { count: 5 }))).toEqual(["docProps/app.xml", "xl/workbook.xml", "xl/styles.xml"]);
    expect(zipEntryNames(zip(names, { directoryAt: 0xffffffff }))).toEqual([]);
    expect(zipEntryNames(Buffer.from("PK no directory in these bytes"))).toEqual([]);
  });
});

describe("expandContainer", () => {
  it("refuses bytes that are not a container", () => {
    expect(() => expandContainer(Buffer.from("%PDF-1.7"))).toThrow("expandContainer was given bytes that are not gzip, zip or tar");
    expect(() => expandContainer(Buffer.alloc(0))).toThrow("not gzip, zip or tar");
  });
});
