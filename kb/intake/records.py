#!/usr/bin/env python3
"""Records from an extraction: step 3 of the ingestion pipeline (docs/ingestion.md).

One extraction document (kb/extractor/run.py) in, one batch of `needs_review` records out, plus the
entities the paper names that the store does not hold yet. No model is called.

For each extracted value:

- The value must parse as one number (a spread in brackets or after a plus-minus sign is allowed).
- The metric is resolved against the metric vocabulary from the value's labels, nearest first
  (kb/extract.py), then from the caption of its table when the caption
  names exactly one metric. A value whose metric does not resolve is not written; its printed
  metric name is counted in `metric_requests`.
- The system, benchmark and dataset are found with a matcher from kb/linking (`ranked` by default),
  with the paper's own records hidden, so a link is always to a record another paper supports.
- Every result gets an evaluation with exactly one system, assessment and data link
  (docs/record-contract.md). The system is a configuration named as the paper prints it,
  `configuration_of` the matched model or method when there is one. The assessment is a protocol
  for the table, figure or passage, `part_of` the matched benchmark when there is one. The data is
  the matched dataset, or a dataset subset for the protocol when there is none.
- A system with no match becomes an entity request: the name and where the paper uses it, for the
  entity intake agent (agents/intake.md) to research and add.

Every record carries `attributes.promoted_by`: this writer and the extractor version. Readers that
keep machine-written records out of gold data key on that attribute. A result also carries
`extraction_id`, the id of the extracted value it was written from.

    python kb/intake/records.py --extraction <doc.json> --source-id <id> --out <dir>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
KB = HERE.parent
ROOT = KB.parent
for p in (KB, KB / "linking", KB / "experiments"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from arms.captions import Captions  # noqa: E402,F401

WRITER = "kb/intake/records.py"
# Comparison fields the extraction does not carry yet. Null blocks automatic comparison.
UNREAD_COMPARISON = ("dataset_version", "split", "population", "inputs", "adaptation", "metric_implementation",
                     "aggregation", "budget")
_NUM = r"[-+\u2212]?(?:\d{1,3}(?:[,\u2009\u202f ]\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+\u2212]?\d+|\s*[x\u00d7]\s*10\^?[-+\u2212]?\d+)?|[-+\u2212]?\.\d+"
# A whole printed value: one number, an optional percent sign, then optionally a spread or the
# counts behind it in brackets, or a spread after a plus-minus sign, and trailing footnote marks. Ranges, ratios, comparators
# and anything else do not parse.
_SPREAD = rf"(?:{_NUM})\s*%?(?:\s*(?:-|\u2013|\u2014|,|;|to)\s*(?:{_NUM})\s*%?)?"
# What a bracket after the value may hold: a spread, or the counts the value was worked out from
# ("12.5% (1/8)"), a spread behind its plus-minus sign ("0.302 (± 0.003)"), each after a short name of what it is ("95% CI, 0.97–1.00", "SD 0.02", "n = 8").
# A footnote letter may follow the percent sign ("16%b (13%–20%)").
# A comparator or a unit in the bracket ("p < 0.05", "2 mm") still does not parse.
_NAMED = r"(?:(?:\d+(?:\.\d+)?\s*%\s*)?[A-Za-z][A-Za-z .]{0,30}?[,:=]?\s*)?"
_PART = rf"{_NAMED}(?:\d+\s*/\s*\d+|\u00b1?\s*{_SPREAD})"
NUMBER = re.compile(rf"^({_NUM})\s*(?:(%)[a-z]?)?(?:\s*(?:\(\s*{_PART}\s*\)|\[\s*{_PART}\s*\]|\u00b1\s*(?:{_NUM})\s*%?))?\s*[*\u2020\u2021\u00a7#]*$")


def short(*parts: str) -> str:
    return hashlib.sha256("\u0000".join(parts).encode()).hexdigest()[:12]


# A count printed with its total ("3/5" tasks solved, "328/833" cases): the count is the value.
# Two decimals with a slash ("0.71/0.65") are two values, and a first number above the second
# ("5/3") is a ratio: neither parses.
OF_A_TOTAL = re.compile(r"^(\d+)\s*/\s*(\d+)$")


def numeric(printed: str) -> tuple[str | None, bool]:
    """The decimal string of a printed value, and whether it is printed as a percentage."""
    part = OF_A_TOTAL.match(printed.strip())
    if part and int(part.group(1)) <= int(part.group(2)):
        return str(int(part.group(1))), False
    # a sign set apart from its number ("− 0.002 ± 0.016"), as a typeset table prints it
    m = NUMBER.match(re.sub(r"^([-+\u2212])\s+(?=[\d.])", r"\1", printed.strip()))
    if not m:
        return None, False
    text = re.sub(r"[,\u2009\u202f ]", "", m.group(1)).replace("\u2212", "-")
    text = re.sub(r"[x\u00d7]10\^?", "e", text)
    return str(Decimal(text)), bool(m.group(2))  # every string NUMBER accepts is a decimal once cleaned


def rounds_to(full: Decimal, printed: str, percent: bool = False) -> bool:
    """A stored number is the printed one once rounded to the decimals the paper prints; a printed
    percentage may be stored as a fraction. Whole numbers are never matched this way: too many
    different values round to the same one."""
    shown = Decimal(printed)
    places = max(-shown.as_tuple().exponent, 0)
    if places == 0 and full != shown:
        return False
    return any(round(x, places) == shown for x in ((full, full * 100) if percent else (full,)))


# A row label that names a split or an aggregate, not a system: "split 1", "fold 3", "mean".
NOT_A_SYSTEM = re.compile(r"(?:(?:split|fold|seed|run|rep|replicate|trial)[ _#-]*\d+|mean|median|average|avg|std|sd|overall|total|all)$", re.I)

SOURCE_DEFINED = "source-defined-measure"  # data/vocab/metric.ttl

# A header that is a tally: "Missing Count", "n called", "No. of variants".
COUNT = re.compile(r"\bcount\b|^\s*(n|no\.?|number)[ _]+(of\s+)?\w", re.I)


class Vocab:
    def __init__(self):
        import extract as kb_extract
        self.kb_extract = kb_extract
        self.metrics = kb_extract.load_scheme_labels("metric", ROOT)
        self.directions = kb_extract.load_metric_directions(ROOT)
        ttl = (ROOT / "data/vocab/metric.ttl").read_text("utf-8")
        self.valid = set(re.findall(r"^:([a-z0-9-]+)\s+a\s+skos:Concept", ttl, re.MULTILINE))

    def heading(self, text: str) -> str | None:
        """The one valid metric concept a heading names, or None."""
        if not text.strip():
            return None
        key, count, _ = self.kb_extract.resolve_metric_heading(self.metrics, text)
        return key if key and count <= 1 and key in self.valid else None

    def caption_metrics(self, caption: str) -> dict[str, str]:
        """Metric label to concept for every metric a caption names. A label inside a longer label
        that also matched ("correlation" in "Pearson correlation") is left out."""
        low = caption.casefold()
        spans = []
        for label in self.metrics:
            if len(label) > 2 and label in low:
                key = self.heading(label)  # the one concept the label settles on, as for a column heading
                if key:
                    spans += [(m.start(), m.end(), label, key)
                              for m in re.finditer(r"(?<![\w-])" + re.escape(label) + r"(?![\w-])", low)]
        return {s[2]: s[3] for s in spans
                if not any(o[0] <= s[0] and s[1] <= o[1] and (o[1] - o[0]) > (s[1] - s[0]) for o in spans)}

    def in_caption(self, caption: str) -> str | None:
        """The metric a caption names, when it names exactly one."""
        found = set(self.caption_metrics(caption).values())
        return found.pop() if len(found) == 1 else None

    def by_caption(self, heading: str, caption: str) -> str | None:
        """The one metric of a caption that a column heading abbreviates: "CDS-Short Edit" under a
        caption naming edit distance, or "Succ." under one naming success rate."""
        words = re.findall(r"[^\W_]+\.?", heading.casefold())
        found = set()
        for label, key in self.caption_metrics(caption).items():
            parts = re.findall(r"[^\W_]+", label)
            for w in words:
                stem = w.rstrip(".")
                if len(stem) >= 3 and any(part == stem or (w.endswith(".") and part.startswith(stem)) for part in parts):
                    found.add(key)
        return found.pop() if len(found) == 1 else None

    def named(self, text: str) -> tuple[str | None, bool]:
        """(concept, settled) for one label. Settled means the label names a metric."""
        text = re.sub(r"\(?[\u2191\u2193]\)?", " ", text).strip()  # direction arrows in headings
        tries = [text]
        inner = re.fullmatch(r"\s*(.+?)\s*\(([^()]+)\)\s*", text)
        if inner:
            tries += [inner.group(1), inner.group(2)]  # "Matthews correlation coefficient (MCC)"
        for t in tries:
            key, count, _ = self.kb_extract.resolve_metric_heading(self.metrics, t)
            if key and count <= 1 and key in self.valid:
                return key, True
        if COUNT.search(text):
            return "count", True
        return None, False

    def metric(self, pred: dict, caption: str = "") -> tuple[str | None, str, str]:
        """The metric concept of a value, where it was read (its own labels, nearest first, then the
        caption of its table) and the label that named it."""
        # A label the paper's own list of systems holds as a system's printed name names no metric,
        # whatever letters it has ("Glide_SP" is not a specificity). A subject only a table reading
        # named is still asked: it may be a heading that holds the measure ("Specificity (mock 03)").
        subject = {str(x).strip().casefold() for x in (pred.get("cast") or {}).get("held") or []}
        for text in [pred.get("metric") or ""] + list(reversed(pred.get("labels") or [])):
            if text.strip() and text.strip().casefold() not in subject:
                key, settled = self.named(text)
                if settled:
                    return (key, "label", text) if key else (None, "", "")
        if not caption:
            return None, "", ""
        key = self.in_caption(caption)
        if key:
            return key, "caption", ""
        for text in reversed(pred.get("column_labels") or pred.get("labels") or []):
            key = None if text.strip().casefold() in subject else self.by_caption(text, caption)
            if key:
                return key, "caption", text
        return None, "", ""


def locate(pred: dict) -> dict:
    """Where a value is, as fields: file, then table, figure or passage, with the row and column
    labels that select the cell. Empty fields are left out."""
    table = pred.get("table_ref") or (pred.get("context") if pred["kind"] == "table" else None)
    fields = {
        "file": pred["file"], "table": table, "figure": pred.get("figure_id"), "panel": pred.get("panel"),
        "cell": pred.get("address"),
        "row_labels": [x for x in pred.get("row_labels") or [] if x],
        "column_labels": [x for x in pred.get("column_labels") or [] if x],
        "sentence": pred.get("context") if pred["kind"] == "text" else None,
    }
    if not fields["row_labels"] and not fields["column_labels"]:
        fields["labels"] = [x for x in pred.get("labels") or [] if x]  # extractions before the labels were split
    return {k: v for k, v in fields.items() if v}


def where(pred: dict) -> str:
    """The locator as one line, rendered from `locate`."""
    loc = locate(pred)
    parts = [f"file {loc['file']}"]
    if "table" in loc:
        parts.append(f"table {loc['table']}")
    if "figure" in loc:
        parts.append(f"figure {loc['figure']}" + (f" panel {loc['panel']}" if "panel" in loc else ""))
    if "cell" in loc:
        parts.append(f"cell {loc['cell']}")
    if "row_labels" in loc:
        parts.append("row " + " / ".join(loc["row_labels"])[:200])
    if "column_labels" in loc:
        parts.append("column " + " / ".join(loc["column_labels"])[:200])
    if "labels" in loc:
        parts.append("labels " + " / ".join(loc["labels"])[:200])
    if "sentence" in loc:
        parts.append(f'sentence "{loc["sentence"][:200]}"')
    return "; ".join(parts)


COPIED = re.compile(r"\b(taken|copied|adopted|cited|quoted|reproduced|borrowed) from\b|\bas reported (in|by)\b"
                    r"|\breported (in|by) (the )?(original|respective|their|prior|previous)\b"
                    r"|\bfrom the (original|respective) (paper|papers|publication|publications|work|works)\b", re.I)


OWN_DATA = (".xlsx", ".xls", ".csv", ".tsv")
# A file inside an archive the authors deposited: the extractor unpacks a supplement or attached data
# file of the paper into a folder named after its role (kb/extractor/run.py, paper_files).
DEPOSITED = re.compile(r"^(?:supplement|other)-\d+/")


def origin_of(pred: dict, caption: str) -> str:
    """Who produced a number. A caption or label that says values come from other work makes it a
    compilation. Otherwise it is the authors' own when it has a caption, is in the text or a figure,
    or is in a data file of the paper (a supplementary spreadsheet, a file of its repository, any
    file of an archive the authors deposited, such as a PDF of extended data tables). A table of
    the article with no caption read is unreported: its caption is where copying is said."""
    text = " ".join([caption, *(pred.get("labels") or []), pred.get("context") or ""])
    if COPIED.search(text):
        return "paper_compilation"
    file = pred.get("file") or ""
    own = caption or pred["kind"] in ("text", "figure") or file.lower().endswith(OWN_DATA) or DEPOSITED.match(file)
    return "author_reported" if own else "unreported"


def column_system(pred: dict, chosen: dict, tables: set = frozenset(), shared: set = frozenset()) -> str:
    """The label that names a table value's system where it is not the row's own label, which the
    extractor gives as the system of every table value (a default there, not a reading).

    A column label: a table with its models in the columns and benchmarks in the rows ("Spanish"
    under "gpt-oss-120b"). The link stage must have found a record under the column label as a whole
    ("BLAST ρ" over a column of correlations with BLAST is a metric heading), or the value's table
    must have such a column (`tables`): beside "CNN" and "ResNet-LM", "HyenaDNA tiny" is a system too.

    An earlier row label: the system printed once as the group of its rows ("AbMPNN" over "light"
    and "heavy"), where the link stage found a record under it as a whole and the row's own label
    stands under another group of the table too (`shared`): a label under one group only is a name
    of its own ("SPIN" under the method class "MLP"). A later row label is not taken (a harness
    "Claude Code" after the model's own row label), nor a group in a table with its systems in the
    columns ("Alignment" over benchmark rows). "" for any other value."""
    label = chosen.get("system_label") or ""
    if pred.get("kind") != "table" or label == (pred.get("system") or "").strip():
        return ""
    whole = chosen.get("by") == "record" and chosen.get("whole")
    if label in (pred.get("column_labels") or []):
        return label if whole or table_key(pred) in tables else ""
    rows = pred.get("row_labels") or []
    own = (pred.get("system") or "").strip()
    # a group stands before the row's own label; in a table with its systems in the columns it is a category
    group = label in rows and own in rows and rows.index(label) < rows.index(own)
    return label if whole and group and table_key(pred) not in tables and (table_key(pred), own) in shared else ""


def voted(pred: dict, chosen: dict, name: str, tables: set) -> bool:
    """Whether a label the link stage gave a value by its place in the table is taken: only the
    innermost column label of a table that has a column named by a record, and only where the link
    stage read no other name for the value. In a chart, in a row position or over a group of
    columns the place holds a number ("1000"), a setting ("None") or a group ("OpenAI baselines")."""
    label = chosen.get("system_label") or ""
    same = (not name or spelling(name) == spelling(label)) and len(spelling(label)) > 1  # "n" heads a column of counts
    return pred.get("kind") == "table" and (pred.get("column_labels") or [""])[-1] == label and same and table_key(pred) in tables


def read_column(pred: dict, chosen: dict, name: str) -> str:
    """The column label of a table value, the innermost first, that the link stage read as the
    value's system by name where it found no record ("GNN" over rows of tasks, in a table none of
    whose models the database knows; "gpt-oss-20b" over its columns "low" and "medium"), and the
    extractor's system is only the row label it gives by default. "" otherwise."""
    own = (pred.get("system") or "").strip()
    if pred.get("kind") != "table" or not name or chosen.get("system") or own not in (pred.get("row_labels") or []):
        return ""
    return next((x for x in reversed(pred.get("column_labels") or []) if spelling(bare_name(x)) == spelling(name)), "")


