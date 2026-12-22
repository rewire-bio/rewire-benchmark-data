# kb/pipeline/structure: the normalised store

Every archived source is read once into one format: its tables as cells, its prose as passages, and
an address on each that leads back to the original bytes. Later steps find and cite content through
this store and never parse a source file themselves.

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
| 1 | Every table, cell and passage has an address into an archived original, with the text printed there. A store with one address that does not lead back to the same text is not written. | `store.save` raises `Unfaithful`; `test_save_refuses_an_unfaithful_document...` |
| 2 | The store interprets nothing. It has no field for a system, metric or judgement, calls no model and imports no later stage. | `model.Closed` forbids unknown fields; `test_the_contract_has_no_room_for_judgements`; `test_rule_the_store_depends_on_no_later_stage_and_calls_no_model` |
| 3 | An address is the file's sha256, the member inside an archive, and a selector in a published form (below). A kind of address exists only when `read.resolve` can follow it. | the `Kind` literal; `test_rule_every_kind_of_address_has_a_resolver_and_a_standard`; `test_resolve_refuses` |
| 4 | A file or member that is not read is listed in `unread` with the reason. Nothing is dropped silently. | `read.read_file`; `test_archive_members_are_read...`; `test_unreadable_file_is_reported_not_raised` |
| 5 | The contract changes on purpose. Change `model.py`, raise `SCHEMA_VERSION` when a stored document would no longer load, and regenerate `document.schema.json`. | `test_rule_the_contract_changes_only_with_its_schema_and_version` |
| 6 | The store is derived. It can be deleted and rebuilt from the archive, and records cite addresses, never rows of `index.sqlite`. | `Index` opens the database read-only; `python -m kb.pipeline.structure check` re-follows every address |
| 7 | The type of a file comes from its bytes, then its name, never from the media type it was archived under. | `read.kind_of`; the archive test (a zip and a workbook both start `PK`) |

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

## Not built yet

- **PDF.** A PDF is listed as `unread`. Tables will be cropped as images, transcribed by an image
  model into the same `Table`, kept only where each value is in the page's text layer, and addressed
  by page and box (RFC 8118). It lands with a score against the gold PDF tables.
- **Old spreadsheets (.xls), Word files, JSON.** Listed as `unread`.
- **Bucket wiring.** `build` takes bytes; a pipeline stage that reads the archive and writes
  `derived/structure/` comes with the extract change.
