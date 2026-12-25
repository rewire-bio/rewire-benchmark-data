"""What passes between stages, as pydantic models.

Every stage writes one envelope per paper. The envelope is the same for every stage; its payload is
the stage's own output model. A payload is validated when it is written and again when a later stage
reads it, so a stage that changes its output shape fails at once, in the stage that changed.

Models that wrap a document another thread owns (the extraction, the store records) name the fields
the pipeline relies on and allow the rest, so those threads can add fields without a change here.
`python -m kb.pipeline schema` writes the JSON Schema of every model.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from kb.pipeline.structure.model import Address, Document

SHA256 = r"^[0-9a-f]{64}$"


class Open(BaseModel):
    """A model that keeps fields it does not name."""

    model_config = ConfigDict(extra="allow")


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------------------------------------- archive


class WorkFile(Open):
    sha256: str = Field(pattern=SHA256)
    role: str
    media_type: str
    bytes: int | None = None
    source_ids: list[str] = []


class Work(Open):
    """One work manifest from kb/works/build.py: a paper and its stored files."""

    work_id: str
    kind: str
    title: str = ""
    files: list[WorkFile]
    # Links to the work's code, never the code: {"url", "relation": "own" or "mentioned"} (spec, work metadata)
    code_repositories: list[dict[str, Any]] = []


class FileCheck(Closed):
    sha256: str = Field(pattern=SHA256)
    role: str
    verdict: str  # ok, thin, not-a-pdf, unreadable, not-available
    words: int = 0


class Archived(Closed):
    """Stage archive: the paper's manifest and a byte check of each article file."""

    work: Work
    checks: list[FileCheck]


# ----------------------------------------------------------------------------------------- structure


class Structured(Closed):
    """Stage structure: the paper's normalised store, and what proposed its PDF tables."""

    document: Document
    table_reader: str = ""  # "" (PDFs not read), "ruling-lines", or a model id
    cost_usd: float = 0.0


# ------------------------------------------------------------------------------------------ mentions

MentionKind = Literal["", "system", "dataset", "benchmark", "metric", "task"]


class Mention(Closed):
    """One place a name is printed (kb/pipeline/mentions.py)."""

    by: Literal["record", "tagger", "abbreviation"]
    place: str  # the source store's id of the passage or table
    row: int = 0  # the cell, when the text is a table label; 0 for a passage or a caption
    col: int = 0
    role: Literal["body", "caption", "label", "references"]
    start: int | None = None  # the character span in that text; None for an abbreviation
    end: int | None = None
    text: str  # the name as printed; an abbreviation's short form
    kind: MentionKind = ""  # system covers model, method, tool and pipeline
    records: list[str] = []  # by record: the records that hold this name
    long: str = ""  # by abbreviation: the long form the paper gives
    score: float | None = None  # by tagger


class Mentions(Closed):
    """Stage mentions: the names a paper prints and where, as hints for the stages that name things."""

    work_id: str
    tagger: str = ""  # "<library>:<model>", or "" when only record names and abbreviations were sought
    names: str = ""  # 12 hex of the record names the paper was searched for
    untagged: int = 0  # pieces of prose past the limit the tagger is given (mentions.TAG_PIECES)
    mentions: list[Mention] = []


class Beside(Closed):
    """A file beside an envelope, `<derived file name>.<name>.<format>`, that the payload names (rule P15)."""

    name: str
    format: Literal["npy", "parquet", "sqlite"]
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int
    # For vectors: what made them, their shape, and what each row is.
    model: str = ""
    revision: str = ""
    dimension: int = 0
    number: str = ""
    rows: list[str] = []  # passage or table ids of the document named in the envelope's inputs, in row order