def told(pred: dict) -> bool:
    """A value from a table that was read as a whole, whose reading gave what it measures a concept
    (kb/pipeline/readings.py). Where the reading only read the quantity's printed name, the name is
    the value's metric label and the rules and the metric step name its concept, as for any value."""
    concept = (pred.get("reading") or {}).get("concept")
    # a generic concept ("proportion" for "Frac. hits (%)") is where a reader lands when it does not
    # know the measure: like the rules' own generic answers, it is left to the metric step
    return bool(concept) and concept not in GENERIC_METRICS and bool((pred.get("metric") or "").strip())


def table_key(pred: dict) -> tuple:
    return (pred.get("file"), pred.get("table_ref") or pred.get("context") or "")


def heading_of(pred: dict, caption: str, paper: str) -> dict:
    """The labels that say what a value measures, its system left out, nearest the value last.
    A table read as a whole said where the quantity and the conditions are named: the labels its
    reading did not use tell the value from its neighbours (a file name, a panel) and are left out,
    or a sheet of thousands of file names is all the metric step gets asked about. Where the
    reading named no quantity they stay: one of them is then the only label that can name it
    ("mean R S" over a column the reading took for a condition)."""
    system = (pred.get("system") or "").strip()
    spare = set((pred.get("reading") or {}).get("spare") or []) if pred.get("column_labels") else set()
    labels = [x for x in [*(pred.get("row_labels") or []), *(pred.get("column_labels") or [])] or pred.get("labels") or []
              if x and x.strip() != system and x not in spare]
    if pred.get("metric") and pred["metric"] not in labels:
        labels.append(pred["metric"])
    return {"id": short(json.dumps([labels, caption], ensure_ascii=False)), "paper": paper, "labels": labels, "caption": caption}


