"""The metric agent as the records stage's metric step.

PIPELINE_METRIC_AGENT=<provider>:<model> (for example openrouter:deepseek/deepseek-v4.1-flash) makes
the records stage name the metrics of headings its rules cannot name with the workspace agent,
which reads the paper's own files (article, tables, spreadsheets), instead of the one-call step in
kb/linking/link_metric.py. Unset, the stage is unchanged. Scores of each setup: rounds.md.

PIPELINE_METRIC_TOOLSET=store gives the agent the paper as the structure stage read it
(store_space.py): the tables and passages every other stage uses, with the store's references as
locators. Unset or `workspace`, the agent parses the files itself, as before.
"""

from __future__ import annotations

import hashlib
import io
import os
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kb.pipeline import legacy
from kb.pipeline.agent import harness, metric, store_space
from kb.pipeline.agent.workspace import Doc, Workspace, render_grid
from kb.pipeline.structure import store

ENV = "PIPELINE_METRIC_AGENT"
STORED = "PIPELINE_AGENT_STORED"
REPOS = "PIPELINE_METRIC_REPOS"
TOOLSET = "PIPELINE_METRIC_TOOLSET"
EFFORT = "medium"
MAX_TURNS = 30
WORKERS = 6  # sessions of one paper asked at once
# The most one paper's sessions may cost in a run. Nearly every paper is named for under 30 cents; a
# paper with a dozen wide tables asked for 1.93 dollars of sessions and was still asking (22 Dec 2026).
PAPER_USD = 0.6
# Labels are asked from the value outwards, so a table's row labels are asked only where its
# columns name no metric: asking every label cost about $1 a paper (rounds.md, round 22).
TWEAKS = frozenset({"nearest-first"})
CITING = "PIPELINE_METRIC_CITING"  # 1: each session is shown the paragraphs that cite its tables and figures


def tweaks() -> frozenset[str]:
    return TWEAKS | ({"citing"} if os.environ.get(CITING) == "1" else frozenset())


DATA_MEDIA = {
    "text/csv": ".csv",
    "text/tab-separated-values": ".tsv",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-excel.sheet.macroenabled.12": ".xlsm",
}
PACKED_SUFFIXES = frozenset(DATA_MEDIA.values())
PACKED_FILES, PACKED_BYTES = 20, 50_000_000  # the most data files taken from one zip, and the largest
HERE = Path(__file__).parent
CODE = [
    HERE / f for f in ("step.py", "metric.py", "harness.py", "tools.py", "workspace.py", "paper.py", "store_space.py")
]


def chosen() -> tuple[str, str] | None:
    """(provider, model) from the environment, or None when the agent is not chosen."""
    value = os.environ.get(ENV) or ""
    if not value:
        return None
    provider, _, model = value.partition(":")
    if provider not in harness.PROVIDERS or not model:
        raise ValueError(f"{ENV} must be <{'|'.join(harness.PROVIDERS)}>:<model>, not {value!r}")
    return provider, model


def toolset() -> str:
    """`store` when the agent reads the paper through the normalised store, else `workspace`."""
    value = os.environ.get(TOOLSET) or "workspace"
    if value not in ("workspace", "store"):
        raise ValueError(f"{TOOLSET} must be workspace or store, not {value!r}")
    return value


def files_of(work: Any, read: Callable[[str], bytes | None]) -> list[tuple[str, str, bytes]]:
    """(role, name, bytes) of a work's article and data files that can be read."""
    out = []
    listed = {f.sha256 for f in work.files}
    for f in work.files:
        if f.role in metric.ARTICLE_SUFFIX:
            name = f.sha256[:12] + metric.ARTICLE_SUFFIX[f.role]
        elif f.media_type in DATA_MEDIA:
            name = f.sha256[:12] + DATA_MEDIA[f.media_type]
        else:
            # a member the archive already files as a file of the work is read as that file
            out.extend(
                (f.role, f"{f.sha256[:12]}-{name}", inner)
                for name, inner in packed(read(f.sha256) or b"")
                if hashlib.sha256(inner).hexdigest() not in listed
            )
            continue
        data = read(f.sha256)
        if data is not None:
            out.append((f.role, name, data))
    return out


