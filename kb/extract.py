"""Metric headings resolved against the metric vocabulary: the labels of a scheme, each metric's
direction, and the rules that turn a printed column heading into one metric.

The record writer (kb/intake/records.py) uses it. The rules mirror shared/omics/extract/labels.ts.
"""
from __future__ import annotations

import json
import re
from pathlib import Path


def normalise_label(text: str) -> str:
    t = re.sub(r"[\u2018\u2019\u201c\u201d'\"]", "", text)
    t = re.sub(r"[*\u2020\u2021\u00a7\u00b6]+", "", t)
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"^[\s.,:;]+|[\s.,:;]+$", "", t)
    return t.lower()


def _add_label(index: dict[str, list[str]], label: str, value: str) -> None:
    key = normalise_label(label)
    if not key:
        return
    held = index.setdefault(key, [])
    if value not in held:
        held.append(value)


def _unescape_turtle_str(raw: str) -> str:
    return (
        raw.replace('\\"', '"')
        .replace("\\n", "\n")
        .replace("\\t", "\t")
        .replace("\\\\", "\\")
    )


REPO_ROOT = Path(__file__).resolve().parents[1]


def _vocab_path(root: Path, scheme: str) -> Path:
    candidate = root / "data" / "vocab" / f"{scheme}.ttl"
    return candidate if candidate.is_file() else REPO_ROOT / "data" / "vocab" / f"{scheme}.ttl"


def load_scheme_labels(scheme: str, root: Path) -> dict[str, list[str]]:
    path = _vocab_path(root, scheme)
    index: dict[str, list[str]] = {}
    if not path.is_file():
        return index
    text = path.read_text("utf-8")
    current: str | None = None
    for line in text.splitlines():
        subj = re.match(r"^:([a-z0-9-]+)\s+a\s+skos:Concept", line)
        if subj:
            current = subj.group(1)
            continue
        if not line.strip():
            current = None
            continue
        if current is None:
            continue
        if "skos:prefLabel" in line or "skos:altLabel" in line:
            for lit in re.findall(r'"((?:[^"\\]|\\.)*)"(?:@[A-Za-z-]+)?', line):
                _add_label(index, _unescape_turtle_str(lit), current)
    return index


def load_metric_directions(root: Path) -> dict[str, str]:
    path = _vocab_path(root, "metric")
    directions: dict[str, str] = {}
    if not path.is_file():
        return directions
    current: str | None = None
    for line in path.read_text("utf-8").splitlines():
        subj = re.match(r"^:([a-z0-9-]+)\s+a\s+skos:Concept", line)
        if subj:
            current = subj.group(1)
            continue
        if not line.strip():
            current = None
            continue
        if current and "rb:defaultDirection" in line:
            m = re.search(r"/vocab/direction/([a-z0-9-]+)>", line)
            if m:
                directions[current] = m.group(1)
    return directions


COMPOUND_METRIC_PREFIX_STOPWORDS = frozenset(
    {
        "rank",
        "delta",
        "diff",
        "difference",
        "change",
        "rel",
        "relative",
        "pct",
        "percent",
        "std",
        "sd",
        "se",
        "sem",
        "var",
        "variance",
        "iqr",
        "min",
        "max",
        "ci",
        "p",
        "pval",
        "q",
        "qval",
        "fdr",
        "log",
        "abs",
        "adj",
        "adjusted",
        "weighted",
        "macro",
        "micro",
        "norm",
        "normalised",
        "normalized",
        "raw",
        "scaled",
        "unweighted",
    }
)


def lookup_metric_key(index: dict[str, list[str]], printed: str) -> tuple[str | None, int]:
    """Look up a metric label, resolving an exact concept ID when aliases collide."""
    norm = normalise_label(printed)
    if not norm:
        return None, 0
    held = index.get(norm, [])
    if len(held) == 1:
        return held[0], 1
    if len(held) > 1:
        exact_id = [cid for cid in held if cid == norm or cid.replace("-", " ") == norm]
        if len(exact_id) == 1:
            return exact_id[0], 1
        return None, len(held)
    return None, 0


