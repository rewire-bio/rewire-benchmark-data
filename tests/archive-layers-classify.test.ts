import { describe, expect, it } from "vitest";
import { classify, decode, encodingOf } from "../shared/archive/layers/classify";

/** How bytes are read as text: the encodings told apart, each decoded, and markup that opens
 * with a comment. */
describe("the encoding of a file", () => {
  const utf16le = Buffer.concat([Buffer.from([0xff, 0xfe]), Buffer.from("Tm 61.5", "utf16le")]);
  const utf16be = Buffer.concat([Buffer.from([0xfe, 0xff]), Buffer.from("Tm 61.5", "utf16le").swap16()]);
  const bom = Buffer.concat([Buffer.from([0xef, 0xbb, 0xbf]), Buffer.from("accuracy é")]);
  const latin = Buffer.from("A long line of plain words with one accented letter: caf\xe9", "latin1");

  it("is read from a byte order mark, then from whether the bytes are UTF-8, then from how few are outside ASCII", () => {
    expect(encodingOf(bom)).toBe("utf-8-bom");
    expect(encodingOf(utf16le)).toBe("utf-16le");
    expect(encodingOf(utf16be)).toBe("utf-16be");
    expect(encodingOf(Buffer.from("accuracy é"))).toBe("utf-8");
    expect(encodingOf(latin)).toBe("latin-1");
  });

  it("is none for bytes that hold a NUL or are mostly outside ASCII", () => {
    expect(encodingOf(Buffer.from("ab\0cd"))).toBeNull();
    expect(encodingOf(Buffer.from([0x61, 0xe9, 0x00, 0x62]))).toBeNull();
    expect(encodingOf(Buffer.from([0xe9, 0xe8, 0xe7, 0x61]))).toBeNull();
  });

  it("decodes each encoding to the same characters, without the byte order mark", () => {
    expect(decode(bom, "utf-8-bom")).toBe("accuracy é");
    expect(decode(utf16le, "utf-16le")).toBe("Tm 61.5");
    expect(decode(utf16be, "utf-16be")).toBe("Tm 61.5");
    expect(decode(latin, "latin-1")).toMatch(/café$/);
    expect(decode(Buffer.from("accuracy é"), "utf-8")).toBe("accuracy é");
  });

  // A known fault, kept visible here. decode() means to read a big-endian UTF-16 file cut in the
  // middle of its last character, but it zeroes the odd byte instead of dropping it, and the
  // byte swap then refuses the odd length. classify.ts is one of the files the span figures in
  // maintenance/reports were measured on, so the fix goes in with the next measurement; change
  // this test to expect the text when it does.
  it("fails on a big-endian UTF-16 file with an odd number of bytes", () => {
    expect(() => decode(Buffer.concat([utf16be, Buffer.from([0x00])]), "utf-16be")).toThrow("multiple of 16-bits");
  });
});

describe("markup that opens with a comment", () => {
  it("is classed by the element after the comment", () => {
    expect(classify(Buffer.from("<!-- exported 2026 -->\n<article><front/></article>")).class).toBe("xml");
    expect(classify(Buffer.from("<!-- a note -->\n<html><body><p>Text</p></body></html>")).class).toBe("html");
  });

  it("is not markup when the comment never closes", () => {
    expect(["text", "unknown"]).toContain(classify(Buffer.from("<!-- never closed\n<article/>")).class);
  });
});