CONTEXT_CHARS, CONTEXT_SENTENCES = 300, 3
# What the rules name a heading that says only "a share" or "a number" ("Frac. hits (%)" under a
# caption with "fraction of", "# genes"). The paper often means something more specific (a fraction
# of all hits found is recall), so the metric step is asked about such a heading too, and its answer
# is taken when it names another concept.
GENERIC_METRICS = frozenset({"proportion", "count"})


def unsettled(metric: str | None, read_from: str | None, label: str = "") -> bool:
    """Whether the rules' metric for a value is left to the metric step when it names another
    concept: no metric, a generic one, one read from the table's caption and not from the value's
    own heading, or one read from a heading of a single letter. A caption names what the table is
    about ("Improved precision in fusion detection", "Throughput change is computed relative to ...")
    over columns that print other measures ("fusions identified", "Throughput (tok/s)"). A single
    letter is what the paper's words make of it: "r" is Pearson's correlation in one paper and
    Spearman's, by its caption, in the next."""
    return not metric or metric in GENERIC_METRICS or read_from == "caption" or one_letter(label)


def one_letter(label: str) -> bool:
    return len(re.sub(r"[\W_]+", "", label or "")) == 1


def defining_text(heading: dict, sentences: list[str]) -> list[str]:
    """Sentences of the paper that hold the label nearest the value as a whole word, one that
    defines it as a short form ("enrichment factor (EF)") first. Each is cut to CONTEXT_CHARS."""
    label = (heading["labels"] or [""])[-1].strip()
    word = re.compile(rf"(?<!\w){re.escape(label)}(?!\w)", 0 if len(label) <= 4 else re.I) if label else None
    held = [s for s in sentences if word and word.search(s)]
    held.sort(key=lambda s: f"({label})" not in s)
    return [t[:CONTEXT_CHARS] for t in held[:CONTEXT_SENTENCES]]


def printed_direction(name: str) -> str | None:
    """The direction a paper prints beside a metric's name as an arrow: "KS ↓", "Match ↑"."""
    up, down = any(c in name for c in "↑⬆"), any(c in name for c in "↓⬇")
    return None if up == down else ("higher" if up else "lower")


def directed(direction: str, pred: dict) -> str:
    """The direction, or the arrow the paper prints in the value's own heading when the metric's
    concept has none: "SF (%)(↓)" under a plain proportion is lower."""
    if direction in ("higher", "lower"):
        return direction
    heading = " ".join([pred.get("metric") or "", *(pred.get("column_labels") or [])])
    elsewhere = pred.get("printed_direction")  # the paper's arrow for the same heading in another table
    return printed_direction(heading) or (elsewhere if elsewhere in ("higher", "lower") else None) or direction


def group_of(pred: dict) -> str:
    """What one protocol covers: a table, a figure, or the paper's running text in one file."""
    if pred["kind"] == "text":
        return f"{pred['file']}#text"
    return f"{pred['file']}#{pred.get('table_ref') or pred.get('figure_id') or pred.get('context') or pred['kind']}"


# "001" is a code, not a quantity.
NOT_A_NAME = re.compile(
    r"(?!0\d)[<>≤≥~≈]?\s*\d[\d.,]*\s*(?:(?:[-–—]|to)\s*[<>≤≥]?\s*\d[\d.,]*)?\s*[%+]?$"  # 0.5–1, >10, 95%
    r"|[(\[]\s*-?[\d.]+\s*,\s*-?[\d.]+\s*[)\]]$"  # an interval: (0.1, 1]
    r"|(?:/|[A-Za-z]:\\)\S*$|\S+/\S+\.\w{2,5}$"  # a file path
    r"|(?i:(?:split|fold|repeat|seed|run|iteration|replicate|trial)\s*#?\s*\d+)$"  # a split of the data: split 4
    r"|(?i:mean|median|average|avg|mean and (?:standard deviation|sd|std)|mean\s*(?:±|\+/-)\s*(?:sd|std|se)"
    r"|all|overall|total)(?:\s*\([^()]*\))?$"  # a summary: "median (eV)", "all"
    r"|-?\d[\d.,]*\s*%?\s*(?:±|\+/-)\s*\d[\d.,]*\s*%?$")  # a printed value: 0.045 ± 0.06