_PERCENT_BRACKET_RE = re.compile(r"[\(\[]\s*%\s*[\)\]]\s*[*\u2020\u2021]*")
_RESOURCE_UNIT_BRACKET_RE = re.compile(
    r"(?:\[\s*%\s*\]|[\(\[]\s*(?:(?:gpu|cpu|tpu|wall[-\s]?clock|core)[-\s]+)?(?:ms|msecs?|milliseconds?|s|secs?|seconds?|min|mins?|minutes?|h|hrs?|hours?|d|days?|mb|mib|megabytes?|gb|gib|gigabytes?|watts?|w|usd|\$|(?:reads?|samples?|items?|seqs?|sequences?|designs?|clusters?)\s*(?:/|per)\s*(?:s(?:ec(?:onds?)?)?|(?:gpu|tpu)?[-\s]*hours?|h|hr|j|joule)|per\s+(?:s|sec|second|hour|(?:gpu|tpu)[-\s]*hour)|%)\s*[\)\]]\s*[*\u2020\u2021]*)",
    re.IGNORECASE,
)
_METRIC_GRANULARITY_SUFFIX_RE = re.compile(
    r",\s*(?:hit|sample|patient|site|residue|variant|gene|protein|read|cell)\s+level\s*$",
    re.IGNORECASE,
)
_ABBR_PROSE_NOTE_RE = re.compile(r"^([A-Z][A-Z0-9+-]{1,7})\s*\(([^()]+)\)\s*$")
_VARIANT_MODIFIER_WORDS = frozenset(
    {
        "macro",
        "micro",
        "weighted",
        "balanced",
        "adjusted",
        "normalized",
        "normalised",
        "mean",
        "median",
        "top",
    }
)
_METRIC_HEADING_RULES_PATH = REPO_ROOT / "shared" / "omics" / "extract" / "metric-heading-rules.json"
_METRIC_HEADING_RULES = json.loads(_METRIC_HEADING_RULES_PATH.read_text("utf-8"))
# Metrics that disambiguate bare "PCR" in a table as scIB batch PCR rather than diagnostic PCR.
SCIB_CONTEXT_METRICS = frozenset(_METRIC_HEADING_RULES["scib_context_metrics"])
# Bare headings that are ambiguous unless disambiguated by parent headers, sibling columns, or caption.
AMBIGUOUS_METRIC_HEADINGS = frozenset(_METRIC_HEADING_RULES["ambiguous_headings"])
# Metrics whose value is a quantity of time, memory, throughput, energy, power or money.
RESOURCE_METRICS = frozenset(_METRIC_HEADING_RULES["resource_metrics"])


def _has_scib_context(context_metrics: set[str] | frozenset[str] | None) -> bool:
    return bool(context_metrics and (SCIB_CONTEXT_METRICS & set(context_metrics)))


def resolve_metric_heading(
    index: dict[str, list[str]],
    printed: str,
    context_metrics: set[str] | frozenset[str] | None = None,
) -> tuple[str | None, int, str | None]:
    """Resolve a metric heading, `<DATASET>_<metric>`, unit-bracketed, or `<ABBR> (<note>)` heading."""
    dec, cnt = lookup_metric_key(index, printed)
    if dec is not None or cnt > 1:
        return dec, cnt, None
    if normalise_label(printed) in AMBIGUOUS_METRIC_HEADINGS:
        return None, 2, None
    if normalise_label(printed) == "pcr" and _has_scib_context(context_metrics):
        return "scib-pcr-batch", 1, None
    trimmed = printed.strip()
    if "_" in trimmed:
        prefix, rest = trimmed.split("_", 1)
        prefix = prefix.strip()
        rest = rest.strip()
        if (
            prefix
            and not re.search(r"\s", prefix)
            and prefix.lower() not in COMPOUND_METRIC_PREFIX_STOPWORDS
            and re.search(r"[A-Z0-9]", prefix)
            and len(rest) >= 2
            and not rest.isdigit()
        ):
            sub_dec, _ = lookup_metric_key(index, rest)
            if sub_dec is not None:
                return sub_dec, 1, prefix
    # A unit bracket is dropped from the heading only where what remains is a resource metric;
    # under any other metric `(S)`, `(W)` or `(min)` is a subset or aggregation mark.
    for bracket_re, resource_only in ((_PERCENT_BRACKET_RE, False), (_RESOURCE_UNIT_BRACKET_RE, True)):
        stripped_unit = re.sub(
            r"\s+",
            " ",
            _METRIC_GRANULARITY_SUFFIX_RE.sub("", bracket_re.sub(" ", trimmed)),
        ).strip()
        if stripped_unit and stripped_unit != trimmed:
            sub_dec, _ = lookup_metric_key(index, stripped_unit)
            if sub_dec is not None and (not resource_only or sub_dec in RESOURCE_METRICS):
                return sub_dec, 1, None
    abbr_m = _ABBR_PROSE_NOTE_RE.match(trimmed)
    if abbr_m:
        abbr = abbr_m.group(1)
        words = re.findall(r"[a-z]+", abbr_m.group(2).lower())
        if len(words) >= 4 and not any(w in _VARIANT_MODIFIER_WORDS for w in words):
            sub_dec, _ = lookup_metric_key(index, abbr)
            if sub_dec is not None:
                return sub_dec, 1, None
    return None, 0, None