class Embedded(Closed):
    """Stage embed: one vector for each passage of a paper, in a file beside the envelope."""

    work_id: str
    files: list[Beside] = []
    left_out: int = 0  # pieces of prose past the limit per paper (mentions.TAG_PIECES)
    _held: dict[str, bytes] = PrivateAttr(default_factory=dict)

    def keep(self, name: str, data: bytes) -> None:
        self._held[name] = data

    def beside(self) -> dict[str, bytes]:
        """The bytes of the files a run made, for the store to write; empty on an output read back."""
        return {f"{f.name}.{f.format}": self._held[f.name] for f in self.files if f.name in self._held}


# ------------------------------------------------------------------------------------------- extract


class ExtractedValue(Open):
    """One printed value. Text results also carry system, metric, dataset and unit as printed."""

    pred_id: str
    kind: str
    value: str
    file: str | None = None
    table_ref: str | None = None
    address: str | None = None  # the extractor's own cell name (C7, r3c2); not an address
    printed_at: Address | None = None  # where the archived file prints the value (stage extract)
    labels: list[str] = []
    system: str | None = None
    metric: str | None = None
    dataset: str | None = None
    unit: str | None = None


class Extraction(Open):
    """Stage extract: kb/extractor/run.py's document for one paper."""

    work_id: str
    extractor_version: str
    models: list[str] = []
    sources: list[str] = []
    cost_usd: float = 0.0
    model_calls: dict[str, int] = {}
    not_addressed: dict[str, int] = {}  # values with no `printed_at`, counted by reason
    records: list[ExtractedValue]


# ---------------------------------------------------------------------------------------------- read

# what kind of number a block of cells holds; result, aggregate and difference are written as results
Category = Literal["result", "aggregate", "difference", "rank", "statistic", "descriptive", "setting", "other"]


class Block(Closed):
    """A rectangle of a table's data cells that share one reading. Rows and columns are counted
    from 0 in the stored grid, both ends included. A reference says where a cell's subject, quantity
    or condition is named: {"from": "row", "columns": [1]} (those label columns, in the cell's own
    row), {"from": "column", "row": 0} (that header row, in the cell's own column) or
    {"text": "..."} (one name for the whole block, as the paper prints it)."""

    first_row: int
    last_row: int
    first_col: int
    last_col: int
    category: Category
    subject: dict[str, Any] | None = None  # the thing whose value this is: a method, model, tool, group
    quantity: dict[str, Any] | None = None  # what was measured
    concepts: dict[str, str | None] = {}  # printed quantity name to vocabulary concept, None for none
    conditions: list[dict[str, Any]] = []  # dataset, task, split or setting
    evidence: str = ""
    note: str = ""


class TableReading(Closed):
    table: str  # the stored table's id
    reports_results: bool | None = None  # None: the session did not say
    what: str = ""
    blocks: list[Block] = []
    stop: str = ""  # how the session ended


class Reading(Closed):
    """Stage read: each table of the paper read once, as a whole (kb/pipeline/agent/blocks.py)."""

    work_id: str
    reader: str = ""  # "<provider>:<model>", or "" when the stage is off and no table was read
    tables: list[TableReading] = []
    cost_usd: float = 0.0


# ---------------------------------------------------------------------------------------------- cast


class Member(Closed):
    """One system whose measured results the paper reports."""

    name: str  # the name the paper uses most
    printed: list[str] = []  # its other spellings in table labels and figure legends
    own: bool = False  # introduced by this paper; False for prior work it is compared with
    what: str = ""
    citation: str = ""
    variant_of: str = ""  # the member this one is a variant, ablation or re-implementation of
    evidence: str = ""


class DataSource(Closed):
    """One benchmark, dataset or named part of one that the paper reports results on."""

    name: str  # the name the paper uses most
    printed: list[str] = []  # its other spellings in captions, table labels and figure legends
    kind: str = "dataset"  # benchmark, dataset or part
    part_of: str = ""  # for a part, the entry it belongs to
    split: bool = (
        False  # a part that divides its whole for fitting and testing (a fold, a test set), not a subset by content
    )
    version: str = ""  # the version or release the paper prints for it, empty when it prints none
    own: bool = False  # made or assembled by this paper
    what: str = ""
    citation: str = ""
    evidence: str = ""