# A citation mark after a name: "BPMF [41]", "MAML (w/ BPMF embs.) [12, 41]".
CITATION = re.compile(r"\s*\[\d+(?:\s*[,–-]\s*\d+)*\]\s*$")
# What a table cell adds to a system's name: a place in a ranking before it ("3rd: mOTU"), a stray
# semicolon or the paper it comes from after it ("BART;", "MBART; Chipman et al. (2022)").
RANKED = re.compile(r"^\d+(?:st|nd|rd|th):\s+(?=\S)")
CITED = re.compile(r"\s*;\s*(?:[A-Z][\w'’.-]+(?:\s+et\s+al\.?|\s+(?:and|&)\s+[A-Z][\w'’.-]+)?,?\s*\(?\d{4}[a-z]?\)?)?\s*$")


# Folders of a paper's repository that do not hold what the paper reports: another project's code
# kept beside it (its README prints that project's own benchmarks) and the raw output of runs.
NOT_THE_PAPERS = frozenset({"env", "envs", "third_party", "third-party", "thirdparty", "vendor", "vendored", "external",
                            "extern", "site-packages", "node_modules", "submodules", "outputs", "logs", "wandb",
                            "checkpoints"})


def beside_the_paper(file: str | None) -> bool:
    """Whether a file of the paper's repository lies in a folder of vendored code or raw run output."""
    parts = (file or "").casefold().split("/")
    return parts[0].startswith("repository") and bool(NOT_THE_PAPERS & set(parts[1:-1]))


MARKED = re.compile(r"^\([a-z]\)\s+(?=\S)|\s*[†‡§¶*]+$")  # a panel letter before a name, a footnote mark after it
def bare_name(label: str) -> str:
    """A system label without a citation, a trailing semicolon, a rank prefix, a panel letter or a
    footnote mark."""
    return MARKED.sub("", RANKED.sub("", CITED.sub("", CITATION.sub("", label))))


def spelling(label: str) -> str:
    """What two spellings of one name share: "Cell BLAST", "Cell_BLAST" and "Cell-BLAST". Only
    spaces, underscores and hyphens inside the name are dropped, so "+ X" is not "- X"."""
    return re.sub(r"(?<=\w)[\s_-]+(?=\w)", "", label.casefold())


def beside_metric(text: str, vocab: "Vocab") -> str:
    """What a heading says beyond the metric it names: "HS" in "Precision HS (%)". Empty when the
    heading names no metric, or nothing else."""
    words = re.sub(r"\([^)]*\)", " ", text).split()
    for i in range(1, len(words)):
        for metric, rest in ((words[:i], words[i:]), (words[i:], words[:i])):
            rest = " ".join(rest)
            if vocab.heading(" ".join(metric)) and not vocab.heading(rest) and not NOT_A_NAME.match(rest):
                return rest
    return ""


def codes(preds: list[dict]) -> frozenset[str]:
    """Digit strings that are codes in this paper: those as long as a label written with a leading
    zero ("100" beside "001" names a combination, not a quantity)."""
    digits = {x.strip() for p in preds for x in p.get("row_labels") or p.get("labels") or [] if x.strip().isdigit()}
    lengths = {len(x) for x in digits if x.startswith("0") and len(x) > 1}
    return frozenset(x for x in digits if len(x) in lengths)


def read_label(pred: dict, name: str) -> str:
    """The label of a value that states `name`, the system the link stage read for it: the same
    text, whatever its case and spacing. Empty when none does."""
    def plain(text: str) -> str:  # "Glide SP" is the label "Glide_SP"
        return re.sub(r"[\s_]+", " ", text).strip().casefold()

    want = plain(name)
    labels = [*(pred.get("row_labels") or []), *(pred.get("column_labels") or [])] or pred.get("labels") or []
    return next((t.strip() for t in labels if want and plain(t) == want), "")


def system_label(pred: dict, vocab: "Vocab | None" = None, coded: frozenset[str] = frozenset()) -> str:
    """The system a value belongs to: the extractor's system, else the first label, skipping labels
    that name a metric (tables with metrics in rows) and labels that are a number or a range ("0.5–1",
    ">10": a stratum, never a system). In a table whose rows give no name, the system may sit in
    the metric heading ("Precision HS (%)"), and is read from there before other column labels."""
    def name(text: str) -> bool:
        return bool(text) and not (vocab and vocab.heading(text)) and (text in coded or not NOT_A_NAME.match(text))

    subject = (pred.get("system") or "").strip()
    if pred.get("reading") and subject and not NOT_A_NAME.match(subject):
        # A table read as a whole said which label is the subject and which the quantity, so a
        # subject that also reads as a metric's short name is still the subject ("Glide_SP", a
        # docking mode, not specificity; "LR", logistic regression, not a likelihood ratio).
        return subject
    rows, columns = pred.get("row_labels"), pred.get("column_labels")
    first = [pred.get("system") or "", *(rows if rows is not None and columns is not None else pred.get("labels") or [])]
    for text in first:
        if name(text.strip()):
            return text.strip()
    if rows is None or columns is None:
        return ""
    for text in reversed(columns) if vocab else []:
        rest = beside_metric(text, vocab)
        if rest:
            return rest
    return next((text.strip() for text in columns if name(text.strip())), "")


SPREAD = [  # the last column label of a spread column, and what it holds
    (re.compile(r"^\W*(sd|s\.d\.|std|stdev|std\.? ?dev\w*|standard deviation)\W*$", re.I), "standard_deviation", "value"),
    (re.compile(r"^\W*(se|s\.e\.|sem|stderr|std\.? ?err\w*|standard error)\W*$", re.I), "standard_error", "value"),
    (re.compile(r"^(.*[ _.-])?((95 ?% ?)?ci[ _.-]*(95[ _.-]*)?(lower|low|lo|lb)|(lower|low) (95 ?% ?)?(ci|bound|limit))\W*$", re.I),
     "confidence_interval", "lower"),
    (re.compile(r"^(.*[ _.-])?((95 ?% ?)?ci[ _.-]*(95[ _.-]*)?(upper|up|high|hi|ub)|(upper|high) (95 ?% ?)?(ci|bound|limit))\W*$", re.I),
     "confidence_interval", "upper"),
]


def spread_of(pred: dict) -> tuple[str, str] | None:
    """(uncertainty type, field) when the value sits in a spread column of a table, such as SD or CI lower."""
    if not pred.get("address"):
        return None
    last = (pred.get("column_labels") or pred.get("labels") or [""])[-1]
    return next(((kind, field) for rx, kind, field in SPREAD if rx.match(last or "")), None)


def cell_of(address: str) -> tuple[int, int] | None:
    """(row, column) of a markup address (r3c2) or a spreadsheet one (D2)."""
    m = re.fullmatch(r"r(\d+)c(\d+)", address)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.fullmatch(r"([A-Z]+)(\d+)", address)
    if not m:
        return None
    col = 0
    for ch in m.group(1):
        col = col * 26 + ord(ch) - 64
    return int(m.group(2)), col


