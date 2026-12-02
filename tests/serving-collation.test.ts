import fs from "node:fs";
import { describe, expect, it } from "vitest";
import { build, fixtureFile, hanFile } from "../kb/tests/fixtures/collation.mjs";

// kb/collation.py imitates the collator the TypeScript serving builder sorts with. Its tests read
// orders written by Node; this checks that the Node running here, the one releases use, agrees.
describe("orders kb/collation.py is tested against", () => {
  const built = build();
  const committed = JSON.parse(fs.readFileSync(fixtureFile, "utf8"));

  it("are the orders this Node gives", () => {
    expect(built.fixture.locale_compare).toEqual(committed.locale_compare);
    expect(built.fixture.numeric).toEqual(committed.numeric);
  });

  it("include the order of the CJK Unified Ideographs this Node gives", () => {
    expect(built.han === fs.readFileSync(hanFile, "utf8"), "run node kb/tests/fixtures/collation.mjs on this Node and commit the result").toBe(true);
  });
});