class Cast(Closed):
    """Stage cast: the systems a paper evaluates, listed once for the paper (kb/pipeline/agent/cast.py)."""

    work_id: str
    caster: str = ""  # "<provider>:<model>", or "" when the stage is off and no list was made
    members: list[Member] = []
    not_systems: dict[str, str] = {}  # labels a session took off the readings' subjects, and why
    data: list[DataSource] = []  # the data the results were measured on, when asked for (PIPELINE_CAST_DATA)
    stops: list[str] = []  # why a session ended early, when one did
    cost_usd: float = 0.0


# ---------------------------------------------------------------------------------------------- link

Slot = Literal["system", "benchmark", "dataset"]


class LinkDecision(Closed):
    """The store record each slot of one extracted value links to; None means a new entity."""

    pred_id: str
    labels: list[str]
    system: str | None = None
    benchmark: str | None = None
    dataset: str | None = None
    # what the paper calls the system, where the linker read it and no record matched: a new entity's name
    named: str | None = None
    quote: str | None = None  # the paper's words the linker gave for that name
    why: str | None = None  # which rule or answer decided the system, for a person reading a run


class Links(Closed):
    """Stage link: one decision per extracted value."""

    work_id: str
    paper: str  # the store's paper id, whose own records the matcher may not see
    matcher: str
    context: str = "extractor"  # or "store": labels and captions added from the source store
    values_with_store_labels: int = 0
    decisions: list[LinkDecision]


# ------------------------------------------------------------------------------------------- records


class StoreLink(Open):
    relation: str
    target_id: str


class StoreRecord(Open):
    """A record under docs/record-contract.md. The pipeline writes only needs_review records."""

    id: str
    kind: str
    name: str
    status: str
    source_ids: list[str] = []
    links: list[StoreLink] = []
    attributes: dict[str, Any] = {}


class RecordBatch(Closed):
    """Stage records: the needs_review batch for one paper, and what it could not place."""

    work_id: str
    records: list[StoreRecord]
    entity_requests: list[dict[str, Any]] = []
    metric_requests: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    # one row per extracted value: written (as which result, the metric and system label and which
    # rule gave each) or dropped, and why
    fates: list[dict[str, Any]] = []
    pinned_mixes_data: list[dict[str, Any]] = []  # see Comparison.pinned_mixes_data


# ---------------------------------------------------------------------------------------------- rows

RecordUnit = Literal["cell", "row", "column"]


class Region(Closed):
    """A rectangle of a stored table that holds records of one table of the schema, and where each
    field of a record is printed. Rows and columns are counted from 0 in the stored grid, both ends
    included. One record is one data cell, one row or one column of the rectangle (`unit`). A field's
    reference is {"from": "cell"} (the data cell itself), {"from": "row", "columns": [1]} (those
    columns, in the record's own row), {"from": "column", "row": 0} (that row, in the record's own
    column) or {"text": "..."} (one value for the whole region, as the paper prints it). A field
    printed in parts has several references."""

    schema_table: str
    unit: RecordUnit
    first_row: int
    last_row: int
    first_col: int
    last_col: int
    fields: dict[str, list[dict[str, Any]]] = {}  # each field's references, in the order its value is put together
    evidence: str = ""
    note: str = ""


class Fit(Closed):
    """One stored table held against the schema (kb/pipeline/agent/fit.py)."""

    table: str  # the stored table's id
    holds_records: bool | None = None  # None: the session did not say
    what: str = ""
    regions: list[Region] = []
    stop: str = ""  # how the session ended