def spreads(records: list[dict]) -> dict[str, dict]:
    """pred_id of a table value to the uncertainty printed in the spread columns to its right, up to
    the next value column of the same row."""
    rows: dict[tuple, list] = {}
    for pred in records:
        at = cell_of(pred["address"]) if pred.get("address") else None
        if at:
            rows.setdefault((pred.get("table_ref") or pred.get("context"), at[0]), []).append((at[1], pred))
    found: dict[str, dict] = {}
    for cells in rows.values():
        owner = None
        for _, pred in sorted(cells, key=lambda c: c[0]):
            spread = spread_of(pred)
            if not spread:
                owner = pred
                continue
            number = numeric(pred["value"].strip())[0]
            if owner is not None and number is not None:
                entry = found.setdefault(owner["pred_id"], {})
                entry.setdefault(spread[0], {})[spread[1]] = number
                entry[spread[0]].setdefault("columns", []).append((pred.get("column_labels") or pred.get("labels") or [""])[-1])
                entry[spread[0]].setdefault("values", []).append(pred["pred_id"])
    out = {}
    for pred_id, kinds in found.items():
        for kind in ("confidence_interval", "standard_deviation", "standard_error"):
            got = kinds.get(kind)
            if got and (("lower" in got and "upper" in got) if kind == "confidence_interval" else "value" in got):
                out[pred_id] = {"type": kind, **{k: v for k, v in got.items() if k not in ("columns", "values")},
                                "source_column": "; ".join(got["columns"])[:200], "_values": got["values"]}
                break
    return out


def mention(pred: dict, source_id: str, title: str, vocab: "Vocab | None" = None, coded: frozenset[str] = frozenset()) -> dict:
    """A value as the link stage reads it. What a metric heading says beside its metric ("HS" in
    "Precision HS (%)") is a label of its own, so the link stage can name it as the system."""
    labels = [x for x in pred.get("labels") or [] if x]
    if vocab and pred.get("column_labels") and pred.get("row_labels") is not None:
        rest = system_label(pred, vocab, coded)
        if rest and rest not in labels:  # read from beside a metric: the rows gave no name
            labels.append(rest)
    return {"id": pred["pred_id"], "labels": labels, "locator": where(pred), "paper": source_id, "paper_title": title}


