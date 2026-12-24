import { describe, expect, it } from "vitest";
import { decodeXml, normaliseLineEndings, readCharacters, scanXml, textWithin } from "../shared/archive/layers/office/xml";

/** The scanner on the XML an Office package may hold that the archived files do not happen to. */
const events = (text: string): string[] => {
  const seen: string[] = [];
  scanXml(text, {
    open: (name, attributes, selfClosing) => seen.push(`open ${name} ${JSON.stringify(attributes)}${selfClosing ? " /" : ""}`),
    close: (name) => seen.push(`close ${name}`),
    text: (value) => seen.push(`text ${JSON.stringify(value)}`),
  });
  return seen;
};

describe("decodeXml", () => {
  it("decodes the five named entities and numeric references", () => {
    expect(decodeXml("plain")).toBe("plain");
    expect(decodeXml("&amp;&lt;&gt;&quot;&apos;")).toBe("&<>\"'");
    expect(decodeXml("&#945;&#x3b2;&#X3B3;")).toBe("αβγ");
  });

  it("leaves a reference it cannot decode as written", () => {
    expect(decodeXml("&nbsp; &toString; &#0; &#x110000; &#xD800; &#99999999999;")).toBe("&nbsp; &toString; &#0; &#x110000; &#xD800; &#99999999999;");
  });

  it("normalises line endings before decoding, so a referenced carriage return stays", () => {
    expect(normaliseLineEndings("a\r\nb\rc\nd")).toBe("a\nb\nc\nd");
    expect(normaliseLineEndings("unchanged")).toBe("unchanged");
    expect(readCharacters("a\r\n&#13;b")).toBe("a\n\rb");
  });
});

describe("scanXml", () => {
  it("reports elements by lower-cased local name, with attributes decoded", () => {
    expect(events(`<x:Row r="1" w:Name='a &amp; b'><c/></x:Row>tail`)).toEqual([
      'open row {"r":"1","name":"a & b"}',
      "open c {} /",
      "close c",
      "close row",
      'text "tail"',
    ]);
  });

  it("does not end a tag at a > inside a quoted attribute", () => {
    expect(events(`<f t="a>b" u='c>d'>x</f>`)).toEqual(['open f {"t":"a>b","u":"c>d"}', 'text "x"', "close f"]);
  });

  it("skips comments, processing instructions and declarations, and passes CDATA through undecoded", () => {
    expect(events(`<?xml version="1.0"?><!DOCTYPE a [<!ENTITY b "c">]><a><!-- no <b> here -->1<![CDATA[<&amp;>\r\n]]>2</a>`)).toEqual([
      "open a {}",
      'text "1"',
      'text "<&amp;>\\n"',
      'text "2"',
      "close a",
    ]);
  });

  it("reads to the end of the text when a comment, CDATA section, instruction or declaration is not closed", () => {
    expect(events("a<!-- open")).toEqual(['text "a"']);
    expect(events("a<![CDATA[rest")).toEqual(['text "a"', 'text "rest"']);
    expect(events("a<?open")).toEqual(['text "a"']);
    expect(events("a<!DOCTYPE b [")).toEqual(['text "a"']);
  });

  it("treats an unterminated < as character data, and skips a tag with no name", () => {
    expect(events("1 &lt; 2 <b")).toEqual(['text "1 < 2 "', 'text "<b"']);
    expect(events("a< >b<1>c")).toEqual(['text "a"', 'text "b"', 'text "c"']);
  });

  it("works with a handler that listens for nothing", () => {
    expect(() => scanXml("<a>text<![CDATA[x]]></a>tail<b", {})).not.toThrow();
    expect(() => scanXml("<a/>tail", {})).not.toThrow();
  });
});

describe("textWithin", () => {
  it("joins the text of the kept elements in order and leaves out the skipped ones", () => {
    const shared = "<si><r><t>Mean </t></r><r><t>AUROC</t></r><rPh><t>phonetic</t></rPh><x/></si>";
    expect(textWithin(shared, new Set(["t"]), new Set(["rph"]))).toBe("Mean AUROC");
    expect(textWithin(shared, new Set(["t"]))).toBe("Mean AUROCphonetic");
    expect(textWithin("<t>one</t> between <t>two</t>", new Set(["t"]))).toBe("onetwo");
  });

  it("closes what an unclosed element left open, and ignores a close with no open", () => {
    expect(textWithin("<si><t>kept<rPh>skipped</si>after<t>again</t></stray>", new Set(["t"]), new Set(["rph"]))).toBe("keptagain");
  });
});
