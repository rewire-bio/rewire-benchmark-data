# kb/pipeline/structure: the normalised store

Every archived source is read once into one format: its tables as cells, its prose as passages, and
an address on each that leads back to the original bytes. Later steps find and cite content through
this store and never parse a source file themselves.

The rules for every layer and stage are in the
[archive and data specification](../../../docs/spec/archive-and-data.md); section 6 and 7 cover this package.

## Three layers

| Layer | Holds | Decides | Lives at |
|---|---|---|---|
| 1. Archive | the original files, by sha256 | nothing | the OCFL objects in the bucket |
| 2. Normalised store (this package) | what each file prints: tables, cells, passages | nothing | `derived/structure/<parser version>/<work>/` |
| 3. Knowledge graph | systems, benchmarks, metrics, results | what the printed content means | the record store |

Layer 2 states what is printed. Which system a row is, or which metric a column is, is a layer 3
decision that cites layer 2 addresses as its evidence.

## The rules

Each rule names what enforces it. A rule with no enforcement is a wish; do not add one.

| # | Rule | Enforced by |
|---|---|---|
| 1 | Every table, cell and passage has an address into an archived original, with the text printed there. A cell's or passage's address must lead back to the same text, and a table's address must name a region of its file (its content is checked cell by cell). A store with one address that fails is not written. | `store.save` raises `Unfaithful`; `test_save_refuses_an_unfaithful_document...` |
| 2 | The store interprets nothing. It has no field for a system, metric or judgement and imports no later stage or model client. A PDF's table reader is handed in as a function and is named on the table (`read_by`); it proposes only the grid, and every stored character and place comes from the PDF's text layer (`pdf.read_pdf`). | `model.Closed` forbids unknown fields; `test_the_contract_has_no_room_for_judgements`; `test_rule_the_store_depends_on_no_later_stage_and_calls_no_model` |
| 3 | An address is the file's sha256, the member inside an archive, and a selector in a published form (below). A kind of address exists only when `read.resolve` can follow it. | the `Kind` literal; `test_rule_every_kind_of_address_has_a_resolver_and_a_standard`; `test_resolve_refuses` |
| 4 | A file or member that is not read is listed in `unread` with the reason. Nothing is dropped silently. | `read.read_file`; `test_archive_members_are_read...`; `test_unreadable_file_is_reported_not_raised` |
| 5 | The contract changes on purpose. Change `model.py`, raise `SCHEMA_VERSION` when a stored document would no longer load, and regenerate `document.schema.json`. | `test_rule_the_contract_changes_only_with_its_schema_and_version` |
| 6 | The store is derived. It can be deleted and rebuilt from the archive, and records cite addresses, never rows of `index.sqlite`. | `Index` opens the database read-only; `python -m kb.pipeline.structure check` re-follows every address |
| 7 | The type of a file comes from its bytes, then its name, never from the media type it was archived under. | `read.kind_of`; the archive test (a zip and a workbook both start `PK`) |
| 8 | The parser version is 12 hex of the sha256 of this package's code and the PDF table reader's name, so two readers or two versions of the code never share a folder. | `store.version`; `test_check_follows_table_addresses_and_the_version_names_the_reader` |
| 9 | The pipeline writes the store for every paper, in the `structure` stage straight after `archive`, and checks every address again in that stage's eval. A paper whose only full text is a PDF fails the eval until a table reader is set. | `kb/pipeline/stages/structure.py`; `test_stage_order_and_aliases`; `test_a_pdf_only_paper_needs_a_reader` |
| 10 | The extract stage puts the store's address on each value (`printed_at`) and counts every value without one by reason. An address is given only where the store prints the value. | `kb/pipeline/stages/extract.py`; `test_extract_addresses_each_value_and_counts_the_rest_by_reason`; `test_a_place_that_prints_something_else_is_refused` |
| 11 | A table is stored up to 20,000 cells, in whole rows; the rows after that are listed in `unread`. A sheet of per-item rows can hold a million cells, and every later stage reads the store whole. | `read.capped`; `test_a_table_of_per_item_rows_is_cut_and_the_cut_is_reported` |

These tests run in `pipeline-ci.yml` on every pull request, inside the 90% coverage gate.

Two rules are written down but cannot be enforced until the stages move onto the store. They are
the next two pull requests, and each must arrive with its check:

- Extract reads tables from the store, and every `ExtractedValue` carries the `Address` of its cell.
- Link and the metric step read context through `Index` (`find`, `tables`, `cells`, `context`) and
  open no source file. The check is an import test like rule 2's, on those stages.

## The address