def build(doc: dict, source_id: str, title: str, catalogue, matcher, vocab: Vocab, captions=None, decide=None, reuse=None, systems=None,
          metrics=None, data=None) -> dict:
    """`data(pred)` says what a value was measured on by the paper's own list of its data
    (kb/pipeline/data_records.py): {"data": a dataset or part record, "benchmark": a benchmark
    record, "subset": the part's name, "within": the data records above it}, each or all None. The evaluation then links to that data
    record, and no subset is made for its protocol. An evaluation the store already holds
    (`reuse`) keeps the data it has.
    `metrics(headings)` names the metric of headings the writer's own rules cannot name, as
    {heading id: {"metric", "direction", "by"}} (link_metric.decide, once per paper). A heading is
    {"id", "paper", "labels", "caption", "context"}, context being the sentences of the paper's text
    results that hold the label; where it names no concept the measure stays source-defined.
    `systems(candidates, title)` says which labels with no record in the catalogue name a system, as
    {label: kind} (systems.judge). Each gets a record of that kind with its configuration under it;
    without it such labels stay configurations with no parent, listed as entity requests.
    `reuse` maps an evaluation id this writer would make to the id of the same evaluation already in
    the store (the inverse of compare's `repin`). Results then link to the existing evaluation and no
    new evaluation record is written.
    `captions(pred)` gives the caption of a value's table for extractions that do not carry one.
    `decide(items, predictions, catalogue)` is the link stage's choice of which label names the
    system (link_match.decisions); without it, or where it names none, the first label that is not
    a metric is used."""
    work = short(source_id)
    version = doc["extractor_version"]
    stamp = {"promoted_by": f"{WRITER} from kb/extractor/run.py {version}"}
    out: dict[str, dict] = {}
    requests: dict[str, dict] = {}
    unknown_metrics: dict[str, int] = {}
    counts = {"values": 0, "written": 0, "no_metric": 0, "not_numeric": 0, "beside_the_paper": 0, "no_system_label": 0,
              "duplicate": 0, "same_labels": 0, "spread": 0, "with_uncertainty": 0, "also_in_repository": 0, "link_through_other_label": 0, "label_under_two_systems": 0, "system_created": 0, "metric_from_link": 0, "source_defined": 0, "metric_from_caption": 0, "system_label_from_link": 0, "system_label_from_name": 0, "system_label_from_reading": 0, "reading_subject_overruled": 0, "same_labels_other_panel": 0, "duplicate_other_value": 0, "system_linked": 0, "benchmark_linked": 0, "dataset_linked": 0, "dataset_from_the_papers_list": 0, "dataset_list_disagrees": 0}
    seen: dict[tuple, str] = {}  # the value first written under each (evaluation, metric, qualifier)
    first: dict[tuple, str] = {}  # ... and the result it was written as
    # What became of each value, for a person reading a run: written (as which result, with the metric
    # and the system label and which rule gave each) or dropped, and why.
    fates: list[dict] = []

    def fate(pred: dict, what: str, **more) -> None:
        fates.append({"pred_id": pred["pred_id"], "fate": what, **more})

    def put(rec: dict) -> str:
        out.setdefault(rec["id"], rec)
        return rec["id"]

    spread = spreads(doc["records"])
    attached: dict[str, str] = {}  # pred_id of a spread value to the result that carries it
    coded = codes(doc["records"])
    paper = source_id
    matches = {p["pred_id"]: matcher(mention(p, paper, title, vocab, coded), catalogue) for p in doc["records"]}
    decided = decide([mention(p, paper, title, vocab, coded) for p in doc["records"]], matches, catalogue) if decide else {}
    named: dict[str, dict] = {}
    if metrics:
        unnamed = {}
        for pred in doc["records"]:
            caption = pred.get("caption") or (captions(pred) if captions else "")
            if numeric(pred["value"].strip())[0] is not None and not spread_of(pred) and not told(pred) and unsettled(*vocab.metric(pred, caption)):
                heading = heading_of(pred, caption, source_id)
                unnamed.setdefault(heading["id"], heading)
        sentences = list(dict.fromkeys(p["context"] for p in doc["records"] if p["kind"] == "text" and p.get("context")))
        for heading in unnamed.values():
            heading["context"] = defining_text(heading, sentences)
        named = metrics(list(unnamed.values())) if unnamed else {}
    # The paper's own repository is read first: a value the paper prints again is written once,
    # from the repository file.
    origins = {f["path"]: f["origin"] for f in doc.get("files") or [] if f.get("origin")}
    in_repository: dict[tuple, list[Decimal]] = {}
    reused: set[str] = set()
    dropped: list[dict] = []
    # tables where the link stage found a record under a column label that is the record's name
    spelled: dict[str, str] = {}
    by_column = {table_key(p) for p in doc["records"] if (decided.get(p["pred_id"]) or {}).get("by") == "record"
                 and (column_system(p, decided[p["pred_id"]]) or None) in (p.get("column_labels") or [])}
    # row labels that stand under two or more groups of their table: parts of a system, not systems
    under: dict[tuple, set] = {}
    for p in doc["records"]:
        rows, own = p.get("row_labels") or [], (p.get("system") or "").strip()
        if own in rows:
            under.setdefault((table_key(p), own), set()).update(rows[:rows.index(own)])
    shared = {key for key, groups in under.items() if len(groups) > 1}
    for pred in sorted(doc["records"], key=lambda p: p.get("file") not in origins):
        counts["values"] += 1
        if spread_of(pred):
            counts["spread"] += 1  # an uncertainty of a neighbouring value, attached to it when that is written
            fate(pred, "spread")
            continue
        printed = pred["value"].strip()
        number, percent = numeric(printed)
        if number is None:
            counts["not_numeric"] += 1
            fate(pred, "not_numeric")
            continue
        if beside_the_paper(pred.get("file")):
            counts["beside_the_paper"] += 1
            fate(pred, "beside_the_paper")
            continue
        caption = pred.get("caption") or (captions(pred) if captions else "")
        metric, read_from, metric_label = vocab.metric(pred, caption)
        if told(pred) and pred["reading"]["concept"] in vocab.valid:
            # the table was read as a whole: the quantity is the one its reading named, under the
            # concept the reading gave it
            metric, read_from, metric_label = pred["reading"]["concept"], "reading", pred["metric"].strip()
        printed_metric = ""
        direction = None
        # A table read as a whole says which label is the subject: the rules that find the system's
        # label by position, column or vote are not asked, and the link's record is its parent.
        by_reading = bool(pred.get("reading")) and bool((pred.get("system") or "").strip())
        # ... unless another label of the value is the whole name of a record the link stage found
        # ("CNN" beside a subject read as "Independent test"): a known system named outright
        # outweighs where the reading placed the subject, and the label is found as for any value.
        found = decided.get(pred["pred_id"]) or {}
        overruled = by_reading and found.get("by") == "record" and bool(found.get("whole")) and spelling(found["system_label"]) != spelling(pred["system"])
        if overruled:
            by_reading = False
            counts["reading_subject_overruled"] += 1
        chosen = {} if by_reading else decided.get(pred["pred_id"]) or {}
        if chosen.get("by") == "position" and not (
                voted(pred, chosen, matches[pred["pred_id"]].get("system_name") or "", by_column)
                and numeric(chosen["system_label"])[0] is None and not vocab.heading(chosen["system_label"])):  # "1", "n"
            chosen = {**chosen, "system_label": None, "by": None}
        if read := "" if by_reading else read_column(pred, chosen, matches[pred["pred_id"]].get("system_name") or ""):
            chosen = {**chosen, "system_label": read, "by": "reading", "whole": True}
        elsewhere = "" if by_reading else read or column_system(pred, chosen, by_column, shared)
        in_column = elsewhere if elsewhere in (pred.get("column_labels") or []) else ""
        # with the system in the column, what the value measures is named by its other labels
        measured = [x for x in pred.get("column_labels") or [] if x != in_column] or pred.get("row_labels") or [""] if in_column else pred.get("column_labels") or [""]
        if unsettled(metric, read_from, metric_label):
            link = named.get(heading_of(pred, caption, source_id)["id"]) or {}
            if link.get("metric") in vocab.valid and link["metric"] not in (SOURCE_DEFINED, metric):
                metric, read_from = link["metric"], "link"
                # a data file's column header is given as the value's metric: not where it names the system
                metric_label = ((pred.get("metric") if pred.get("metric") != in_column else "") or measured[-1] or metric).strip()
                direction = link.get("direction") if link.get("direction") in ("higher", "lower") else None
                counts["metric_from_link"] += 1
        if not metric and (pred.get("reading") or {}).get("concept") in vocab.valid:
            # neither the rules nor the metric step named it: the reading's generic concept stands
            metric, read_from, metric_label = pred["reading"]["concept"], "reading", (pred.get("metric") or "").strip()
        if not metric:
            # A measure the vocabulary does not hold is kept under one concept with its printed name,
            # and listed as a request for a concept of its own.
            printed_metric = (pred.get("metric") or measured[-1] or "").strip()
            if not printed_metric or numeric(printed_metric)[0] is not None:
                counts["no_metric"] += 1
                fate(pred, "no_metric", metric_label=printed_metric)
                continue
            unknown_metrics[printed_metric] = unknown_metrics.get(printed_metric, 0) + 1
            metric, metric_label = SOURCE_DEFINED, printed_metric
            counts["source_defined"] += 1
        counts["metric_from_caption"] += read_from == "caption"
        label = chosen.get("system_label") or ""
        if (pred.get("system") or "").strip() and not NOT_A_SYSTEM.match(pred["system"].strip()) and not elsewhere and not overruled:
            label = ""  # the extractor read which label is the system; the link stage decides only where it did not
        label_from = "link"
        if label and label != metric_label and not vocab.heading(label):
            counts["system_label_from_link"] += 1
        else:
            label, label_from = system_label(pred, vocab, coded), "reading of the table" if pred.get("reading") else "first label"
            # The first label is where most tables name the system, but not all: a sheet that repeats
            # the data set in its first column and names the method in its second. Where the link stage
            # read the system's name and one of the value's own labels states it, that label is written.
            stated = read_label(pred, matches[pred["pred_id"]].get("system_name") or "")
            if stated and stated != label and not vocab.heading(stated) and not (pred.get("system") or "").strip():
                label, label_from = stated, "reading"
                counts["system_label_from_reading"] += 1
        read = label  # as printed, which is what the link stage's label is compared with
        # one spelling for a name the paper writes in several: the first one written
        label = bare_name(label)
        label = spelled.setdefault(spelling(label), label) if label else label
        if not label:
            # no label of the value names a system, but the link stage read one for it from the paper
            # ("RhoMax" in the caption of a table whose rows are splits)
            label = (matches[pred["pred_id"]].get("system_name") or "").strip()
            counts["system_label_from_name"] += bool(label)
            label_from = "name read by the link stage"
        chose = {"metric": metric, "metric_from": read_from, "metric_label": metric_label, "label": label,
                 "label_from": label_from}
        if not label:
            counts["no_system_label"] += 1
            fate(pred, "no_system_label", **chose)
            continue
        same = (re.sub(r"[\W_]+", "", label.casefold()), metric, re.sub(r"[\W_]+", "", printed_metric.casefold()))
        if pred.get("file") in origins:
            in_repository.setdefault(same, []).append(Decimal(number))
        elif any(rounds_to(n, number, percent) for n in in_repository.get(same, [])):
            counts["also_in_repository"] += 1
            fate(pred, "also_in_repository", **chose)
            continue
        loc = where(pred)
        match = matches[pred["pred_id"]]
        group = group_of(pred)

        parent = match.get("system")
        # A label the link stage took by table position is no evidence of how the record was found
        # (a system named in the table's caption): the link is kept under the label written.
        if chosen.get("system_label") and chosen["system_label"] not in (label, read) and chosen.get("by") != "position":
            parent_was, parent = parent, None  # the record was found through another label of the value, not the one written as the system
            counts["link_through_other_label"] += 1
            dropped.append({"extraction_id": pred["pred_id"], "written_label": label, "link_label": chosen["system_label"],
                            "system": parent_was, "by": chosen.get("by")})
        config_id = f"intake-{work}-config-{short(label.casefold())}"
        # A label is one configuration, unless the paper uses it for two things: "Random" is a baseline
        # in one table and a random initialisation of the paper's model in another. Values the link stage
        # put under another system than the label's first (or under none) get a configuration of their
        # own, so a new system made for the unlinked ones does not take the others from their record.
        if config_id in out and ([x["target_id"] for x in out[config_id]["links"]] or [None])[0] != (parent or None):
            config_id = f"intake-{work}-config-{short(label.casefold() + '|' + (parent or 'unlinked'))}"
            counts["label_under_two_systems"] += 1
        # An unlinked label the link stage read under two of the paper's systems ("- hit labels" under
        # "GLM-5.1" and under "Kimi-K2.6") is a configuration of each, and a request of each.
        read_as = "" if parent else (match.get("system_name") or "").strip()
        asked = label.casefold()
        # A value with no name read keeps the label's one configuration, as does a label never read under a name.
        if read_as and requests.get(asked, {}).get("named", "").casefold() not in ("", read_as.casefold()):
            asked = f"{asked}|{read_as.casefold()}"
            config_id = f"intake-{work}-config-{short(asked)}"
            counts["label_under_two_systems"] += asked not in requests
        put({"id": config_id, "kind": "configuration", "name": label[:500],
             "description": f"{label}; settings beyond the label are not extracted.",
             "status": "needs_review", "facets": {}, "source_ids": [source_id],
             "links": [{"relation": "configuration_of", "target_id": parent}] if parent else [],
             "attributes": {"configuration_type": "reported_configuration", "reported_name": label,
                            "source_locator": loc, "provenance_note": f"System label read from {loc}.",
                            "missing_metadata": {"checkpoint_revision": {"reason": "unextracted"},
                                                 "parameters": {"reason": "unextracted"}}, **stamp}})
        if not parent:
            # the label's request is what the judge is asked, whatever names the label was read under
            req = requests.setdefault(label.casefold(), {"name": label, "kind": "model or method",
                                                         "work_id": doc["work_id"], "where": [], "beside": []})
            if len(req["where"]) < 3 and loc not in req["where"]:
                req["where"].append(loc)
            for other in pred.get("labels") or []:
                if other and other != label and other not in req["beside"] and len(req["beside"]) < 6:
                    req["beside"].append(other)
            if asked != label.casefold():
                req = requests.setdefault(asked, {"name": label, "kind": "model or method", "work_id": doc["work_id"],
                                                  "where": [loc], "beside": [], "second": True})
            req["configuration"] = config_id
            # what the link stage read as the paper's name for the system ("ichorCNA" for a row "TF")
            req.setdefault("named", read_as)
            req.setdefault("quote", (match.get("system_quote") or "").strip())

        proto_id = f"intake-{work}-protocol-{short(group)}"
        subset_id = f"intake-{work}-subset-{short(group)}"
        # the evaluation as it is written without the paper's data list: one the store holds stays as it is
        held_before = f"intake-{work}-eval-{short(config_id, proto_id, match.get('dataset') or subset_id)}" in (reuse or {})
        on = (data(pred) if data and not held_before else None) or {}
        benchmark = match.get("benchmark") or on.get("benchmark")
        name = (pred.get("context") if pred["kind"] != "text" else None) or group.split("#", 1)[1]
        put({"id": proto_id, "kind": "protocol", "name": f"{name}"[:500],
             "description": f"Evaluation reported in {group.replace('#', ', ')}."[:180],
             "status": "needs_review", "facets": {}, "source_ids": [source_id],
             "links": [{"relation": "part_of", "target_id": benchmark}] if benchmark else [],
             "attributes": {"protocol": name[:500], "source_locator": loc,
                            "task_link_exemption": "Written from one extraction; not matched to a shared task.",
                            **stamp}})

        dataset = match.get("dataset")
        linked_dataset = bool(dataset)
        if on.get("data"):
            # The list's record outranks the free matcher's: the list is held by what the value's own
            # table says of its data, the free match by a word of one label. Where the two name
            # unrelated data the run counts it.
            counts["dataset_list_disagrees"] += bool(dataset) and dataset != on["data"] and dataset not in on.get("within", ())
            dataset = on["data"]
            counts["dataset_from_the_papers_list"] += 1
        # what the list printed of the data fills the comparison: the part as its split or subset, the version
        of_data = {"subset": on.get("subset"), "split": on.get("split"), "dataset_version": on.get("version")}
        of_data = {k: v for k, v in of_data.items() if v and dataset == on.get("data")}
        if not dataset:
            dataset = put({"id": subset_id, "kind": "dataset_subset",
                           "name": f"Data of {name}"[:500],
                           "description": f"Source-defined evaluation data for {name[:300].rstrip('.')}.",
                           "status": "needs_review", "facets": {}, "source_ids": [source_id],
                           "links": [{"relation": "used_in", "target_id": proto_id}],
                           "attributes": {"source_locator": loc, **stamp,
                                          "missing_metadata": {"split_manifest": {"reason": "unextracted"},
                                                               # asked of the paper's list of its data, which named none
                                                               **({"source_dataset": {"reason": "unreported"}} if data else {})}}})

        eval_id = f"intake-{work}-eval-{short(config_id, proto_id, dataset)}"
        if eval_id in (reuse or {}):
            eval_id = reuse[eval_id]
            reused.add(eval_id)
        else:
            put({"id": eval_id, "kind": "evaluation", "name": f"{label}: {name}"[:500],
                 "description": f"Evaluation of {label} under {name[:250].rstrip('.')}.",
                 "status": "needs_review", "facets": {}, "source_ids": [source_id],
                 "links": [{"relation": "assessment", "target_id": proto_id},
                           {"relation": "data", "target_id": dataset},
                           {"relation": "system", "target_id": config_id}],
                 "attributes": {"comparison": {"protocol_id": proto_id, **dict.fromkeys(UNREAD_COMPARISON),
                                               **of_data},
                                "origin": origin_of(pred, caption),
                                "protocol": name[:500], "source_locator": loc, **stamp,
                                "missing_metadata": {"budget": {"reason": "unreported"},
                                                     "checkpoint_revision": {"reason": "unextracted"},
                                                     "split_manifest": {"reason": "unextracted"}}}})

        # A label that is only the metric's name adds nothing; "AUROC (test)" stays, as it tells two results apart.
        bare = metric_label if printed_metric or metric_label.strip().casefold() in vocab.metrics else None
        qualifier = [x for x in pred.get("labels") or [] if x and x not in (label, bare)]
        if printed_metric:
            qualifier.insert(0, f"metric as printed: {printed_metric}")
        key = (eval_id, metric, "; ".join(qualifier)[:300])
        if key in seen and pred.get("address"):
            # Another cell of the table has the same labels (a label column the parser did not
            # read as one). They are different results, so the cell tells them apart.
            qualifier.insert(1 if printed_metric else 0, f"cell {pred['address']}")  # the printed metric name stays first
            key = (eval_id, metric, "; ".join(qualifier)[:300])
            counts["same_labels"] += 1
        if key in seen and pred.get("panel"):
            # The same labels in another panel of the figure (a score per model, once per data set):
            # different results, which the panel tells apart.
            qualifier.insert(1 if printed_metric else 0, f"panel {pred['panel']}")
            key = (eval_id, metric, "; ".join(qualifier)[:300])
            counts["same_labels_other_panel"] += 1
        if key in seen:
            # Two values the store could not tell apart: same evaluation, metric and qualifier. Where
            # the two values differ they are not one result read twice, and the fate says so.
            counts["duplicate"] += 1
            differs = seen[key] != str(pred.get("value") or "").strip()
            counts["duplicate_other_value"] += differs
            # the same value read a second time is recorded by the result that stands for it
            fate(pred, "duplicate", **chose, evaluation=eval_id, of="same evaluation, metric and qualifier",
                 **({"other_value": seen[key]} if differs else {"result": first[key]} if key in first else {}))
            continue
        seen[key] = str(pred.get("value") or "").strip()
        place = locate(pred)
        res_id = f"intake-{work}-result-{short(json.dumps(place, sort_keys=True, ensure_ascii=False), label.casefold(), metric)}"
        if pred.get("file") in origins:
            place["origin"] = origins[pred["file"]]  # the file at the pinned commit; not part of the id
        if pred.get("printed_at"):
            place["address"] = pred["printed_at"]  # the exact place in the archived file; not part of the id either
        if res_id in out:
            counts["duplicate"] += 1
            fate(pred, "duplicate", **chose, evaluation=eval_id, of=res_id, result=res_id)
            continue
        first[key] = res_id
        put({"id": res_id, "kind": "result", "name": f"{label}: {metric} on {name}"[:500],
             "description": f"Extracted value {printed} for {metric}.",
             "status": "needs_review", "facets": {}, "source_ids": [source_id],
             "links": [{"relation": "evaluation", "target_id": eval_id}],
             "attributes": {"printed_value": printed, "numeric_value": number, "metric": metric,
                            **({"metric_qualifier": "; ".join(qualifier)[:300]} if qualifier else {}),
                            "metric_direction": directed(
                                (printed_direction(printed_metric) if metric == SOURCE_DEFINED else direction)
                                or vocab.directions.get(metric, "unknown"), pred),
                            "unit": "percent" if percent else "unit-unreported",
                            "source_locator": loc, "locator": place, "extraction_id": pred["pred_id"], **stamp,
                            **({"uncertainty": {k: v for k, v in spread[pred["pred_id"]].items() if k != "_values"}}
                               if pred["pred_id"] in spread else {}),
                            "missing_metadata": {**({} if pred["pred_id"] in spread else {"uncertainty": {"reason": "unextracted"}}),
                                                 "eligible_count": {"reason": "unextracted"},
                                                 "scored_count": {"reason": "unextracted"}}}})
        counts["written"] += 1
        fate(pred, "written", **chose, result=res_id, evaluation=eval_id, system=parent or None)
        counts["with_uncertainty"] += pred["pred_id"] in spread
        for value in spread.get(pred["pred_id"], {}).get("_values", []):
            attached[value] = res_id
        counts["system_linked"] += bool(parent)
        counts["benchmark_linked"] += bool(benchmark)
        counts["dataset_linked"] += linked_dataset

    counts["evaluation_reused"] = len(reused)
    def create(name: str, kind: str, configs: list[str], note: str) -> None:
        system_id = f"intake-{work}-{kind}-{short(name.casefold())}"
        out[system_id] = {"id": system_id, "kind": kind, "name": name[:500],
                          "description": f"{name}, as named in {title or source_id}."[:1000],
                          "status": "needs_review", "facets": {}, "source_ids": [source_id], "links": [],
                          "attributes": {"reported_name": name, "source_locator": out[configs[0]]["attributes"]["source_locator"],
                                         "provenance_note": note, "missing_metadata": {"version": {"reason": "unextracted"}}, **stamp}}
        for config_id in configs:
            out[config_id]["links"] = [{"relation": "configuration_of", "target_id": system_id}]
        counts["system_created"] += 1

    first = [{k: v for k, v in r.items() if k != "second"} for r in requests.values() if not r.get("second")]
    kinds = systems(first, title) if systems and requests else {}
    for key, req in list(requests.items()):
        if kinds.get(req["name"]):
            create(req["name"], kinds[req["name"]], [req["configuration"]],
                   "Created from a result label judged to name a system; no record in the catalogue matched it.")
            del requests[key]
    # Second pass. A label not judged a system ("TF", "100M") may stand under a system the link stage
    # read from the paper ("ichorCNA", "GenomeOcean"): those names are judged, and one that names a
    # system becomes one record with every such label as its configuration. A label the judge refused
    # on its own ("RhoMax", the paper's own model) is asked again with the words the reader took it from.
    under: dict[str, dict] = {}
    for key, req in sorted(requests.items(), key=lambda kv: bool(kv[1].get("second"))):  # each label's first request first
        # the name read for a label, or the label itself when the reader gave the paper's words for it
        if req.get("named") and (req["named"].casefold() != req["name"].casefold() or req.get("quote")):
            group = under.setdefault(req["named"].casefold(), {"name": req["named"], "kind": "model or method",
                                                               "work_id": doc["work_id"], "where": [], "beside": [],
                                                               "read": req.get("quote") or "", "keys": []})
            group["keys"].append(key)
            group["where"] += [w for w in req["where"] if w not in group["where"]][:3 - len(group["where"])]
            group["beside"] += [x for x in [req["name"], *req["beside"]]
                                if x not in group["beside"] and x.casefold() != group["name"].casefold()][:6 - len(group["beside"])]
    asked = [{k: v for k, v in g.items() if k != "keys"} for g in under.values()]
    kinds = systems(asked, title) if systems and asked else {}
    for group in under.values():
        if kinds.get(group["name"]):
            create(group["name"], kinds[group["name"]], [requests[k]["configuration"] for k in group["keys"]],
                   "Created from the name the paper gives the system of these labels, judged to name a system; "
                   "no record in the catalogue matched it.")
            for k in group["keys"]:
                del requests[k]
    return {"work_id": doc["work_id"], "extractor_version": version, "counts": counts, "dropped_links": dropped,
            "fates": fates,
            "records": sorted(out.values(), key=lambda r: r["id"]),
            "uncertainty_of": attached,
            "entity_requests": sorted(({k: v for k, v in r.items() if k not in ("configuration", "beside", "named", "quote", "second")} for r in {r["name"].casefold(): r for r in reversed(list(requests.values()))}.values()),
                                      key=lambda r: r["name"].casefold()),
            "metric_requests": sorted(({"printed": k, "values": n} for k, n in unknown_metrics.items()),
                                      key=lambda r: -r["values"])}