def packed(data: bytes) -> list[tuple[str, bytes]]:
    """(name, bytes) of the data files inside a zip archive: a publisher often serves a paper's
    workbooks as one zip ("data_files_s1_and_s2.zip"), and the tables the values were read from
    are in there. A workbook served under a media type that does not say so is given whole."""
    if data[:4] != b"PK\x03\x04" or not zipfile.is_zipfile(io.BytesIO(data)):
        return []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        if any(i.filename == "xl/workbook.xml" for i in infos):
            return [("workbook.xlsx", data)]
        wanted = [
            i
            for i in sorted(infos, key=lambda i: i.filename)
            if Path(i.filename).suffix.lower() in PACKED_SUFFIXES
            and not Path(i.filename).name.startswith((".", "~"))
            and "__MACOSX" not in i.filename
            and i.file_size <= PACKED_BYTES
        ]
        return [(Path(i.filename).name, z.read(i)) for i in wanted[:PACKED_FILES]]


def repositories(environ: dict[str, str] | None = None) -> bool:
    """Whether the agent reads the paper's GitHub repositories: yes, unless PIPELINE_METRIC_REPOS is
    0, off or false. A metric a table abbreviates ("Frac. hits", "EF") is often defined only in the code."""
    return ((os.environ if environ is None else environ).get(REPOS) or "1").strip().lower() not in ("0", "off", "false")


def recorded(work: Any) -> tuple[str, ...]:
    """The repository addresses the work's metadata records, the paper's own first."""
    listed = [r for r in getattr(work, "code_repositories", None) or [] if isinstance(r, dict) and r.get("url")]
    return tuple(r["url"] for r in sorted(listed, key=lambda r: r.get("relation") != "own"))


def github() -> Any:  # pragma: no cover - network
    return legacy.file("extractor/repo.py", "extractor_repo").github_get


def metrics(
    work: Any,
    read: Callable[[str], bytes | None],
    runner: Any,
    vocab: Any,
    titles: dict[str, str],
    document: Any = None,
    get: Any = None,
    read_tables: Any = None,
) -> Callable[[list[dict]], dict[str, dict]]:
    """The records writer's `metrics(headings)` callable, run by the agent in the work's workspace,
    which is read only when the writer has headings to ask about. With `document` (the structure
    stage's), the workspace is the store's tables and passages instead of the files parsed again.
    `read_tables` (the structure stage's document too) gives a workspace built from the files the
    tables a reader proposed from a PDF, which the files' own markup does not hold."""
    built: list[Workspace] = []

    def name(headings: list[dict]) -> dict[str, dict]:
        if not built and document is not None:
            article = [(role, data) for role, _, data in files_of(work, read) if role in metric.ARTICLE_SUFFIX]
            built.append(store_space.space(document, article))
        if not built:
            built.append(Workspace.build(files_of(work, read), get, recorded(work)))
            if read_tables is not None:
                add_read_tables(built[0], read_tables)
        papers = {h["paper"] for h in headings}
        out, _ = metric.decide(
            headings,
            vocab,
            runner,
            {},
            titles,
            spaces={p: built[0] for p in papers},
            tweaks=tweaks(),
            strict=True,
            workers=WORKERS,
            ceiling=PAPER_USD,
        )
        return out

    return name


def add_read_tables(space: Workspace, document: Any) -> int:
    """Add the tables a reader proposed from a PDF to a workspace built from the paper's files.
    `Workspace.build` finds tables in markup only, so for a paper held as a PDF the agent had the
    pages as text and no table to open ("The workspace has no table for this paper"). Returns how
    many were added."""
    before = len(space.docs)
    for t in document.tables:
        if t.read_by == "markup":
            continue
        rows = store.grid_of(t)
        head = " ".join(filter(None, [t.label, t.caption]))
        body = "\n".join(filter(None, [head, render_grid(rows), t.footnotes]))
        space.add(Doc(f"table:{t.id}", "table", t.label or t.id, body, rows))
    return len(space.docs) - before


def runner(provider: str, model: str, cache: Path, cap_usd: float) -> harness.Runner:
    made = harness.Runner(cache, cap_usd, provider, model, EFFORT, MAX_TURNS)
    made.keep_out_of_turns = True  # a paper is run many times; an empty session is paid for once
    made.stored_as = stored_as()
    return made


def stored_as(environ: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """Other agents whose stored answers this run uses before asking its own, from
    PIPELINE_AGENT_STORED=<provider>:<model>[,<provider>:<model>]."""
    value = (os.environ if environ is None else environ).get(STORED) or ""
    pairs = [tuple(part.strip().partition(":")[::2]) for part in value.split(",") if part.strip()]
    if any(provider not in harness.PROVIDERS or not model for provider, model in pairs):
        raise ValueError(f"{STORED} must be <provider>:<model>[,...], not {value!r}")
    return pairs  # type: ignore[return-value]
