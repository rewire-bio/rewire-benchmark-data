import { describe, expect, it } from "vitest";
import { changedInputs, inputDigest, retag, spanInputContent } from "../shared/omics/reports/figures";

/** The figures file's helpers on inputs the committed figures never give them. */
describe("what a result record contributes to the span figures", () => {
  it("reads a result with no attributes as one with no locator and no printed value", () => {
    expect(spanInputContent("line", { kind: "result", id: "r1", source_ids: "not a list", attributes: null })).toBe(
      JSON.stringify({ id: "r1", source_ids: [], locator: "", printed_value: "" }),
    );
  });
});

describe("the inputs a figures file records", () => {
  const input = (path: string, sha256: string) => ({ path, sha256 });

  it("gives one digest for the lot, which moves when any file's hash does", () => {
    const first = inputDigest([input("a.ts", "1"), input("b.ts", "2")]);
    expect(first).toMatch(/^[0-9a-f]{64}$/);
    expect(inputDigest([input("a.ts", "1"), input("b.ts", "2")])).toBe(first);
    expect(inputDigest([input("a.ts", "1"), input("b.ts", "3")])).not.toBe(first);
  });

  it("reports a measured file that is no longer there, and a file that was not measured", () => {
    expect(changedInputs([input("gone.ts", "1"), input("kept.ts", "2")], [input("kept.ts", "2"), input("new.ts", "3")])).toEqual([
      { path: "gone.ts", was: "1", now: "absent" },
      { path: "new.ts", was: "absent", now: "3" },
    ]);
  });
});

describe("rewriting the number in front of a tag", () => {
  it("rewrites a number on a later line and leaves the same digits on an earlier line alone", () => {
    const text = "In 2020 the store was empty.\nNow it resolves 2020 <!--figure:resolved--> results.\n";
    const { text: out, changed } = retag(text, { resolved: 2021 });
    expect(out).toBe("In 2020 the store was empty.\nNow it resolves 2021 <!--figure:resolved--> results.\n");
    expect(changed.map((mark) => mark.line)).toEqual([2]);
  });

  it("leaves a number alone when it stands on the line above its tag", () => {
    const text = "It resolves 12\n<!--figure:resolved--> results.\n";
    expect(retag(text, { resolved: 13 })).toEqual({ text, changed: [], unknown: [] });
  });
});