def catalogue_and_matcher(name: str = "ranked"):
    import link_match
    import link_store
    from link_catalogue import Catalogue
    store = link_store.Store()
    catalogue = Catalogue(store, store.reach())
    catalogue.store = store
    catalogue.decide = link_match.decisions
    return catalogue, link_match.MATCHERS[name]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--extraction", type=Path, required=True)
    ap.add_argument("--source-id", required=True, help="the paper's source record, whose own records are hidden from the matcher")
    ap.add_argument("--title", default="")
    ap.add_argument("--matcher", default="ranked")
    ap.add_argument("--folder", type=Path, help="the paper's source folder, for table captions")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    catalogue, matcher = catalogue_and_matcher(args.matcher)
    result = build(json.loads(args.extraction.read_text()), args.source_id, args.title, catalogue, matcher, Vocab(),
                   Captions(args.folder) if args.folder else None, decide=getattr(catalogue, "decide", None))
    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "batch.jsonl").open("w") as fh:
        for rec in result["records"]:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    (args.out / "entity-requests.json").write_text(json.dumps(result["entity_requests"], indent=1, ensure_ascii=False) + "\n")
    (args.out / "receipt.json").write_text(json.dumps({k: result[k] for k in ("work_id", "extractor_version", "counts", "metric_requests")}, indent=1) + "\n")
    print(json.dumps(result["counts"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
