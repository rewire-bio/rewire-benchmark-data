You are writing an annotation protocol for a gold standard of numeric results printed in scientific papers (tables, supplementary tables, figures with printed values, and result statements in the text). Two independent annotators, from two different model families, will follow your protocol paper by paper. Their outputs will be compared cell by cell, disagreements adjudicated, and the result used to score automated extraction systems for both recall and precision.

You have no other material than what is below. Do not assume any existing conventions; write the rules from first principles so that two careful annotators who read only your protocol will make the same decision on the same cell.

## What each annotator receives

- The paper's files exactly as collected (article as PDF, JATS XML or HTML; supplements as xlsx, xls, csv, tsv, PDF, docx, zip members), with a manifest listing each file's path, sha256 and media type.
- Page images of every PDF page.
- A raw grid produced by a deterministic parser for every machine-readable table (spreadsheet sheets, JATS table-wrap, HTML table, CSV/TSV). Each grid cell already has its locator, stored value, displayed string, row label cells and column header cells as printed. For these tables the annotator adds only the semantic layer and the category. They never retype values.
- An inventory floor from the same parser: every manifest file, every sheet, every JATS table-wrap and supplementary-material entry, every HTML table, and every "Table N" or "Supplementary Table N" caption found in the PDF text layer.
- For tables larger than 2,000 valued cells, a fixed list of sampled cell addresses: the annotator labels the semantic layer only for those cells.
- For PDF tables, figures and in-text statements, the annotator produces the raw grid as well (text-layer string and glyph reading from the page image, recorded separately).

The annotator works inventory first, then every cell.

## The specification to turn into a protocol

<spec>
## What the gold records (convention-neutral)

Do not use the extract-results skill or `convert.py`. They share conventions with arms being judged.

**Annotation protocol.** Written by a fresh session that has no access to the extract-results skill, `convert.py`, the harness or the store, working only from this brief's category list and the value equivalence table. Commit a check showing the protocol shares no rule text or examples with the skill. Freeze it before annotation.

**Per paper: an inventory.** Every table, supplementary table, figure with printed values, and in-text result statement. It must cover the inventory floor. A floor item an annotator does not transcribe is recorded as "not transcribed" with a reason, never left out. For each item record file, locator and size.

**Locators, one per element kind:**
- spreadsheet: file, sheet, A1 address;
- XML or HTML table: file, table id, physical row and cell index after span expansion;
- PDF table: file, page, bounding box in PDF points, text-layer string;
- figure: file, figure id, panel, bounding box on the page image;
- in-text statement: file, text block id, character offsets.

**Per data cell, the raw grid.**
- For spreadsheets, XML and HTML, produced by the deterministic parser, not by annotators. Spreadsheets record the stored value, the number format and the displayed string.
- For PDFs, produced by the annotators. Record the text-layer string and the glyph reading from the page image separately.
- Every cell records: locator; the printed value; the row label cells as printed, outermost first, including any spanning block label; the column header cells as printed, in order; a footnote marker if present (split from the value, so "0.92a" is value "0.92", marker "a").

**Per cell, a semantic layer, kept separate from the raw grid:**
- whether it is a result;
- metric as printed, plus a vocabulary concept if one is clear;
- unit as printed or stated, else "unreported";
- system as printed;
- dataset or split as printed, if any;
- a same-result group id, linking duplicate printed instances of one result across files, tables and text. Proposed by deterministic value-and-label matching, then checked by the annotators.

**Per cell, a category; label everything, exclude nothing:**
- `result`
- `derived-aggregate` (means, averages and totals printed by the authors)
- `rank`
- `change-or-difference`
- `baseline-or-placeholder`
- `empty-or-na`
- `count-or-descriptive`
- `parameter-or-setting`
- `other`

**Value equivalence table** (in the protocol, applied identically to gold and to every arm): unicode minus and hyphen-minus are equal; superscript and "× 10−3" exponents become e-notation; "±" and bracketed intervals split into point value and error; percent signs are kept and compared; thousands separators removed; footnote markers removed. No leading-number matching: "6 × 10−3" never matches "6".
</spec>

## What to write

Write the complete protocol as one Markdown document. It must contain:

1. Purpose and scope, in a few sentences.
2. The inventory step: what counts as an item, how to record each kind, how to handle floor items that are not transcribed (with a fixed list of allowed reasons).
3. Locators, one per element kind, with exact field names and conventions (page numbering, PDF point origin, row and cell indexing after span expansion, character offset rules for text).
4. The raw grid for PDF tables, figures and text: what to record, how to read glyphs, how to split footnote markers, how to record row label cells (outermost first, including spanning block labels) and column header cells.
5. The semantic layer: each field, with a decision rule for each and what to write when the paper does not say.
6. The category for every cell: a precise definition of each of the nine categories, a decision order for cells that could fit more than one, and short worked examples that you invent yourself (do not use real papers).
7. Same-result groups: how a proposed group is checked, accepted or split.
8. The value equivalence table, written as numbered rules with examples, exactly as specified, and nothing looser.
9. Uncertainty: how an annotator marks a cell they cannot read or classify confidently, and what that means downstream.
10. The output format: a JSON Lines schema with one record type for inventory items and one for cells, every field named and typed, with one small example of each. Cells for parser-produced grids reference the parser's locator and carry only the semantic layer and category.
11. A short checklist an annotator runs before submitting.

Rules for the writing: plain, direct English; short sentences; no em dashes or en dashes; no marketing words; no metaphors. Be exhaustive where a rule decides a label, and brief elsewhere. Output only the Markdown document, nothing before or after it.
