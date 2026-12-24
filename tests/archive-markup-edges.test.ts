import { describe, expect, it } from "vitest";
import { htmlRules } from "../shared/archive/layers/html";
import { decodeEntities, scanMarkup } from "../shared/archive/layers/markup";
import { xmlRules } from "../shared/archive/layers/xml";

/** The markup scanner on what publishers do write now and then: numbered character references,
 * CDATA sections, and a less-than sign that opens no tag. */
describe("character references", () => {
  it("are decoded by number, decimal or hexadecimal, and by the names the table holds", () => {
    expect(decodeEntities("5 &#177; 0.2 &#xB5;m, &#X3b1;-helix, caf&eacute; &amp; more")).toBe("5 ± 0.2 µm, α-helix, café & more");
  });

  it("are left as written when they name no character", () => {
    for (const written of ["&#0;", "&#1114112;", "&#xD800;", "&#xDFFF;", "&notanentity;"]) expect(decodeEntities(`a ${written} b`)).toBe(`a ${written} b`);
    expect(decodeEntities("no reference here")).toBe("no reference here");
  });
});

describe("the scan of a document", () => {
  const scan = (...args: Parameters<typeof scanMarkup>) => scanMarkup(...args).trimEnd();

  it("keeps the text of a CDATA section as written, also when it never closes", () => {
    expect(scan("<p>Formula <![CDATA[a < b &amp; c]]> holds</p>", xmlRules)).toBe("Formula a < b &amp; c holds");
    expect(scan("<p>Open <![CDATA[the rest of the file", xmlRules)).toBe("Open the rest of the file");
  });

  it("reads a less-than sign that opens no tag as text", () => {
    expect(scan("<p>all values p < 0.05 in this set", htmlRules)).toBe("all values p < 0.05 in this set");
    expect(scan('<p>before <a title="never closed', htmlRules)).toBe('before <a title="never closed');
  });

  it("does not end a tag at a greater-than sign inside an attribute", () => {
    expect(scan('<p><span title="a > b">shown</span></p>', htmlRules)).toBe("shown");
  });
});