| `kind` | `value` | Standard | Used for |
|---|---|---|---|
| `csv-cell` | `cell=<row>,<column>`, from 1, header row counted | RFC 7111 | CSV and TSV |
| `sheet-cell` | `'<sheet>'!<A1 cell>` | spreadsheet A1 notation (ECMA-376) | xlsx |
| `xpath` | the element's path | W3C Web Annotation XPathSelector | JATS XML, HTML |
| `text-line` | `line=<from>,<to>`, positions between lines from 0 | RFC 5147 | Markdown and text files |
| `pdf-rect` | `page=<n>&viewrect=<left>,<top>,<width>,<height>`, points from the top left | RFC 8118 | PDF |

`Address.annotation()` gives the W3C Web Annotation form: the selector above, refined by a
TextQuoteSelector holding the printed text. `exact` is whitespace-collapsed text; a number is kept
as the file prints it.

## Use

```python
from kb.pipeline.structure import store

doc = store.build(work_id, [(sha256, role, name, data), ...])   # read every file once
store.save(doc, folder, read)                                    # refuses an unfaithful document
index = store.Index(folder / "index.sqlite")
index.find("hereafter referred to as")     # passages, each with its address
index.tables("precision")                  # tables by label, caption or footnote
index.cells("t3", "0.91")                  # where a value is printed
index.context("t3", 4, 2)                  # caption, headings above, row labels, address
```

`document.json` is the contract (`model.Document`); `index.sqlite` holds the same content for search.

## The tools agents use

`kb/pipeline/agent/store_tools.py` gives every agent step the same seven tools over `Index`:
`tables`, `table`, `where`, `cell`, `find`, `view` (the picture of a PDF table or cell) and `cite`.
An agent names content by a short reference: `t3` is a table, `t3!r4c2` the cell at row 4 and
column 2, `p12` a passage. `Index.address(ref)` turns a reference into the standard address, and
`cite` accepts a reference only when the quote given is printed there. A step keeps the address,
so its evidence can be followed back to the archived bytes without the store.

## From a value to its address

A step that already read a value from a file (the extractor) does not invent an address. It says
where it read the value and `locate.Locator` finds the store's address, or refuses with the reason:

```python
from kb.pipeline.structure.locate import Locator

found, why = Locator(doc).cell(sha256, "0.91", sheet="Table S2", at="C7")        # a sheet or CSV cell
found, why = Locator(doc).cell(sha256, "0.91", at="r3c2")                         # a markup cell, counted from 0
found, why = Locator(doc).cell(sha256, "0.91", labels=["GLM", "AUROC"])           # no place: by text, labels break ties
found, why = Locator(doc).sentence(sha256, "88%", "Precision reached 88% on ...")  # prose
```

At a named place the cell must print the value: the same text, the value inside it, or the same number
with more digits. With no place the text must be equal and printed once, or the labels must choose
one cell. Measured on the gold cells of seven dev papers held as public files (22 December): 9,407
of 9,413 table and sheet cells found at their place, and the other six are sheet cells whose printed
value the gold rounds differently (0.625 shown as 0.63, gold 0.62). By text and labels alone, 8,723
of 9,413. A sheet number is stored as the sheet prints it (`read.shown`: a fixed number of decimals,
thousands, per cent), which is what a reader of the sheet copies.

## PDF prose, captions and footnotes

A PDF's running text is read for free: `pdf.read_prose` cuts each page's lines at column gutters, joins
the pieces into paragraphs, and keeps a paragraph as a passage only when its rectangle holds exactly
its words. The rest is counted in `unread`. In markup, the paragraphs of a table's caption and
footnotes and of a figure's caption are passages too, under the table's or figure's label.

## PDF tables

A PDF prints a table as loose words. `pdf.read_pdf` asks a reader for the grid of each table on a
page, then finds every proposed cell among the page's own words. The stored text is the words' text,
the address is their rectangle, and a cell that cannot be placed is left out and counted in `unread`.
A reader can therefore lose a cell but cannot invent or alter one.

Readers are scored on the gold PDF cells by `kb/pipeline/agent/table_reader.py` (`found`: same text at
the same place; `labelled`: the cell's `Index.context` holds the gold's row and column labels). Scores
go in `kb/pipeline/agent/ledger-tables.jsonl`; a reader becomes the default only on a logged score.

## Not built yet

- **Scanned PDFs and figures.** A PDF with no text layer gives no cells or passages, because nothing
  could be checked. Values read from a figure have no address.
- **Old spreadsheets (.xls), Word files, JSON.** Listed as `unread`.
