# kb/pipeline: one paper in, database records out, every stage scored

The pipeline runs a paper from the archive to `needs_review` records in five stages. Each stage has
the same four parts: its input, its output (a pydantic model in `contracts.py`), a version, and an
eval that scores its output for that paper and costs nothing.

| Stage | Wraps | Output | Eval | Owner |
|---|---|---|---|---|
| `archive` | `kb/works/check_bytes.py` | the work manifest and a byte check of each article file | passes when at least one article file is a full text | archival agent thread |
| `structure` | `kb/pipeline/structure` (PDF tables need a reader: `PIPELINE_TABLE_READER` or the workflow input `table_reader`, which defaults to `openai/gpt-5.6-luna` when the run is given money, a model id priced in `kb/pipeline/agent/table_reader.py`, paid inside the run's cap; empty leaves PDFs unread) | the source store: every table as cells and every paragraph as a passage, each with an address into the archived file | every address followed back to the archived bytes; counts of tables, cells, passages, unread files and PDF cells not placed | linking design thread |
| `mentions` | `kb/pipeline/mentions.py`; a span tagger joins with `PIPELINE_TAGGER=gliner:<model id>`, run on this machine with the `gliner` package, which the project does not install | where the paper prints each record name (prose, captions, table labels), the abbreviations it defines, and the typed spans a tagger marks; hints for the stages that name things, and the input of a corpus count | mentions by source, records printed, share of tagged spans in reference lists | entity pass thread |
| `embed` | `kb/pipeline/embeddings.py`; a corpus pass, not in the chain that makes records: run with `pipeline --passes run ... --to embed` and `PIPELINE_EMBEDDER=fastembed:<model id>`, with the `fastembed` package, which the project does not install | one vector for each passage (mean of its pieces, length 1, float16) in `<paper>.passages.npy` beside the envelope, which names the file's hash, model and row ids; private like the text | passages, dimension, pieces past the limit | entity pass thread |
| `extract` (alias `intake`) | `kb/extractor/run.py` | every printed value, with file, table, cell and labels, and its address in the source store (`printed_at`) where the store prints it | shape checks, the share with an address and the rest counted by reason; on dev gold papers recall, precision and F1 with the gold scorer | intake agent thread |
| `read` | `kb/pipeline/agent/blocks.py`, read by `PIPELINE_TABLE_READING=<provider>:<model>` or else by the metric agent; off with `PIPELINE_TABLE_READING=off` or when no agent is chosen | one reading per table that holds an extracted value: whether it reports results, and blocks of cells with their category and where their subject, quantity and conditions are named. `link` and `records` apply it to the values (`kb/pipeline/readings.py`): the subject is the system, the quantity the metric, and values in blocks that are not results are left out | tables read, share of table values a block holds, sessions that said nothing | pipeline thread |
| `cast` | `kb/pipeline/agent/cast.py`, off unless `PIPELINE_CAST=<provider>:<model>` names the agent | the paper's cast: the systems it evaluates, each with its printed spellings, from one session seeded with the table readings' subjects and one that reads the paper; the records stage holds each value against it. With `PIPELINE_CAST_DATA=1` one more session lists the data the results were measured on (benchmarks, datasets, named parts), kept in the output; with `PIPELINE_DATA_RECORDS=1` the records stage links each value's evaluation to the record of the data it names, the store's where the store knows the name and a new dataset, benchmark or part record otherwise (`kb/pipeline/data_records.py`, rules R9 to R11) | members listed, share of values with a label that names one; with the data list, entries listed and share of values a condition or label of which names one |
| `link` | `kb/linking` (`ranked` matcher; the model matcher with `PIPELINE_LINK_MATCHER=model` or the workflow input `link_matcher`, paid inside the run's cap; `PIPELINE_LINK_MATCHER=resolve`, the workflow's default when the run is given money, keeps the ranked links and for the values left unlinked runs the two-step linker of `kb/pipeline/agent/resolve.py`, which names each label's system from what the source store prints around its table and then matches the paper's distinct names to records, paid inside the cap; `PIPELINE_LINK_CONTEXT=store` or the input `link_context` adds the labels and caption the source store prints around each value) | the system, benchmark and dataset record each value belongs to | share linked; on papers in the linking benchmark, found, wrong, duplicate and merged | rebuild thread |
| `records` | `kb/intake/records.py` (PR 688) | the `needs_review` record batch, entity and metric requests | contract, no dangling links, every result has an evaluation, share of values kept | intake agent thread |
| `compare` | `kb/compare/compare.py` | pinned results reproduced, changed, missing; comparison-ready share | the downstream requirements check | rebuild thread |

A stage whose code is not merged yet runs as a stub: the run goes on, the report names it, and the
stages after it are skipped for that paper. A stage that fails or skips a paper stops only the stages that need its output: `extract` needs `structure`, so a paper whose store cannot be built is not extracted; a paper with nothing readable gets an empty store and is still extracted. Today `records` (PR 688) and `compare` (PR 687) are stubs; each becomes real when its PR merges.

## Commands

```sh
uv sync                                                  # Python 3.12, locked dependencies
uv run pipeline stages                                   # each stage, its version, ready or why not
uv run pipeline run --paper doi:10.1126/sciadv.ady9432   # one paper through every stage
uv run pipeline run --gold                               # the dev gold papers
uv run pipeline run --all --limit 25 --cap-usd 5         # papers with a full text, paid calls capped
uv run pipeline run --all --from link                    # start at link, reuse stored archive and extract outputs
uv run pipeline run --paper X --to extract               # stop after extract
uv run pipeline sources --gold                           # source ids whose files a run needs
uv run pipeline schema --out schemas/                    # JSON Schema of every contract
uv run pipeline status                                   # what the latest run has done and is doing now
```

The paper files come from the object cache (`data/archive/cache`), filled from R2 by
`npx tsx scripts/archive/cli.ts pull --from r2`. Model answers come from `kb/experiments/.cache`.
On GitHub both are filled by the `Pipeline run` workflow (`.github/workflows/pipeline.yml`), which is
the runner: start it by hand with the papers, the stages and a cap.

### The names the whole archive prints

`pipeline entities` counts the stored outputs of the `mentions` stage over every paper
(`kb/pipeline/corpus.py`). It reads the newest stored mentions of each work under `--root` and
writes to `--out`:

| File | Rows |
|---|---|
| `records.jsonl` | each record a paper prints, most papers first, with its printed spellings |
| `names.jsonl` | each name the span tagger marked, with the records that hold a spelling of it; `proper` rows with no record are the candidates for new records |
| `doubled.jsonl` | names held by two or more records of one kind |
| `summary.json` | papers, mentions by source, records printed, names with and without a record |
| `curation.jsonl` | with `--top N --curator <provider>:<model>`: an agent's verdict (entity, generic, other) on the N most frequent names with no record, from one printed sentence each |

```sh
PIPELINE_TAGGER=gliner:urchade/gliner_medium-v2.1 uv run pipeline run --all --to mentions
uv run pipeline entities --out entities/ --top 450 --curator subscription:claude-sonnet-5-5
```

On GitHub the `Corpus passes` workflow (`.github/workflows/corpus.yml`) does both for the papers
it is given: it installs the tagger, runs the stages up to `mentions` with no model key and no PDF
table reader, and stores the corpus (each paper's structure output, rules C1 to C6 of the
specification), the mentions, the count (`derived/entities/<run>/`) and the run report in the private
bucket. The archive build starts it for the papers it files; by hand it does the papers with no
stored output, or with `again` every paper at the current version of each stage.

Outputs added to the bucket by anything but a pipeline run (a copy of the outputs another machine
made) come without an index: a copied `_index.jsonl` would replace the bucket's. The `Stage indexes`
workflow (`.github/workflows/reindex.yml`, by hand) then pulls the outputs of the stages it is given,
runs `pipeline reindex` for each and puts back only the index files.

`pipeline serve` answers the same questions one name at a time (`kb/pipeline/corpus_db.py`):
`corpus_names` lists the counted names with or without a record, `corpus_name` gives one name's
spellings, long forms, papers, printed sentences, records and the names and records spelled nearly
the same, `corpus_together` the names printed beside it, and `same_as` the other printed names that
are the same thing, each with what says so.

Without `PIPELINE_TAGGER` the mentions hold record names and abbreviations only, so `names.jsonl`
is empty. The tagger needs `pip install gliner` and takes about 12 seconds a paper on a laptop CPU.
The verdicts are proposals for review. Nothing in this command writes a record.

## Reading what the pipeline stored

Nothing needs to open the files under `derived/`. `pipeline serve` serves every stage's stored
output, and the source store, over the Model Context Protocol (`serve.py`; specification rules P12
and P13):

```sh
uv run pipeline serve --root .pipeline                               # stdio, for an agent on this machine
uv run pipeline serve --root .pipeline --transport streamable-http   # http://127.0.0.1:8765/mcp
claude mcp add rewire-pipeline -- uv run --project <this repository> pipeline serve --root <root>
```

| Tool | Gives |
|---|---|
| `overview` | each stage, what its output holds, how many papers have one, and the folders under the root that are not stage outputs |
| `papers` | the papers with stored outputs, by words of the id or title, and which stages each has |
| `paper` | one paper: its archived files and code links and, per stage, the version, status, eval and the size of each list it holds |
| `output` | the stored output of one stage for one paper; `path` (a JSON Pointer) walks into it, lists are paged, and a part too long to send comes back as its outline |
| `values` | each extracted value with its labels and address, the link decision for it and what the records stage did with it |
| `source_tables`, `source_table`, `source_cells`, `source_cell`, `source_find` | what the paper's files print, from the same store the pipeline's agents read: tables, one table as a grid, cells by text, a cell with its headings, and passages, each with its address into the archived file |
| `search` | a name across every paper: the systems, datasets, benchmarks, metrics and labels in the mentions, extract, cast, link and records outputs, with the papers that print each |

| `archive_overview`, `archive_works`, `archive_work`, `archive_files` | what the archive holds, from the bucket index (`--index <folder>`): works by id, title, kind, year, file role or code links; one work with its files, code links, merged ids and withdrawn files; files by work, role, type or sha256 |

Every tool is an operation of one read API (`api.py`; specification, rule P19), and the same operations
answer over HTTP when the server listens on a port:

```sh
uv run pipeline serve --root .pipeline --index index/ --transport streamable-http
curl 'http://127.0.0.1:8765/api'                                    # the operations and their parameters
curl 'http://127.0.0.1:8765/api/archive_works?query=splicing&code=true'
curl 'http://127.0.0.1:8765/api/values?work_id=doi:10.1126/sciadv.ady9432&text=AUROC'
```

A new operation is one function in `api.operations`: it becomes an MCP tool and an HTTP path with no
other change. `index/` is the bucket's index folder, pulled first (`aws s3 sync s3://$R2_BUCKET/index/ index/`).

The stages come from `stages/__init__.py`, so a new stage is served by `overview`, `paper` and
`output` when it is added; give it an entry in `serve.NAMES` if its output prints names `search`
should find. The server reads the newest output of each stage that ended ok, sees outputs a run
writes while it is up, reads version folders whose files were gzipped to save room, and writes
nothing under the root or anywhere else (its search databases are held in memory). It reads only
the stage folders of the root it is given: run reports, traces and answer keys are not served.

Extracted data may be public. With `--host 0.0.0.0` (or any host other machines can reach) the
server offers `overview`, `papers`, `paper`, `output`, `values` and `search` to anyone and leaves
out the source store, because the text of archived files stays private (specification, rule L3).
The
root is a local folder: on the machine that ran the pipeline it is the run's root, and anywhere else
it is `derived/` pulled from the bucket first (`aws s3 sync s3://$R2_BUCKET/derived/ <root>/derived/`,
as the `Pipeline run` workflow does).

### A small table file per paper, asked across papers

`pipeline tables` writes, beside each stored output, small Parquet files with its rows: one file per
table of `export.TABLES`, named `<paper>.<table>.parquet`, each listed in the version folder's
`_tables.jsonl` with the sha256 of the output it was made from (`tables.py`; specification section
8.1.2). The stored outputs stay the source of truth: a table file is built from the output beside it
and is read only while that output's hash is the one listed. The run then writes the whole-corpus
pass `current` (`derived/corpus/current/`), which names the one output to read for each work and
stage, so a question over papers never reads two versions of one paper, and the pass `tables`
(`derived/corpus/tables/`), one file for each table with every paper's rows, which is what a question
over all papers reads (the papers' own files answer when it is not there or is out of date).

```sh
uv run pipeline tables --root .pipeline            # build what is missing
uv run pipeline tables --root .pipeline --again    # build every table anew
uv run pipeline tables --root .pipeline --check    # make the rows again and compare
```

`pipeline serve` asks DuckDB over those files: `tables_overview` lists the tables with their columns
and counts, `table_rows` pages one table for a paper or a text, and on the machine that holds the
root `query` takes one SELECT over the tables. They hold what the export holds and none of a paper's
text. On GitHub the `Table files` workflow (`.github/workflows/tables.yml`, by hand) builds them from
the bucket's stored outputs, checks them and times questions over them, and with `store` puts them
in the bucket and times the same questions read from there.

### One file to publish

`pipeline export` writes the same extracted data as one SQLite file, for a place that holds no root:
the site's public MCP endpoint reads it as a release asset (`export.py`; specification rule P14).

```sh
uv run pipeline export --root .pipeline --out extracted.sqlite --index index/
```

It has one table per kind of row (`paper`, `output`, `value`, `link`, `fate`, `record`, `mention`,
`reading`, `member`, `data`, `comparison`) and a search table `name`. Each row carries its work id,
stage, stage version and the code head, and `made_by` says for each stage version which commit,
settings (the models used) and contract made it. Only the fields named in `export.TABLES` are written, no
text is longer than 300 characters, and the source store, evals, run reports and traces stay out.
`corpus_name`, `corpus_holds` and `corpus_short` are the names counted over the exported papers, the
same tables `pipeline serve` answers `corpus_names` from; a `mention` row's `key` joins it to them.
With `--index`, only the works the bucket index lists are exported. A paper stored under an id that the
index says was merged into another work is exported under the id that stays (`paper.stored_as` keeps
the stored id); with outputs under both ids, each stage comes from the staying id when it has one. A new stage needs an entry in
`export.ROWS` and `export.TABLES`; a test fails until it has one.

## How a run decides what to do

Outputs are stored at `<root>/derived/<stage folder>/<version>/` (`.pipeline/` locally, the bucket
on GitHub). A version folder holds `_version.json` (the stage, its code files with their sha256,
settings, output contract, git commit; written once), `_index.jsonl` (one line per envelope written,
appended to, never rewritten) and one envelope per paper: the output, its eval, its cost, the
`contract` (12 hex of the sha256 of the output model's JSON Schema) and the `inputs` it was made
from (stage, version and sha256 of each). File names are the work id made safe, plus 8 hex of the
id's sha256 whenever that changed it, so two ids never share a file. For each paper and stage:

- **Current outputs are reused.** A stored output made at the current version and contract from the
  same inputs is not made again. A change to a stage's code gives it a new version; a changed upstream output
  changes the input hash; either way the stage and everything after it runs again. A run started
  from a later stage (`--from link`) does not run the stages before it: it uses their output at the
  current version, or else the newest one of an earlier version.
- **`--from <stage>` starts later.** Earlier stages are not run: their stored outputs at the current
  version are used as they are. An earlier stage with no stored output runs first, so a new paper
  can start from any stage. `--force` reruns from `--from` even when outputs are current.
- **The extract stage adopts the bucket runner's work.** A document stored by `extract-bucket.yml`
  at `derived/extractions/<version>/` is used when its version and source files match the paper.
- **One spend cap per run.** Paid stages spend from `--cap-usd` (default 0, which only replays
  stored answers). A paper whose next call would pass the cap stops there; the other papers
  still run, so stored outputs are scored for free.
- **Every run writes a report** to `derived/runs/<run>.json`: each paper and stage, its status, cost
  and eval, and per stage the eval averaged over papers. `--summary` writes the table as Markdown.
  The exit code is 1 when a stage errors, and with `--strict` also when an eval fails.

## Watching a run

A run says what it is doing while it does it (`events.py`). The log (stderr) gets one line when a
paper starts a stage and one when it ends it, with the status, seconds, cost and reason. A stage
that raises writes its full traceback then, not at the end of the run, and on GitHub also an error
annotation on the run's page. Every `--beat` seconds (default 60) a heartbeat lists each paper in a
stage: how long it has been there, its model calls, open agent sessions, tool calls, spend seen so
far and how long ago its last event was, which is how a hung call shows.

The same events, and the ones too many for the log, go to `derived/runs/<run>.events.jsonl`, one
JSON line each, flushed as written:

| Event | What it records |
|---|---|
| `run_start`, `run_end` | papers, stages, versions, cap, commit; spend at the end |
| `stage_start`, `stage_end` | paper, stage, status, stored or run, seconds, cost, eval, reason |
| `stage_error` | the error and full traceback of a stage that raised |
| `model_call` | model, stored or paid, seconds, tokens, cost, stop reason, or the error |
| `agent_start`, `agent_end` | one agent session: stop reason, turns, tool counts, cost, or the error |
| `agent_tool` | each tool an agent calls, as it calls it |
| `heartbeat`, `paper_end` | progress |

`uv run pipeline status [--root R] [--run ID]` reads the file back: papers done, each paper in a
stage now, failed calls and every stage error with its traceback. It works on a run that is still
going (`tail -f` on the file does too). Events hold names, counts, seconds, tokens and costs, never
a prompt, an answer or what a tool was given or returned. An error is written as it was raised: its
message cut to 500 characters, a stage's traceback whole. A call refused at the spend cap is marked
`refused`, not `error`.

The model session, the agent runner and the PDF table reader are watched from `cli.py`, through the
makers the stages already take from the run's settings, so watching changes no stage's version.

## From a list of papers to a database (`pipeline curate`)

One command takes papers on one topic and a schema file and writes a database:

```sh
uv run pipeline curate --papers kb/pipeline/examples/solar-cells.txt \
    --schema kb/pipeline/schemas/solar-cells.json --out out/solar-cells
```

| You give | What it is |
|---|---|
| `--papers` | a text file with one DOI, PMC id, arXiv id, ACL Anthology id (`2020.emnlp-main.523`, `D18-1523`) or PMLR id (`v119/chen20j`) per line, or the address of its page there (`#` starts a comment) |
| `--schema` | a schema file: the tables you want and, for each field, a type and a description (next section). Leave it out and one is proposed from the tables the papers print, written to `<out>/schema.json` and filled; edit that file and run again to change what is kept |
| `--want` | with no `--schema`: what you want from the papers, in a sentence, for the proposal to follow |
| `--no-supplements` | read the article alone. By default each paper's supplementary files are read too: spreadsheets, delimited and text files, zipped or not, and PDFs, up to 25 MB each. A PDF's tables go through the table reader, like the article's. Some papers print every table in a supplement: one of two measured gave 10 rows from the article alone and 100 with its supplements, the other 80 and 196. A supplement can list everything that was tested, thousands of rows to a table, so a supplementary table that gives more than 200 rows is left out of the database and named in the report (`--supplement-rows N` changes the limit, 0 keeps every row) |
| `--figures` | also read the values each paper's figures print (an inset table, numbers written on bars or beside curves) and fit them to the schema. It needs the article's PDF, takes about 90 seconds a paper on the plan sign-in, and reads every figure, most of which hold nothing the schema asks for. A value from a figure has no cell or sentence to point at: its `origin` is `figure` in the `source` table, the row's `source_table` names the figure, and the report counts such rows so they can be checked by eye |
| `--knowledge <address or root>` | a knowledge base of papers already read, asked through the read API (`kb/pipeline/api.py`) when names are joined: the address of a server that offers it (`pipeline serve`, its `/api`), or a pipeline root on this machine, with `--index` for the bucket index. For each name it gives how many papers print it, how they spell it out and how else they write it, as evidence for the session, and two names it counts under one key are asked about |
| `--out` | a folder; everything is kept there and a second run takes up where the first stopped |

| It writes under `--out` | |
|---|---|
| `<schema name>.sqlite` | a table per table of the schema (each field as printed; a `number` field also as `<field>_number` and, after a plus-minus sign, `<field>_spread`), `entity` and `entity_name` (each distinct name once, with the papers that print it), `source` (the file and place each value was read from) and `paper` |
| `rows/` | the same rows as one JSONL file per paper |
| `graph/` | the run as a knowledge graph, one Parquet file for each table (`kb/pipeline/graph.py`): `work` (a paper), `entity` (a thing the papers name, with an id made from its kind and name), `statement_<table>` for each schema table (a row with a column for each field as printed, `<field>_entity` for a name and `<field>_number` for a number, and an id that stays the same when the paper is read again), `evidence` (each field of a statement with the address in the archived file that prints it) and `mapping` (each name joined to an entity, with the reason). The report says how many addresses print in the archived file what the evidence holds, and lists any id that points at no row |
| `same-names.json` | the names said to denote one thing (a formula and its abbreviation, a long form and its short form), each group with the reason. Code lists the pairs worth asking about (names that share words or a beginning, a short form and what it could shorten, a pair a paper defines), each name is put to a session beside its candidates in a fixed order, with where each is printed (the paper, what its table holds, the names in its rows and beside it), and each answer is stored, so a run on the same names asks nothing again and a paper added later asks only about the names whose candidates it changes; a variant of a thing and a named part of it (one portion of a dataset beside the whole) are left apart, since a wrong join puts two things under one name and a missed one only lists a thing twice; the database holds a group as one entity under its first name. Edit the file and run again to change it, and delete it after adding papers so the names are looked at again; `pipeline database --same <file>` takes it too. Each run also writes the groups to `root/derived/same-names/<schema name>.json`, which `pipeline export` reads into its `same_name` table |
| `report.md` | per paper: collected or why not, tables found, tables that held records, rows, rows lacking a required field; then each failure with its reason |
| `collect/`, `objects/`, `works.jsonl`, `root/` | the files fetched and the stored stage outputs, which `pipeline serve --root <out>/root` serves |

It joins three steps that exist on their own: the archive agent's open sources fetch each paper's files
(`kb/archive_agent`, no model, no upload; open-access papers only), the stages `archive`, `structure` and
`rows` run over them, and `pipeline database` writes the file. The reader of tables is
`--model <provider>:<model>` (default `subscription:claude-sonnet-5-5`, which runs on the Claude
sign-in of the machine and spends nothing), or `PIPELINE_ROWS` when set.

Two worked examples, with their results and what was checked by hand, are in
[`examples/README.md`](examples/README.md). The example is ten open-access papers on perovskite solar cells that print device tables, chosen for
that, and one that prints none. Run with the example schema it wrote 93 device rows: 90 from the tables
of the ten, with efficiency, voltage, current density and fill factor as printed, and 3 read from the
text of the eleventh. The absorber material, which the schema requires, was found in the text for six
papers; the 37 rows of the other four lack it, and the report counts them. Counts move by a few rows
between runs. Run with no schema, the ten wrote 104 rows under a schema the reader proposed (one table
of device performance with twelve fields).

In the example, two papers write one absorber as `CH3NH3PbI3` and as `MAPI`: they are joined into one
entity, and two absorbers whose compositions differ slightly are left apart.

A paper whose tables give no row is read for the records its running text states (`--text` on
`pipeline run`, always on here; `kb/pipeline/agent/prose.py`). Such a record is taken only when every
number of it is printed in the passage it names. Eight open-access papers on the same topic that print
no table gave no rows without it and 36 with it.

What it does not do yet: read the text of a paper whose tables already gave rows, read a value only
drawn in a figure, or fetch a paper that is not open access.

## Rows of a schema file (`--schema`)

The stages above write the benchmark-result records of this repository. `--schema <file>` adds one more
stage, `rows`, that writes what a paper's tables print as rows of the tables a schema file declares
(`kb/pipeline/schema.py`; two examples in `kb/pipeline/schemas/`). The schema is the only thing that
names a field of science: each table of it is a kind of record, each field has a type (`number`, `name`,
`text`, `category`) and a description the reader decides by.

```sh
PIPELINE_ROWS=subscription:claude-sonnet-5-5 uv run pipeline run --all --schema my.json --from rows --cap-usd 5
uv run pipeline database --schema my.json --out papers.sqlite --rows rows/
```

`rows` needs only `structure`. One agent session per stored table (`kb/pipeline/agent/fit.py`, prompt
`fit.md`) says whether the table holds records of the schema and, for each region that does, whether one
record is a cell, a row or a column and where each field is printed: in the cell, in a column of the
record's row, in a row of its column, or as a text the paper prints (a text the store prints nowhere is
refused). The stage then copies the cells, so every field read from the grid carries the `Address` of its
cell. Started with `--from rows`, a run holds only `archive`, `structure` and `rows`. The stage is not in the
default list, and the schema file's hash is part of its version.

`--figures` also fits what the extraction read where the store holds no cells: a table printed as an
image, a figure, a PDF table with no cell addresses. Those values are laid out as a grid by their labels
(`kb/pipeline/readings.py`) and fitted the same way. `rows` then reads `extract` as well, and a paper with
no stored extraction is fitted from its stored tables alone. A value read this way has no cell: it names
its `origin` and the extraction `records` it came from, carries their address when they have one, and never
shares a row with an addressed cell (rule P11). A rebuilt grid whose values a stored table already prints
is left out.

`pipeline database` writes the stored rows of every paper to one SQLite file: a table per schema table, an
`entity` table with one line per distinct name of each `name` field (names equal without case, spaces and
punctuation are one entity), and a `source` table with the address of every cell. It is a view that can be
written again at any time. `--rows` also writes one JSONL file of rows per paper, the form the outside
benchmark sets are scored in.

`pipeline serve` reads the stored rows of every schema too: its `rows` tool lists each schema's tables and
returns a table's rows across papers, and `pipeline export` writes them to the `row` table. A paper filled
against several schemas has its newest rows of each in both.

## Adding or changing a stage

A stage is a subclass of `Stage` (`stage.py`) in `stages/`, listed in `stages/__init__.py`. It
declares `name`, `folder`, `output` (its contract) and `needs` (the stages it reads), and implements
`code_files` (what its version hashes), `run` and `evaluate`. `run` raises `Skip` when a paper has
nothing for it and `Stop` at the spend cap. Wrapped code that predates packaging is loaded through
`legacy.py`, the one place that touches `sys.path`.

Checks (`.github/workflows/pipeline-ci.yml`): `uv lock --check`, `ruff check`, `ruff format --check`,
and `pytest --cov` with branch coverage held at 90% or more.

## What it replaced

The older rules pipeline was removed on 23 December 2026, once this pipeline ran the gold papers
end to end with every stage real: ingest, paper_pipeline, promote, ground and verify under `kb/`,
its benchmark (`kb/benchmark/`, of which `common.py` and `papers.jsonl` remain because `kb/gold`,
`kb/works` and `kb/experiments` read them), and the checks that guarded only its records.

The entity intake agent in `scripts/agents/` stays until this pipeline creates entity records
itself: the `records` stage writes its entity requests for that agent.

## Model steps as agents (trial)

`kb/pipeline/agent/` runs a model step as an agent in the Claude Agent SDK, beside the fixed-prompt
step it may replace, and scores both on the same questions. The agent gets in-process tools (the SDK's
own file, shell and web tools are off) and answers only through a `submit` tool, so any model that
calls tools can run it: Claude through the Anthropic API, or DeepSeek and others through OpenRouter's
Anthropic-format endpoint. The first task is the metric step (`kb/linking/link_metric.py`), with tools
to search the paper's full text for how it defines a short form.

    uv run python -m kb.pipeline.agent.cli metric --set gold --provider openrouter \
        --model deepseek/deepseek-v4-pro --cap-usd 1 --objects <downloaded article files>

With `--toolset paper` the agent can also read the paper beyond a text search (`agent/paper.py`):
`list_figures_tables` (every caption with its PDF page), `read_section` (a section by its heading) and
`ask_image`, which sends one PDF page as an image to a multimodal model through OpenRouter
(`--vision-model`, default `google/gemini-3.8-flash`; `--vision-cap-usd` is its own spend cap, 0 means
no image model). `--images` adds `view_page`, which shows the page to the agent model itself; use it
only with an agent model that reads images. Image answers are cached like the agent's
(`llm/vision-<key>.json`), and what they cost is counted in the agent run's cost.

`--toolset workspace` is the redesign (review: https://claude.ai/artifact/KmAPefmk7mBqqT4bauWs28).
Each paper gets a workspace (`agent/workspace.py`): sections, captions, tables as grids with their
footnotes, PDF pages, its CSV, TSV and Excel files, and the text and table files of every GitHub
repository it links, each under a locator such as `table:Table 2` or `code:owner/repo/eval.py`. The
agent's tools (`agent/tools.py`) are `contents`, `find` (BM25), `open`, `rows`, `find_concepts`,
`look` (image model) and `record`. `record` keeps an answer only when its quote is printed at its
locator and the run opened that locator, so an answer can always be checked. Labels are asked one
table caption at a time. `--transcripts` writes every tool call and its output per paper.

`--provider local --model <name>` runs the agent on a model served on the same machine through the
Anthropic Messages API (Ollama or llama.cpp at `http://localhost:11434`, or `LOCAL_MODEL_URL`), at
no cost and with no cap.

The `Agent eval` workflow (`.github/workflows/agent-eval.yml`) downloads the article files and runs
it (inputs `toolset` and `vision`, for example `google/gemini-3.8-flash@0.5`). Scores go to
`kb/pipeline/agent/ledger.jsonl`.
