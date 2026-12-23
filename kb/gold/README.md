# Extraction gold standard

**Status: provisional.** The gold is marked provisional until it passes the owner spot-check
(30 cells, at most 1 error and none among adjudicated cells).

The curated store is recall-only, mostly made by Claude agents and labelled in its own conventions,
so it cannot score precision and it favours Opus. This directory builds an exhaustive,
convention-neutral gold for a fixed set of open-licence papers, and a scorer that measures recall
and precision against it. The method choice made with it holds for open-licence layouts only.

| File | What it is |
|---|---|
| `protocol/PROTOCOL.md` | The annotation protocol, version 1.2. Written by a session with no tools and no access to the extraction skill, converter, harness or store; its prompts, responses and hashes are in `protocol/authoring/`. |
| `protocol/overlap_check.py` | Shows the protocol shares no rule text with the skill, converter, prompts or harness instructions at `harness-freeze-20261207`. Result in `protocol/overlap-report.json`. |
| `equivalence.py` | Protocol section 8, the value equivalence table, applied identically to gold and arms. |
| `grid.py` | Deterministic pre-pass: inventory floor, raw grid of every machine-readable table, sizes and sampled addresses. |
| `SCORER.md`, `score.py` | Scorer specification (version 2) and implementation. |
| `calibrate.py`, `scorer-threshold.json` | The label threshold, set on a synthetic set only. |
| `requirements.txt` | Pinned dependencies; pre-pass output hashes depend on them. |

Tags: `gold-protocol-v1` fixes the protocol, equivalence table, pre-pass and scorer specification
before any annotation. `gold-scorer-v1` fixes the scorer after its synthetic tests pass, before it
scores any real arm output. `gold-scorer-v2` adds the stored-float rule (SCORER.md section 12);
v1 was never used to score an arm. `gold-protocol-v1.2` removes the option to skip all-text tables and adds
the `qualitative-result` category; `gold-scorer-v3` applies its rule for non-numeric values; `gold-scorer-v4` puts
`qualitative-result` in the primary set. Tags never move; a
change is a new version.

These tags and `harness-freeze-20261207` were removed from GitHub with the history cut of 23 December 2026
(`maintenance/history-2026-12-23/`). They name commits of the old history, which is kept in the backup that
record names. The six files `protocol/overlap_check.py` compares against are kept as they were at the freeze
tag in `protocol/frozen/harness-freeze-20261207/`.

## Pre-pass rules

**Formats.** xlsx (openpyxl), xls (xlrd with formatting), csv and tsv, JATS XML and HTML (lxml).
PDFs contribute caption lines only: every text-layer line starting "Table N", "Supplementary Table N"
or "Extended Data Table N". docx files are listed as files; annotators produce their grids.

**Spreadsheet values.** Each cell records the stored value, the number format and the displayed
string. The displayed string is computed from the format for General, text, fixed decimals,
thousands separators, percent, scientific and dates; any other format falls back to General.
Symbol footnote markers (`* † ‡ § ¶ #`) at either end of a text cell are split off; letters never are.

**Markup values.** Superscripts become `^{...}` and subscripts `_{...}`. A trailing `<xref>`, a
trailing `<sup>` not directly after "10", or trailing marker symbols are split into the marker.

**Spans.** Rows are counted over thead, tbody and tfoot in that order. rowspan and colspan expand;
a spanning cell's record sits at its top-left position, and its text applies to every position it
covers when labels are built. Merged spreadsheet ranges are treated the same way.

**Parser roles.** For each table:
- Header rows: rows inside `<thead>`. Without markup, the leading rows before the first row whose
  valued cells are at least half numeric (if no row is, the first row only).
- Stub columns: leading columns left of the first column whose valued body cells are at least half
  numeric (if none is, the first column only).
- Block label rows: body rows with exactly one valued cell, in the first stub column or spanning the
  full width. Their text is the outermost row label of the rows below, until the next block label.
- Data: every other valued cell. Annotators label data cells only.

Row labels for a data cell: the current block label, then the stub cells of its row, left to right.
Column headers: the header-row cells above it, top to bottom. Blank positions are `""`.

**Large tables.** A table with more than 2,000 valued data cells keeps its full raw grid; only 200
data cells get the semantic layer, chosen as the lowest sha256 of
`<lowercase DOI>|<file>|<table locator>|<native address>`. If a paper would still label more than
3,000 parser cells, every table is lowered to the largest common cap that fits, with the same hash
order. Each table records its sampling fraction.

## Public-repo rules

- Dev gold for open-licence papers is committed under `dev/`, with source_id, DOI, licence URL and
  attribution per paper.
- Held-back gold is never committed. Only its sha256, the selection list and aggregate counts are.
  The gold itself is age-encrypted in the private archive tier.
- No per-paper held-back figure is committed or derivable. `score.py --heldback` refuses any
  aggregate over fewer than 5 papers or within 5 papers of another.
- No source bytes of papers without an open licence.