class FieldValue(Closed):
    """One field of a row. `printed_at` holds the address of each cell the value was read from, in
    order; the value is its parts joined by ", ". A part the reader gave as text has no cell:
    `given` is true, and `quoted_in` names the stored passage or table that prints the first such
    part, when one does. A value read from a grid rebuilt from extracted values (a figure, or a
    table the store holds no cells of) has no cell: `origin` says what it was read from, `records`
    names the extraction records, and `printed_at` holds their addresses where they have one."""

    value: str
    printed_at: list[Address] = []
    given: bool = False
    quoted_in: str | None = None
    origin: Literal["figure", "text", "table"] | None = None
    records: list[str] = []


class Row(Closed):
    table: str  # the schema's table
    source_table: str  # the stored table it was read from
    region: int  # which region of that table's fit, from 0
    fields: dict[str, FieldValue]


class Rows(Closed):
    """Stage rows: a paper's tables as rows of the tables a schema file declares."""

    work_id: str
    schema_name: str = ""
    schema_sha256: str = ""
    reader: str = ""  # "<provider>:<model>", or "" when no agent was chosen and no table was fitted
    fits: list[Fit] = []
    rows: list[Row] = []
    dropped: dict[str, int] = {}  # records not written, by reason
    cost_usd: float = 0.0


# ------------------------------------------------------------------------------------------- compare


class Comparison(Closed):
    """Stage compare: the rebuilt records against the current store, for one paper."""

    work_id: str
    pinned: dict[str, int]  # reproduced, moved (same content, new evaluation), changed, missing
    comparison_ready: float | None = None  # share of the paper's rebuilt results a comparison can use
    results: int = 0
    lacking: dict[str, int] = {}  # what the results that are not comparison-ready lack, by field
    repin: dict[str, str] = {}  # pinned evaluation id -> the rebuilt evaluation holding its results
    # pinned evaluations whose results the paper's list of its data puts on more than one data record:
    # {"evaluation", "data": {data record id: results on it}}; kept on one evaluation, for a person to judge
    pinned_mixes_data: list[dict[str, Any]] = []


# ------------------------------------------------------------------------------------------ envelope

EvalStatus = Literal["pass", "fail", "measured", "not_applicable", "not_ready"]


class EvalResult(Closed):
    """A stage's eval for one paper. `pass`/`fail` when the stage has a bar, `measured` when it only reports."""

    status: EvalStatus
    metrics: dict[str, float | int | None] = {}
    notes: list[str] = []


StageStatus = Literal["ok", "stub", "skipped", "error"]


class InputRef(Closed):
    """One output a stage read: the stage, its version and the sha256 of its payload."""

    stage: str
    version: str
    sha256: str


class Envelope(Closed):
    """What a stage stores for one paper at one version."""

    stage: str
    version: str
    contract: str = ""  # 12 hex of the sha256 of the payload model's JSON Schema
    work_id: str
    inputs: list[InputRef] = []
    input_sha256: str  # one hash over `inputs`, compared to decide whether the output is current
    status: StageStatus
    reason: str = ""
    cost_usd: float = 0.0
    created_at: str
    payload: dict[str, Any] = {}
    eval: EvalResult | None = None


class StageRun(Closed):
    stage: str
    version: str
    status: StageStatus
    reused: bool
    reason: str = ""
    cost_usd: float = 0.0
    eval: EvalResult | None = None


class PaperRun(Closed):
    work_id: str
    stages: list[StageRun]


class RunReport(Closed):
    """One `pipeline run`: every paper, every stage, and the evals summed over papers."""

    run_id: str
    started_at: str
    versions: dict[str, str]
    start: str
    stop: str
    cap_usd: float
    spent_usd: float
    papers: list[PaperRun]
    summary: dict[str, dict[str, Any]]
    e2e: dict[str, Any] | None = None  # kb/pipeline/e2e.py, when dev gold papers reached the records stage


MODELS: tuple[type[BaseModel], ...] = (
    Archived,
    Structured,
    Mentions,
    Embedded,
    Extraction,
    Reading,
    Cast,
    Links,
    RecordBatch,
    Comparison,
    Rows,
    Envelope,
    RunReport,
)
