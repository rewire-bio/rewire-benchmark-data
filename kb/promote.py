"""Promote extracted table candidates from an ingest directory into catalogue records.

Usage:
    python3 kb/promote.py <ingest-dir> [--out <dir>] [--root <dir>] [--db <kb.sqlite>]
                          [--store-commit <sha>] [--label | --no-label] [--replies <json>]
                          [--no-audit] [--json]

Pipeline stages per table:
1. Two-pass deterministic shape classification from metric lookups, declared axis header
   words (`model`, `method`, `tool`, `approach`, `predictor`, `algorithm`, `classifier`,
   `system`, and plurals), and single-system cross-table caption mentions.
2. Deterministic exclusion of non-result cells (missing spans, non-numeric cells,
   unclassified interval cells, parameter/hyperparameter/dataset-size columns, delta/summary rows).
3. Study-scoped configurations (`configuration_id(source_key=study_key, system_name=label)`)
   with `links: []` (reused only within the same study with the same printed label). Exact or
   normalised store matches (`kb/duplicates.py` and `kb/search.py`) are recorded in `promote.json`
   with `applied: False`.
4. Protocol and dataset subset resolution per `(table, condition)` across all stub columns:
   high-confidence reader or cached caption/header-only label match (content-hashed without
   `store_commit`), else a new single-table protocol marked unlinked to any shared task.
5. Recognition of existing study results already in the store by hand (`already_in_store`)
   while keeping idempotent re-promotion byte-identical.
6. Pre-write validation (attribute registry, vocabularies, descriptions, C1/C2/C3, unique
   active `(evaluation, metric, condition)`, and `kb/audit.py` gates).
7. Deterministic `batch.jsonl` and `promote.json` receipt (`output_sha256` excludes machine
   environment metadata such as `python` and `store_commit`).
"""
from __future__ import annotations

import argparse
import collections
from decimal import Decimal, InvalidOperation
import gzip
import hashlib
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

KB_DIR = Path(__file__).resolve().parent
REPO_ROOT = KB_DIR.parent
if str(KB_DIR) not in sys.path:
    sys.path.insert(0, str(KB_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import audit as kb_audit  # noqa: E402
import duplicates as kb_duplicates  # noqa: E402
import extract as kb_extract  # noqa: E402
import grounding_rules as kb_grounding_rules  # noqa: E402
import identity as kb_identity  # noqa: E402
import migrate as kb_migrate  # noqa: E402
import queries as kb_queries  # noqa: E402
import search as kb_search  # noqa: E402
from agent import pdf_tables as agent_pdf_tables  # noqa: E402

SCHEMA_VERSION = "1"
KB_PROMOTE_VERSION = "1"
PROMPT_VERSION = "label.v1"
DEFAULT_LABEL_MODEL = "claude-haiku-4-5-20251001"
HIGH_CONFIDENCE_THRESHOLD = 0.85

ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DECIMAL_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")

# Single declared word list identifying a system axis on a table stub or group header.
SYSTEM_AXIS_WORDS = frozenset(
    {
        "model",
        "models",
        "method",
        "methods",
        "tool",
        "tools",
        "approach",
        "approaches",
        "predictor",
        "predictors",
        "algorithm",
        "algorithms",
        "classifier",
        "classifiers",
        "system",
        "systems",
    }
)

# Non-result labels detected deterministically before or after vocabulary lookup.
NON_RESULT_ROW_EXACT = frozenset(
    {
        "change",
        "delta",
        "diff",
        "difference",
        "improvement",
        "gain",
        "relative change",
        "percentage change",
        "% change",
        "p-value",
        "p value",
        "pval",
        "p-val",
        "q-value",
        "q value",
        "fdr",
        "std",
        "sd",
        "se",
        "sem",
        "iqr",
        "variance",
        "var",
        "total",
        "sum",
        "count",
        "n",
        "samples",
        "# samples",
        "sample size",
        "dataset size",
        "positives",
        "negatives",
        "positive",
        "negative",
        "train",
        "test",
        "validation",
        "val",
        "mean",
        "average",
        "avg",
        "median",
        "min",
        "max",
        "#",
    }
)

NON_RESULT_COL_EXACT = kb_extract.NON_RESULT_COL_EXACT

NON_RESULT_TABLE_CAPTION_RE = re.compile(
    r"\b(?:(?:dataset|cohort|sample|data|benchmark|tool|model|method|variant|gene|cell)\s+"
    r"(?:composition|statistics|summary|sizes?|splits?|counts?|breakdown)"
    r"|(?:composition|breakdown)\s+of\b"
    r"|(?:counts?|number)\s+(?:of|per|by)\s+"
    r"(?:samples|variants|genes|proteins|reads|sequences|records|datasets|tools|models|methods|positives|negatives)"
    r"|counts?\s+(?:per|by)\s+(?:tool|model|method|dataset|sample)"
    r"|hyperparameter(?:s|\s+settings?)?"
    r"|training\s+(?:details|hyperparameters|configuration|settings)"
    r"|model\s+(?:architecture|hyperparameters|parameters)"
    r"|summary\s+of\s+(?:the\s+)?datasets?)\b",
    re.IGNORECASE,
)

CAPTION_DIFF_OR_RANK_RE = re.compile(
    r"\b(?:difference\s+between|generalization\s+gap|performance\s+gap|drop\s+in|change\s+in|"
    r"relative\s+(?:change|difference|gain|drop)|rankings?\s+of)\b",
    re.IGNORECASE,
)

_DIFF_OR_DELTA_LABEL_RE = re.compile(
    r"^(?:drop(?:\s+in)?|delta|diff(?:erence)?|change|gain|gap|improvement)\b",
    re.IGNORECASE,
)

# Unit rules aligned with data/vocab/unit.ttl and scripts/omics/checks/unit_for_metric.ts (C1).
PROPORTION_METRICS = frozenset(
    {
        "accuracy",
        "precision",
        "recall",
        "f1-score",
        "macro-f1",
        "micro-f1",
        "weighted-f1",
        "balanced-accuracy",
        "specificity",
        "sensitivity",
        "positive-predictive-value",
        "negative-predictive-value",
        "true-positive-rate",
        "false-positive-rate",
        "true-negative-rate",
        "false-negative-rate",
        "auprc",
        "hit-rate",
        "top-1-accuracy",
        "top-5-accuracy",
        "top-10-accuracy",
        "hits-at-100",
    }
)
UNITLESS_METRICS_NO_PERCENT = frozenset(
    {
        "matthews-correlation-coefficient",
        "macro-mcc",
        "pearson-r-squared",
        "spearman-correlation",
        "absolute-spearman-correlation",
        "spearman-correlation-difference",
        "auroc",
        "auroc-difference",
        "auprc",
    }
)
UNITLESS_ONLY_METRICS = frozenset(
    {
        "auroc",
        "auroc-difference",
        "tm-score",
        "ndcg",
        "ndcg-at-10-percent",
        "adjusted-ndcg-at-100",
        "matthews-correlation-coefficient",
        "macro-mcc",
        "spearman-correlation",
        "absolute-spearman-correlation",
        "spearman-correlation-difference",
        "pearson-correlation",
        "pearson-r-squared",
        "cohens-d",
    }
)
COUNT_METRICS = frozenset(
    {
        "count",
        "edit-count",
        "true-positive-count",
        "false-positive-count",
        "true-negative-count",
        "false-negative-count",
    }
)
TIME_RESOURCE_UNITS = frozenset({"millisecond", "second", "minute", "hour", "day"})
MEMORY_RESOURCE_UNITS = frozenset({"megabyte", "gigabyte"})
RESOURCE_METRIC_ALLOWED_UNITS: dict[str, frozenset[str]] = {
    "runtime": TIME_RESOURCE_UNITS,
    "accelerator-time": TIME_RESOURCE_UNITS,
    "cpu-time": TIME_RESOURCE_UNITS,
    "review-time-per-case": TIME_RESOURCE_UNITS,
    "peak-memory": MEMORY_RESOURCE_UNITS,
    "mean-memory": MEMORY_RESOURCE_UNITS,
    "reference-storage-size": MEMORY_RESOURCE_UNITS,
    "data-io-volume": MEMORY_RESOURCE_UNITS,
    "inference-throughput": frozenset({"sample-per-second", "count-per-hour"}),
    "passing-design-clusters-per-accelerator-hour": frozenset({"count-per-hour"}),
    "energy-efficiency": frozenset({"sample-per-joule"}),
    "power-draw": frozenset({"watt"}),
    "compute-cost": frozenset({"us-dollar"}),
}
RESOURCE_METRICS = frozenset(RESOURCE_METRIC_ALLOWED_UNITS)

# "Variant", "backbone", "component", "module" and "loss" are ordinary words in genomics and protein
# structure (variant type, backbone RMSD, principal component, gene module, loss of function). The
# patterns below fire only where the text names a part of a model that is swapped or removed.
_MODEL_PART = (
    r"(?:attention|encoders?|decoders?|embeddings?|pre-?training|fine-?tuning|"
    r"loss(?:es)?(?!\s+of\b)|augmentations?|backbones?|dropout|regulari[sz]ation|"
    r"tokeni[sz]er|skip\s+connections?|residual\s+connections?|positional\s+encodings?|"
    r"distillation|initiali[sz]ation|recycling|ensembl(?:e|ing)|transformer|convolutions?)"
)
_SWAPPED_PART = r"(?:backbones?|feature\s+extractors?|encoders?|decoders?)"
# The whole header names the swapped or removed part.
VARIANT_AXIS_HEADER_RE = re.compile(
    r"^(?:"
    r"(?:(?:model|network|pre-?trained|sequence|structure|text|image|language)\s+)?"
    r"(?:backbones?|feature\s+extractors?|encoders?|decoders?|embeddings?|architectures?)"
    r"|ablations?|ablat(?:ion|ed)\s+\w+|removed\s+(?:components?|modules?)"
    r"|(?:model|network|architectur(?:e|al)|method)\s+(?:variants?|components?|modules?)"
    r"|loss\s+(?:functions?|terms?)|training\s+(?:loss(?:es)?|objectives?)"
    r"|(?:pre-?trained|base|language|foundation)\s+models?"
    r")$",
    re.IGNORECASE,
)
VARIANT_OR_ABLATION_LABEL_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])w/o(?![A-Za-z0-9])|\bablat(?:ion|ed|ing)\b"
    r"|\b(?:model|architectur(?:e|al))\s+variants?\b"
    rf"|(?:^[+-]|\b(?:without|no|minus|excluding|removing))\s+(?:\S+\s+){{0,3}}?{_MODEL_PART}\b"
    rf"|\b{_MODEL_PART}[-\s]+only$"
    r"|(?<!protein)(?<!peptide)(?<!chain)(?<!phosphate)(?<!dna)(?<!rna)"
    rf"\s+{_SWAPPED_PART}$)",
    re.IGNORECASE,
)
ABLATION_CAPTION_RE = re.compile(
    r"\b(?:ablat(?:ions?|ed|ing)|feature\s+extractors?|"
    r"(?:model|architectural)\s+variants?|"
    r"backbone\s+(?:models?|networks?|architectures?|encoders?|choices?|comparisons?|ablations?|variants?)|"
    r"(?:different|various|alternative|pre-?trained|model|network|encoder)\s+backbones?|"
    r"(?:choice|comparison)\s+of\s+(?:the\s+)?backbones?)\b",
    re.IGNORECASE,
)
DISALLOWED_DESC_PATTERNS = [
    re.compile(r"^named prediction model family\b", re.IGNORECASE),
    re.compile(r"\bidentity as reported\b", re.IGNORECASE),
    re.compile(r"\bsource-(?:reported|label(?:led)?) configuration\b", re.IGNORECASE),
    re.compile(r"\bcandidate catalogue entry\b", re.IGNORECASE),
    re.compile(
        r"\bas (?:run|evaluated|reported|scored|listed|used|printed|selected|submitted|implemented|benchmarked|quoted|trained and evaluated|evaluated and reported)\b.{0,60}?\b(?:in|on|by|to|for)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bquoted (?:in|from)\b", re.IGNORECASE),
    re.compile(r"\bnot a new(?:ly)?[- ](?:execution|executed)\b", re.IGNORECASE),
    re.compile(r"\b(?:in|from) the cited (?:study|comparison|benchmark|source|paper|evaluation)\b", re.IGNORECASE),
    re.compile(r"\(this (?:paper|source|study)\)|\bin this (?:paper|source)\b", re.IGNORECASE),
    re.compile(r"\bsource-reported\b", re.IGNORECASE),
    re.compile(r"\b(?:comparator reported by|evaluated by the [^.;]{1,60} authors\b|is the configuration evaluated in)", re.IGNORECASE),
    re.compile(r"\b(?:cited in the source as|the method record names)\b", re.IGNORECASE),
    re.compile(r"\([^()]*\b(?:Table|Tables|Fig\.|Figure|Supplementary|Section|Introduction|Appendix)\s*S?\d*[^()]*\)"),
    re.compile(r"\([^()]*\bet al\.?[^()]*\)"),
]


def js_dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def canonical_dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git_head_commit(root: Path) -> str:
    if not (root / ".git").exists():
        return "0" * 40
    res = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True)
    sha = res.stdout.strip()
    return sha if res.returncode == 0 and re.match(r"^[0-9a-f]{7,40}$", sha) else "0" * 40


def _load_valid_concepts(scheme: str) -> set[str]:
    path = REPO_ROOT / "data" / "vocab" / f"{scheme}.ttl"
    if not path.is_file():
        return set()
    return set(re.findall(r"^:([a-z0-9-]+)\s+a\s+skos:Concept", path.read_text("utf-8"), re.MULTILINE))


def _load_metric_vocab() -> tuple[dict[str, list[str]], dict[str, str]]:
    return kb_extract.load_scheme_labels("metric", REPO_ROOT), kb_extract.load_metric_directions(REPO_ROOT)


def _strip_footnote_marks(text: str) -> str:
    return re.sub(r"[*\u2020\u2021\u00a7\u00b6]+", "", text).strip()


def _normalise_key(text: str) -> str:
    return re.sub(r"\s+", " ", _strip_footnote_marks(text)).strip().casefold()


def _is_non_result_row(label: str) -> bool:
    norm = _normalise_key(label)
    if not norm:
        return False
    if norm in NON_RESULT_ROW_EXACT:
        return True
    if re.match(
        r"^(?:mean|average|avg|test(?:\s+set)?|validation(?:\s+set)?|val(?:\s+set)?|train(?:\s+set)?|change|delta|diff)\b(?:\s*\([^)]*\))?$",
        norm,
    ):
        return True
    sq = kb_search.squash(label)
    return sq in {"change", "pctchange", "relativechange", "pvalue", "samplesize", "datasetsize"}


def _generic_system_keys() -> frozenset[str]:
    """Normalised names in kb/curation/generic_architecture_names.txt excluded from system-hit counts."""
    keys: set[str] = set()
    path = kb_grounding_rules.GENERIC_ARCHITECTURES_PATH
    if path.is_file():
        for line in path.read_text("utf-8").splitlines():
            stripped = line.split("#", 1)[0].strip()
            if not stripped:
                continue
            keys.add(_normalise_key(stripped))
            n_tok = kb_grounding_rules._norm_model_tokens(stripped)
            if n_tok:
                keys.add(n_tok)
                keys.add("".join(n_tok.split()).replace(".", ""))
    keys.update(kb_grounding_rules.load_generic_architecture_names())
    return frozenset(k for k in keys if k)


def _caption_disambiguates_heading(caption: str, heading: str) -> str | None:
    """Resolve bare 'ASW' or 'Batch integration' when the table caption defines it explicitly."""
    if not caption or not heading:
        return None
    norm = kb_extract.normalise_label(heading)
    if norm == "asw":
        is_label = bool(
            re.search(
                r"\bASW\s*(?:\([^)]*(?:cell[- ]type|label)[^)]*\)|(?:denotes|means|refers\s+to|stands\s+for|is)\s+(?:the\s+)?(?:cell[- ]type|label)\s+(?:average\s+)?silhouette)"
                r"|\b(?:cell[- ]type|label)\s+(?:average\s+)?silhouette\s+(?:width\s+)?\(\s*ASW\s*\)",
                caption,
                re.IGNORECASE,
            )
        )
        is_batch = bool(
            re.search(
                r"\bASW\s*(?:\([^)]*\bbatch\b[^)]*\)|(?:denotes|means|refers\s+to|stands\s+for|is)\s+(?:the\s+)?batch\s+(?:average\s+)?silhouette)"
                r"|\bbatch\s+(?:average\s+)?silhouette\s+(?:width\s+)?\(\s*ASW\s*\)",
                caption,
                re.IGNORECASE,
            )
        )
        if is_label and not is_batch:
            return "scib-asw-label"
        if is_batch and not is_label:
            return "scib-asw-batch"
        return None
    if norm == "batch integration":
        is_asw_batch = bool(
            re.search(
                r"\bbatch\s+integration\s*(?:\([^)]*(?:batch\s+ASW|ASW_?label/batch|batch\s+silhouette)[^)]*\)|(?:denotes|means|refers\s+to|is)\s+(?:the\s+)?(?:batch\s+ASW|ASW_?label/batch|batch\s+silhouette))",
                caption,
                re.IGNORECASE,
            )
        )
        is_agg_batch = bool(
            re.search(
                r"\bbatch\s+integration\s*(?:\([^)]*(?:batch[- ]correction\s+score|mean\s+of|average\s+of)[^)]*\)|(?:denotes|means|refers\s+to|is)\s+(?:the\s+)?(?:scIB\s+batch[- ]correction\s+score|aggregate\s+batch\s+score|mean\s+of\s+[^.;]*batch))",
                caption,
                re.IGNORECASE,
            )
        )
        if is_asw_batch and not is_agg_batch:
            return "scib-asw-batch"
        if is_agg_batch and not is_asw_batch:
            return "scib-batch-correction-score"
        return None
    return None


def _is_non_result_col(label: str) -> bool:
    return kb_extract.is_non_result_col(label)


def _metric_hits_in_text(text: str, metric_labels: dict[str, list[str]]) -> list[tuple[str, str]]:
    """Find unambiguous exact multi-word or token metric mentions inside a caption without double-counting sub-spans."""
    if not text.strip():
        return []
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9_@+.-]*", text)
    hits: dict[str, str] = {}
    consumed: set[int] = set()
    for width in range(min(6, len(tokens)), 0, -1):
        for start in range(0, len(tokens) - width + 1):
            span = range(start, start + width)
            if any(idx in consumed for idx in span):
                continue
            phrase = " ".join(tokens[start : start + width])
            norm = kb_extract.normalise_label(phrase)
            if len(norm) < 2 or norm in ("in", "on", "of", "at", "by", "to", "or", "a"):
                continue
            dec = _lookup_metric(metric_labels, phrase)
            if dec:
                if dec not in hits:
                    hits[dec] = phrase
                consumed.update(span)
    return sorted(hits.items())


def _lookup_metric(
    metric_labels: dict[str, list[str]],
    label: str,
    *,
    context_metrics: set[str] | frozenset[str] | None = None,
) -> str | None:
    """Resolve a metric label unambiguously using the shared extractor vocabulary rule."""
    dec, _, _ = kb_extract.resolve_metric_heading(metric_labels, label, context_metrics=context_metrics)
    return dec


def _resolve_metric_levels(
    metric_labels: dict[str, list[str]],
    levels: list[str] | tuple[str, ...],
    *,
    context_metrics: set[str] | frozenset[str] | None = None,
    caption: str = "",
    valid_metrics: set[str] | frozenset[str] | None = None,
) -> tuple[str | None, str, int, str | None, bool]:
    """Resolve metric across heading levels with parent and caption disambiguation."""
    leaf = levels[0] if levels else ""
    ambig = False
    for idx_lvl, mlvl in enumerate(levels):
        dec, cnt, sub_cond = kb_extract.resolve_metric_heading(
            metric_labels, mlvl, context_metrics=context_metrics
        )
        if dec and (valid_metrics is None or dec in valid_metrics):
            return dec, mlvl, idx_lvl, sub_cond, False
        if cnt > 1:
            ambig = True
    parent_dis = kb_extract.disambiguate_heading_levels(levels)
    if parent_dis:
        p_printed, p_dec = parent_dis
        if valid_metrics is None or p_dec in valid_metrics:
            p_idx = list(levels).index(p_printed)
            return p_dec, p_printed, p_idx, None, False
    if caption:
        for idx_lvl, mlvl in enumerate(levels):
            cap_dec = _caption_disambiguates_heading(caption, mlvl)
            if cap_dec and (valid_metrics is None or cap_dec in valid_metrics):
                return cap_dec, mlvl, idx_lvl, None, False
    return None, leaf, 0, None, ambig


def _is_valid_span(span: Any) -> bool:
    if not isinstance(span, dict):
        return False
    lsha = span.get("layer_sha256")
    start = span.get("start")
    end = span.get("end")
    bstart = span.get("byte_start")
    bend = span.get("byte_end")
    exact = span.get("exact")
    if not isinstance(lsha, str) or not re.match(r"^[0-9a-f]{64}$", lsha):
        return False
    if not all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in (start, end, bstart, bend)):
        return False
    if end < start or bend < bstart or (bend - bstart) < (end - start):
        return False
    if not isinstance(exact, str) or not exact:
        return False
    return True


# Spelled-out unit words, read in any case.
_RESOURCE_UNIT_WORDS: dict[str, str] = {
    "msec": "millisecond",
    "msecs": "millisecond",
    "millisecond": "millisecond",
    "milliseconds": "millisecond",
    "sec": "second",
    "secs": "second",
    "second": "second",
    "seconds": "second",
    "mins": "minute",
    "minute": "minute",
    "minutes": "minute",
    "hr": "hour",
    "hrs": "hour",
    "hour": "hour",
    "hours": "hour",
    "day": "day",
    "days": "day",
    "megabyte": "megabyte",
    "megabytes": "megabyte",
    "mebibyte": "megabyte",
    "mebibytes": "megabyte",
    "gigabyte": "gigabyte",
    "gigabytes": "gigabyte",
    "gibibyte": "gigabyte",
    "gibibytes": "gigabyte",
    "watt": "watt",
    "watts": "watt",
    "usd": "us-dollar",
    "us$": "us-dollar",
    "dollar": "us-dollar",
    "dollars": "us-dollar",
    "us dollar": "us-dollar",
    "us dollars": "us-dollar",
}
# Unit symbols, read only in the case printed here: `S`, `H`, `D`, `MS`, `Mb` and `Gb` are other things
# (a subunit, a species initial, mass spectrometry, megabases). Bare `m` is left out: metres or minutes.
_RESOURCE_UNIT_SYMBOLS: dict[str, str] = {
    "ms": "millisecond",
    "s": "second",
    "min": "minute",
    "h": "hour",
    "d": "day",
    "MB": "megabyte",
    "MiB": "megabyte",
    "mb": "megabyte",
    "GB": "gigabyte",
    "GiB": "gigabyte",
    "gb": "gigabyte",
    "W": "watt",
    "$": "us-dollar",
}
# Symbols that are not also an English word or abbreviation (`min` is also minimum), so they can stand
# outside a bracket: after "in" in a caption, after a comma, bar or slash, or as a whole heading level.
_RESOURCE_UNIT_PROSE_SYMBOLS = frozenset({"ms", "MB", "MiB", "GB", "GiB"})
_UNSUPPORTED_RESOURCE_UNIT_TOKENS = frozenset(
    {
        "b",
        "byte",
        "bytes",
        "kb",
        "kib",
        "kilobyte",
        "kilobytes",
        "tb",
        "tib",
        "terabyte",
        "terabytes",
        "pb",
        "unitless",
        "dimensionless",
        "ratio",
        "%",
        "percent",
        "percentage",
        "count",
    }
)
_RESOURCE_DEVICE_PREFIX_RE = re.compile(
    r"^(?:(?:gpu|cpu|tpu|accelerator|device|wall[-\s]?clock|core|total|mean|peak)[-\s]+)+",
    re.IGNORECASE,
)
_RESOURCE_PER_SEC_RE = re.compile(
    r"^(?:(?:reads?|samples?|items?|seqs?|sequences?|cells?|tokens?|queries?|variants?|examples?|cases?)\s*(?:/|per)\s*(?:s|sec|secs|seconds?)|per\s+(?:s|sec|second)|s\s*(?:\^|\*\*)\s*-1)$",
    re.IGNORECASE,
)
_RESOURCE_PER_HOUR_RE = re.compile(
    r"^(?:(?:designs?|clusters?|passing\s+clusters?|distinct\s+passers?|samples?|items?|reads?|sequences?|queries?|cases?|count)?\s*(?:/|per)\s*(?:(?:gpu|tpu|accelerator)[-\s]*)?(?:h|hr|hrs|hour|hours)|(?:hour|hr)\s*(?:\^|\*\*)\s*-1)$",
    re.IGNORECASE,
)
_RESOURCE_ENERGY_RE = re.compile(
    r"^(?:samples?|tokens?|items?)\s*(?:/|per)\s*(?:j|joule|s\s*/\s*w|sec\s*/\s*w|second\s+per\s+watt)$",
    re.IGNORECASE,
)


def _map_resource_unit_token(
    raw_token: str,
    *,
    unit_labels: dict[str, list[str]],
    symbols: frozenset[str] | set[str] | None = None,
) -> tuple[str | None, str | None]:
    """Map printed unit text to a unit concept, or name it as a unit this store does not hold.

    `symbols` is the set of unit symbols the position allows; None allows all of them.
    """
    clean = _strip_footnote_marks(raw_token or "").strip("()[]{}.,:; \t\n")
    clean = re.sub(r"^\bin\s+", "", clean, flags=re.IGNORECASE).strip()
    clean = re.sub(r"^units?\s+(?:of|is|are)\s+", "", clean, flags=re.IGNORECASE).strip()
    if not clean:
        return None, None
    stripped_dev = _RESOURCE_DEVICE_PREFIX_RE.sub("", clean).strip()
    candidates = [clean] if stripped_dev == clean or not stripped_dev else [clean, stripped_dev]
    for cand in candidates:
        cand = re.sub(r"\s+", " ", cand).strip()
        low = cand.lower()
        if low in _RESOURCE_UNIT_WORDS:
            return _RESOURCE_UNIT_WORDS[low], None
        if cand in _RESOURCE_UNIT_SYMBOLS:
            if symbols is None or cand in symbols:
                return _RESOURCE_UNIT_SYMBOLS[cand], None
            continue
        if len(cand) == 1:
            continue
        if low in _UNSUPPORTED_RESOURCE_UNIT_TOKENS:
            return None, clean
        if _RESOURCE_PER_SEC_RE.match(cand):
            return "sample-per-second", None
        if _RESOURCE_PER_HOUR_RE.match(cand):
            return "count-per-hour", None
        if _RESOURCE_ENERGY_RE.match(cand):
            return "sample-per-joule", None
        # The vocabulary lookup ignores case, so it is kept to spelled-out labels.
        if len(re.findall(r"[a-z]", low)) >= 4:
            dec, _ = kb_extract.lookup(unit_labels, cand)
            if dec:
                return dec, None
    return None, None


def _extract_resource_unit_from_cell(
    printed_value: str,
    allowed_units: frozenset[str],
    unit_labels: dict[str, list[str]],
) -> tuple[str | None, str | None]:
    text = re.sub(r"\s+", " ", printed_value or "").strip()
    if not text:
        return None, None
    head = text.split("±")[0].strip()
    if "(" in head and not re.search(r"\)\s*$", head):
        head = head.split("(")[0].strip()
    for probe in (text, head):
        if not probe:
            continue
        if re.match(r"^\d+\s*h\s+\d+\s*m$", probe) and "minute" in allowed_units:
            return "minute", None
        if re.match(r"^\d+:\d{2}:\d{2}$", probe) and "second" in allowed_units:
            return "second", None
        if re.match(r"^\$\s*\d", probe):
            return ("us-dollar", None) if "us-dollar" in allowed_units else (None, "$")
        m_sfx = re.match(r"^[+-]?\d[\d,\s.]*(?:\.\d+)?\s*(.+?)\s*$", probe)
        if not m_sfx:
            continue
        sfx = _strip_footnote_marks(m_sfx.group(1)).strip("()[]{}.,:; ")
        if not sfx:
            continue
        if sfx == "%":
            return None, sfx
        mapped, unsupported = _map_resource_unit_token(sfx, unit_labels=unit_labels)
        if mapped:
            return (mapped, None) if mapped in allowed_units else (None, sfx)
        if unsupported:
            return None, unsupported
    return None, None


_UNIT_BRACKET_RE = re.compile(r"(?:\(([^()]{1,32})\)|\[([^\[\]]{1,32})\])")
_UNIT_AFTER_IN_RE = re.compile(r"\bin\s+(?:units?\s+of\s+)?((?:[A-Za-z$][A-Za-z$/-]*\s*){1,4})", re.IGNORECASE)
_UNIT_PHRASE_LINK = (
    r"\s+(?:(?:is|are|was|were)\s+)?(?:(?:reported|measured|expressed|given|shown|stated)\s+)?"
)


def _unit_from_bracket(
    match: re.Match[str],
    text: str,
    *,
    unit_labels: dict[str, list[str]],
) -> tuple[str | None, str | None]:
    """Read a unit from a bracket. A one-letter bracket glued to a word, as in `model(s)`, is a plural."""
    inside = (match.group(1) if match.group(1) is not None else match.group(2) or "").strip()
    glued = match.start() > 0 and not text[match.start() - 1].isspace()
    if glued and len(inside) == 1:
        return None, None
    return _map_resource_unit_token(inside, unit_labels=unit_labels)


def _unit_after_in(
    words: str,
    *,
    unit_labels: dict[str, list[str]],
    symbols: frozenset[str] | set[str],
    whole: bool,
) -> tuple[str | None, str | None]:
    """Read a unit from the words after "in": all of them when `whole`, otherwise the longest leading run."""
    parts = words.split()
    widths = [len(parts)] if whole else range(len(parts), 0, -1)
    for width in widths:
        mapped, bad = _map_resource_unit_token(" ".join(parts[:width]), unit_labels=unit_labels, symbols=symbols)
        if mapped or bad:
            return mapped, bad
    return None, None


_MULTI_LETTER_UNIT_SYMBOLS = frozenset(s for s in _RESOURCE_UNIT_SYMBOLS if len(s) > 1)
# As a whole heading level these read as an ordinal or a time point, not as a unit.
_SINGULAR_UNIT_WORDS = frozenset({"second", "minute", "hour", "day", "watt", "dollar"})


def _heading_unit_mentions(
    heading: str,
    *,
    unit_labels: dict[str, list[str]],
) -> list[tuple[str | None, str]]:
    """Units a column heading states about itself: in a bracket, or at its end after "in", a comma, a slash or a bar.

    `min` is read in a bracket or after a closing "in" only.

    Each mention is the unit concept (None where the text is a unit this store does not hold) and the text printed.
    """
    clean = _strip_footnote_marks(heading or "").strip()
    found: list[tuple[str | None, str | None, str]] = []
    for m in _UNIT_BRACKET_RE.finditer(clean):
        found.append((*_unit_from_bracket(m, clean, unit_labels=unit_labels), m.group(0).strip("()[] ")))
    tail = _UNIT_BRACKET_RE.sub(" ", clean).strip()
    for m in _UNIT_AFTER_IN_RE.finditer(tail):
        if m.end() == len(tail):
            found.append(
                (
                    *_unit_after_in(
                        m.group(1), unit_labels=unit_labels, symbols=_MULTI_LETTER_UNIT_SYMBOLS, whole=True
                    ),
                    m.group(1).strip(),
                )
            )
    m_sep = re.search(r"(?:,|\||\s/)\s*([A-Za-z$%][A-Za-z$%/ -]{0,23})$", tail)
    m_rate = None if m_sep else re.search(r"\b([A-Za-z]+\s*/\s*[A-Za-z-]+)$", tail)
    if m_sep:
        found.append(
            (
                *_map_resource_unit_token(
                    m_sep.group(1), unit_labels=unit_labels, symbols=_RESOURCE_UNIT_PROSE_SYMBOLS
                ),
                m_sep.group(1).strip(),
            )
        )
    elif m_rate:
        found.append(
            (
                *_map_resource_unit_token(m_rate.group(1), unit_labels=unit_labels, symbols=frozenset()),
                m_rate.group(1).strip(),
            )
        )
    return [(unit, raw) for unit, bad, raw in found if unit or bad]


def _level_is_unit(level: str, *, unit_labels: dict[str, list[str]]) -> tuple[str | None, str] | None:
    """A heading level that is nothing but a unit, such as `seconds`, `(s)` or `in GB`."""
    clean = _strip_footnote_marks(level or "").strip()
    m = _UNIT_BRACKET_RE.fullmatch(clean)
    if m:
        unit, bad = _unit_from_bracket(m, clean, unit_labels=unit_labels)
    elif clean.lower() in _SINGULAR_UNIT_WORDS:
        return None
    else:
        unit, bad = _map_resource_unit_token(
            clean, unit_labels=unit_labels, symbols=_RESOURCE_UNIT_PROSE_SYMBOLS
        )
    return (unit, clean.strip("()[] ")) if unit or bad else None


def _heading_phrase(heading: str) -> str:
    """The words of a metric heading without its own unit bracket, for finding the metric in a caption."""
    core = _UNIT_BRACKET_RE.sub(" ", _strip_footnote_marks(heading or ""))
    return re.sub(r"\s+", " ", core).strip(" ,;:/|").lower()


def _caption_unit_mentions(
    caption: str,
    metric_heading: str,
    *,
    unit_labels: dict[str, list[str]],
) -> list[str]:
    """Units a caption states directly after the metric phrase: `Runtime (s)`, `runtime reported in seconds`.

    A unit anywhere else in a caption is about something else (a species, a card's memory, a
    plural), so it is not read.
    """
    phrase = _heading_phrase(metric_heading)
    clean = re.sub(r"\s+", " ", _strip_footnote_marks(caption or "")).strip()
    if len(phrase) < 3 or not clean:
        return []
    found: list[str] = []
    for hm in re.finditer(rf"(?<![A-Za-z0-9]){re.escape(phrase)}(?:e?s)?(?![A-Za-z0-9])", clean, re.IGNORECASE):
        rest = clean[hm.end():]
        m_br = _UNIT_BRACKET_RE.match(clean, hm.end() + len(rest) - len(rest.lstrip()))
        if m_br:
            mapped, _ = _unit_from_bracket(m_br, clean, unit_labels=unit_labels)
            if mapped:
                found.append(mapped)
            continue
        m_in = re.match(_UNIT_PHRASE_LINK + _UNIT_AFTER_IN_RE.pattern, rest, re.IGNORECASE)
        if m_in:
            mapped, _ = _unit_after_in(
                m_in.group(1), unit_labels=unit_labels, symbols=_RESOURCE_UNIT_PROSE_SYMBOLS, whole=False
            )
            if mapped:
                found.append(mapped)
    return found


def _extract_resource_unit_from_context(
    *,
    metric_heading: str,
    header_levels: list[str] | tuple[str, ...],
    caption: str,
    allowed_units: frozenset[str],
    unit_labels: dict[str, list[str]],
) -> tuple[str | None, str | None, bool]:
    """The unit stated by the metric's heading or the column's own leaf heading, else by a heading
    level that is only a unit, else by the caption.

    Returns the unit, a printed unit this metric cannot take, and whether two units compete.
    """
    head = (metric_heading or "").strip()
    leaf = (header_levels[0] or "").strip() if header_levels else ""
    mentions = _heading_unit_mentions(head, unit_labels=unit_labels)
    if leaf and leaf != head:
        mentions.extend(_heading_unit_mentions(leaf, unit_labels=unit_labels))
    for h in header_levels:
        hs = (h or "").strip()
        level_unit = _level_is_unit(hs, unit_labels=unit_labels) if hs and hs != head else None
        if level_unit and level_unit not in mentions:
            mentions.append(level_unit)
    hdr_units = list(dict.fromkeys(u for u, _ in mentions if u in allowed_units))
    if len(hdr_units) == 1:
        return hdr_units[0], None, False
    if len(hdr_units) > 1:
        return None, None, True
    if mentions:
        return None, mentions[0][1], False

    cap_units = list(
        dict.fromkeys(
            u for u in _caption_unit_mentions(caption, head, unit_labels=unit_labels) if u in allowed_units
        )
    )
    if len(cap_units) == 1:
        return cap_units[0], None, False
    if len(cap_units) > 1:
        return None, None, True
    return None, None, False


_CAPTION_BRACKET_RE = re.compile(r"\(([^()]{1,24})\)|\[([^\[\]]{1,24})\]")
_CAPTION_IN_PERCENT_RE = re.compile(r"\bin\s+(?:percent\b|%(?![A-Za-z]))", re.IGNORECASE)
_CAPTION_PERCENT_INNER_RE = re.compile(r"^(?:in\s+)?(?:%|percent|pct|percentage)$", re.IGNORECASE)
_HEADER_PERCENT_RE = re.compile(r"^\s*%\s+[^\W\d_]|[\(\[]\s*%\s*[\)\]]|\bin\s*%(?![A-Za-z])|%\s*[\)\]]")
_EXPLICIT_HEADER_PERCENT_RE = re.compile(r"[\(\[]\s*%\s*[\)\]]|\bin\s*%(?![A-Za-z])|%\s*[\)\]]")


def _caption_unit_markers(caption: str, unit_labels: dict[str, list[str]]) -> list[tuple[int, int, str]]:
    """Collect explicit unit markers in a caption or heading span along with their resolved unit ID."""
    markers: list[tuple[int, int, str]] = []
    bracket_spans: list[tuple[int, int]] = []
    for m in _CAPTION_BRACKET_RE.finditer(caption):
        inner = (m.group(1) or m.group(2) or "").strip()
        if not inner:
            continue
        unit_id: str | None = None
        if _CAPTION_PERCENT_INNER_RE.match(inner):
            unit_id = "percent"
        else:
            dec, _ = kb_extract.lookup(unit_labels, inner)
            if dec:
                unit_id = dec
            elif re.match(r"^(?:reads?|samples?)\s*/\s*s(?:ec)?$", inner, re.I):
                unit_id = "sample-per-second"
        if unit_id:
            markers.append((m.start(), m.end(), unit_id))
            bracket_spans.append((m.start(), m.end()))
    for m in _CAPTION_IN_PERCENT_RE.finditer(caption):
        if any(s <= m.start() and m.end() <= e for s, e in bracket_spans):
            continue
        markers.append((m.start(), m.end(), "percent"))
    markers.sort()
    return markers


def _header_has_non_percent_unit(
    column_headers: list[str] | tuple[str, ...],
    unit_labels: dict[str, list[str]],
) -> bool:
    for hdr in column_headers:
        text = hdr.strip()
        if not text or _HEADER_PERCENT_RE.search(text):
            continue
        for _, _, unit_id in _caption_unit_markers(text, unit_labels):
            if unit_id != "percent":
                return True
    return False


def _caption_percent_applies(
    caption: str,
    metric_key: str,
    metric_phrase: str | None,
    metric_labels: dict[str, list[str]],
    unit_labels: dict[str, list[str]],
    column_headers: list[str] | tuple[str, ...] = (),
) -> bool:
    """Return True only when one caption % marker is attached directly to metric_key with no other % in its clause."""
    if not caption.strip() or _header_has_non_percent_unit(column_headers, unit_labels):
        return False
    markers = _caption_unit_markers(caption, unit_labels)
    if len(markers) != 1 or markers[0][2] != "percent":
        return False
    m_start, m_end, _ = markers[0]

    phrases: list[str] = []
    if metric_phrase and metric_phrase.rstrip(".,:; "):
        phrases.append(metric_phrase.rstrip(".,:; "))
    for k, ph in _metric_hits_in_text(caption, metric_labels):
        clean_ph = ph.rstrip(".,:; ")
        if k == metric_key and clean_ph and clean_ph not in phrases:
            phrases.append(clean_ph)
    if not phrases:
        return False

    attached_span: tuple[int, int] | None = None
    for ph in phrases:
        pat = re.compile(
            r"(?<!\w)"
            + re.escape(ph)
            + r"(?:\s*\(\s*(?:in\s+)?(?:%|percent|pct|percentage)\s*\)"
            + r"|\s*\[\s*(?:in\s+)?(?:%|percent|pct|percentage)\s*\]"
            + r"|\s+in\s+(?:percent\b|%(?![A-Za-z])))",
            re.IGNORECASE,
        )
        for m in pat.finditer(caption):
            if m.start() < m_start < m.end() == m_end:
                attached_span = (m.start(), m.end())
                break
        if attached_span is not None:
            break
    if attached_span is None:
        return False

    clause_start = 0
    for sep in re.finditer(r"[.;]\s+", caption):
        if sep.end() <= attached_span[0]:
            clause_start = sep.end()
        elif sep.start() >= attached_span[1]:
            clause = caption[clause_start : sep.start()]
            break
    else:
        clause = caption[clause_start:]

    stripped_clause = clause[: m_start - clause_start] + clause[m_end - clause_start :]
    return not re.search(r"%(?![A-Za-z])", stripped_clause)


def _unit_for_cell(
    *,
    metric_key: str,
    numeric_value: str,
    printed_value: str,
    metric_heading: str,
    decided_unit: str | None,
    unit_labels: dict[str, list[str]],
    valid_units: set[str],
    header_levels: list[str] | tuple[str, ...] = (),
    caption: str = "",
    metric_labels: dict[str, list[str]] | None = None,
    caption_metric_phrase: str | None = None,
    column_headers: list[str] | tuple[str, ...] = (),
    is_caption_metric: bool = False,
    is_metric_header: bool = False,
) -> tuple[str | None, str | None]:
    val = float(numeric_value)
    if metric_key in RESOURCE_METRICS:
        allowed_units = RESOURCE_METRIC_ALLOWED_UNITS[metric_key]
        cell_unit, cell_bad = _extract_resource_unit_from_cell(printed_value, allowed_units, unit_labels)
        if cell_unit and cell_unit in valid_units:
            return cell_unit, None
        res_heading = (caption_metric_phrase or metric_key) if is_caption_metric else metric_heading
        res_caption = caption or (metric_heading if is_caption_metric else "")
        ctx_unit, ctx_bad, ctx_ambig = _extract_resource_unit_from_context(
            metric_heading=res_heading,
            header_levels=header_levels,
            caption=res_caption,
            allowed_units=allowed_units,
            unit_labels=unit_labels,
        )
        # The extractor's own unit decision looks a heading bracket up without regard to case, so
        # it is used only to name a unit the metric cannot take, never to supply one.
        if ctx_unit and ctx_unit in valid_units:
            return ctx_unit, None
        if decided_unit and decided_unit not in allowed_units:
            return None, f"unsupported_resource_unit:{metric_key}:{decided_unit}"
        if ctx_ambig:
            return None, f"ambiguous_resource_unit:{metric_key}"
        bad_tok = cell_bad or ctx_bad
        if bad_tok:
            return None, f"unsupported_resource_unit:{metric_key}:{bad_tok}"
        return None, f"missing_resource_unit:{metric_key}"

    if (
        kb_extract.read_cell_value(printed_value) is None
        and kb_extract.read_cell_value(printed_value, resource_units=True) is not None
    ):
        return None, f"unit_suffix_under_non_resource_metric:{metric_key}"

    # Infer unit if explicit marker is valid, enforcing unit.ttl scope notes (C1).
    cand_unit = decided_unit
    if cand_unit is None:
        if "%" in printed_value:
            cand_unit = "percent"
        else:
            ml = metric_labels if metric_labels is not None else _load_metric_vocab()[0]
            if is_caption_metric:
                has_explicit_pct = any(
                    _EXPLICIT_HEADER_PERCENT_RE.search(h)
                    or any(u == "percent" for _, _, u in _caption_unit_markers(h, unit_labels))
                    for h in header_levels
                )
                if has_explicit_pct:
                    cand_unit = "percent"
                treat_as_header = False
            elif is_metric_header:
                treat_as_header = True
            else:
                hdr_dec, _, _ = kb_extract.resolve_metric_heading(ml, metric_heading)
                treat_as_header = bool(hdr_dec is not None or re.match(r"^\s*%\s+[^\W\d_]", metric_heading))

            if treat_as_header:
                if _HEADER_PERCENT_RE.search(metric_heading):
                    cand_unit = "percent"
                elif len(_caption_unit_markers(metric_heading, unit_labels)) <= 1:
                    par = kb_extract.trailing_parenthetical(metric_heading)
                    if par:
                        dec, _ = kb_extract.lookup(unit_labels, par)
                        if dec:
                            cand_unit = dec
                        elif re.match(r"^(?:reads?|samples?)\s*/\s*s(?:ec)?$", par.strip(), re.I):
                            cand_unit = "sample-per-second"
            elif _caption_percent_applies(
                metric_heading,
                metric_key,
                caption_metric_phrase,
                ml,
                unit_labels,
                column_headers,
            ):
                cand_unit = "percent"

            if cand_unit is None and "\u00c5" in printed_value:
                cand_unit = "angstrom"

    if metric_key in UNITLESS_METRICS_NO_PERCENT and cand_unit == "percent":
        return "unitless", "printed x100"

    if cand_unit and cand_unit in valid_units:
        if cand_unit == "fraction" and (metric_key in UNITLESS_ONLY_METRICS or val > 1.0 or val < 0.0):
            return "unitless", None
        return cand_unit, None

    if metric_key in UNITLESS_ONLY_METRICS:
        return "unitless", None
    if metric_key in COUNT_METRICS:
        return "count", None
    if metric_key in PROPORTION_METRICS:
        if 0.0 <= val <= 1.0:
            return "fraction", None
        if 1.0 < val <= 100.0 and "%" in printed_value:
            return "percent", None
        return "unitless", None
    return "unitless", None


def _decimal_key(value: str | None) -> Decimal | None:
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s or not DECIMAL_RE.match(s):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _parse_ci_spread(body: str, printed: str) -> dict[str, Any] | None:
    ci_re = re.match(
        r"^(?:(\d+(?:\.\d+)?)\s*%\s*)?(?:(confidence|credible)\s+interval|ci|cri)\b[:\s-]*(.+)$",
        body,
        re.IGNORECASE,
    )
    if not ci_re:
        return None
    bounds = kb_extract._split_bounds(ci_re.group(3).strip())
    if not bounds:
        return None
    lo = kb_extract._number_from(re.sub(r"%\s*$", "", bounds[0]).strip())
    hi = kb_extract._number_from(re.sub(r"%\s*$", "", bounds[1]).strip())
    if lo is None or hi is None or not DECIMAL_RE.match(lo) or not DECIMAL_RE.match(hi):
        return None
    utype = "credible_interval" if (ci_re.group(2) or "").lower() == "credible" else "confidence_interval"
    out: dict[str, Any] = {
        "type": utype,
        "lower": lo,
        "upper": hi,
        "printed": printed,
    }
    if ci_re.group(1):
        try:
            lvl = float(ci_re.group(1)) / 100.0
            if 0.0 < lvl < 1.0:
                out["level"] = lvl
        except ValueError:
            pass
    return out


def _has_unlabelled_interval_bounds(body: str) -> bool:
    bounds = kb_extract._split_bounds(body.strip())
    if not bounds:
        return False
    lo = kb_extract._number_from(re.sub(r"%\s*$", "", bounds[0]).strip())
    hi = kb_extract._number_from(re.sub(r"%\s*$", "", bounds[1]).strip())
    return bool(lo is not None and hi is not None and DECIMAL_RE.match(lo) and DECIMAL_RE.match(hi))


def _parse_uncertainty(
    spread: str | None,
    printed_value: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
    """Parse cell uncertainty or return an explicit refusal reason when an interval cannot be verified."""
    if not spread:
        pv = re.sub(r"\s+", " ", (printed_value or "")).strip()
        tail_m = re.match(r"^(.+?)\s*(?:\(([^()]+)\)|\{([^{}]+)\}|\[([^\[\]]+)\])\s*%?$", pv)
        if tail_m:
            body = (tail_m.group(2) or tail_m.group(3) or tail_m.group(4) or "").strip()
            ci_obj = _parse_ci_spread(body, body)
            if ci_obj is not None:
                return ci_obj, None, None
            if _has_unlabelled_interval_bounds(body):
                return None, None, f"unclassified_interval:{pv}"
        return None, {"uncertainty": {"reason": "unextracted"}}, None

    cleaned = re.sub(r"[\u2212\u2010-\u2015]", "-", re.sub(r"\s+", " ", spread)).strip()
    if DECIMAL_RE.match(cleaned) and not cleaned.startswith("-"):
        return {"type": "unresolved_spread", "value": cleaned.lstrip("+")}, None, None
    pct_dec = re.match(r"^([+]?\d+(?:\.\d+)?)\s*%$", cleaned)
    if pct_dec:
        return {"type": "unresolved_spread", "value": pct_dec.group(1).lstrip("+"), "printed": spread}, None, None
    ci_obj = _parse_ci_spread(cleaned, spread)
    if ci_obj is not None:
        return ci_obj, None, None
    if _has_unlabelled_interval_bounds(cleaned):
        return None, None, f"unclassified_interval:{spread}"
    return None, None, f"unparsed_uncertainty:{spread}"


def _header_has_system_axis_word(text: str) -> bool:
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    return any(tok in SYSTEM_AXIS_WORDS for tok in tokens)


def _is_diff_or_delta_label(label: str) -> bool:
    norm = _normalise_key(label)
    return bool(norm and _DIFF_OR_DELTA_LABEL_RE.match(norm))


def _condition_axis_conflict_detail(
    *,
    axis_name: str,
    cap_system: str,
    axis_labels: list[str],
    axis_headers: list[str],
    caption: str,
    paper_system_labels: list[str] | set[str],
    known_norm: frozenset[str] | set[str],
) -> str | None:
    """Detect when rows/columns labeled under one caption system actually compare systems, backbones, or ablations."""
    paper_hits = _labels_that_are_systems(axis_labels, paper_system_labels)
    if paper_hits:
        plural = "row label(s)" if axis_name == "row" else "column header(s)"
        return f"and {plural} {paper_hits[:5]!r} are themselves systems of this paper"
    system_hits = _labels_that_are_systems(axis_labels, known_norm, prenormalised=True)
    if system_hits:
        return f"and {axis_name} label(s) {system_hits[:5]!r} are known systems"
    cap_sys_re = re.escape(cap_system.strip())
    cap_variant_hdr = re.compile(rf"^(?:{cap_sys_re}\s+variants?|variants?\s+of\s+{cap_sys_re})$", re.IGNORECASE)
    variant_hdrs = [
        h
        for h in axis_headers
        if h
        and (
            VARIANT_AXIS_HEADER_RE.match(_collapse_ws(_strip_footnote_marks(h)))
            or cap_variant_hdr.match(_collapse_ws(_strip_footnote_marks(h)))
        )
    ]
    if variant_hdrs:
        return f"and {axis_name} header {variant_hdrs!r} names a variant, backbone, or ablation axis"
    cap_sys_pat = re.compile(rf"^{cap_sys_re}(?:\s*[-+/(]|\s+\S)", re.IGNORECASE)
    variant_lbls = [
        lbl
        for lbl in _non_numeric_stub_labels(axis_labels)
        if VARIANT_OR_ABLATION_LABEL_RE.search(lbl) or cap_sys_pat.match(lbl)
    ]
    if variant_lbls:
        return f"and {axis_name} label(s) {variant_lbls[:5]!r} name variants, backbones, or ablations"
    if ABLATION_CAPTION_RE.search(caption or ""):
        return "and the caption describes an ablation, backbone, or variant comparison"
    return None


def _labels_that_are_systems(
    labels: list[str],
    paper_system_labels,
    *,
    prenormalised: bool = False,
) -> list[str]:
    """Labels on an axis that are themselves systems of this paper (rows of another table's system axis).

    When the caption names one system and the rows are to be read as its conditions, a row that is
    itself a system means the table compares systems: its numbers belong to the rows, not to the
    system in the caption. Such a table is refused rather than read as conditions.
    """
    if prenormalised and isinstance(paper_system_labels, (set, frozenset)):
        known = paper_system_labels
    else:
        known = {_normalise_key(_strip_footnote_marks(lbl)) for lbl in paper_system_labels if lbl and lbl.strip()}
    seen: set[str] = set()
    hits: list[str] = []
    for lbl in labels:
        clean = _strip_footnote_marks(lbl)
        k = _normalise_key(clean)
        if not k or k in seen:
            continue
        if k in known:
            seen.add(k)
            hits.append(lbl)
    return hits


def _non_numeric_stub_labels(labels: list[str]) -> list[str]:
    """Return distinct non-empty, non-numeric, non-result stub labels."""
    seen: set[str] = set()
    out: list[str] = []
    for lbl in labels:
        clean = _strip_footnote_marks(lbl).strip()
        k = _normalise_key(clean)
        if not k or k in seen or _is_non_result_row(clean) or _is_non_result_col(clean):
            continue
        if re.fullmatch(r"[-+]?\d+(?:\.\d+)?%?", clean):
            continue
        seen.add(k)
        out.append(clean)
    return out


def _match_caption_systems(caption: str, candidates: list[str]) -> list[str]:
    """Return distinct normalised system labels from other tables mentioned as whole tokens in caption."""
    clean_cap = re.sub(r"\s+", " ", caption or "").strip()
    if not clean_cap or not candidates:
        return []
    ordered = sorted({c.strip() for c in candidates if c.strip()}, key=lambda s: (-len(s), s))
    occupied: list[tuple[int, int]] = []
    hits_by_norm: dict[str, str] = {}
    for lbl in ordered:
        norm = _normalise_key(lbl)
        if len(norm) < 2:
            continue
        pat = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(lbl)}(?![A-Za-z0-9_-])", re.IGNORECASE)
        for m in pat.finditer(clean_cap):
            span = (m.start(), m.end())
            if any(not (span[1] <= a or span[0] >= b) for a, b in occupied):
                continue
            occupied.append(span)
            hits_by_norm.setdefault(norm, lbl)
            break
    return list(hits_by_norm.values())


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


class StoreIndex:
    """Read-only store index built from kb.sqlite + kb.duplicates + kb.search."""

    def __init__(self, root: Path, db_path: Path | None, study_key: str) -> None:
        self.root = root
        self.study_key = study_key
        self._tmp_dir: tempfile.TemporaryDirectory[str] | None = None
        self.db_path = self._resolve_db(root, db_path)
        self.recs = kb_queries.Records(str(self.db_path), discrepancies="none")
        self.dupes = kb_duplicates.Duplicates(self.recs)
        self.db = self.recs.db

        self.statuses: dict[str, str] = {}
        self.kinds: dict[str, str] = {}
        self.names: dict[str, str] = {}
        self.reported_names: dict[str, list[str]] = collections.defaultdict(list)
        self.reported_names_exact: dict[str, str] = {}
        for rid, kind, name, status, extra_s in self.db.execute(
            "SELECT id, kind, name, status, extra FROM record"
        ).fetchall():
            self.statuses[rid] = status or ""
            self.kinds[rid] = kind
            self.names[rid] = name or ""
            if status not in ("excluded", "superseded") and extra_s:
                extra = json.loads(extra_s)
                rep = extra.get("reported_name")
                if isinstance(rep, str):
                    self.reported_names_exact[rid] = rep
                    sq = kb_search.squash(rep)
                    if sq:
                        self.reported_names[sq].append(rid)

        self.links_from: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        self.aliases: dict[str, str] = {}
        for fid, rel, tid in self.db.execute(
            "SELECT from_id, relation, to_id FROM link ORDER BY from_id, position"
        ).fetchall():
            self.links_from[fid].append({"relation": rel, "target_id": tid})
            if rel == "alias_of":
                self.aliases[fid] = tid

        self.record_sources: dict[str, set[str]] = collections.defaultdict(set)
        for rid, sid in self.db.execute("SELECT record_id, source_id FROM record_source").fetchall():
            self.record_sources[rid].add(sid)

        self.source_study = dict(self.db.execute("SELECT source_id, study_id FROM source_study").fetchall())
        self.study_sources = {
            sid for sid, st in self.source_study.items() if st == study_key
        }
        self.existing_ids = set(self.statuses.keys())
        self.existing_protocols: dict[str, dict[str, Any]] = {}
        for rid, kind, name, desc, status in self.db.execute(
            "SELECT id, kind, name, description, status FROM record WHERE kind = 'protocol'"
        ).fetchall():
            if status not in ("excluded", "superseded"):
                self.existing_protocols[rid] = {
                    "id": rid,
                    "kind": kind,
                    "name": name or "",
                    "description": desc or "",
                    "sources": self.record_sources.get(rid, set()),
                }
        self._study_results_key: frozenset[str] | None = None
        self._study_results_by_metric_val: dict[tuple[str, Decimal], list[dict[str, Any]]] = collections.defaultdict(list)
        self.canonical_system_labels: frozenset[str] = self._load_canonical_system_labels()

    def _load_canonical_system_labels(self) -> frozenset[str]:
        """Normalised names of known canonical models, methods, pipelines and services in store."""
        names: set[str] = set()
        for kind_name, name_val in self.db.execute(
            "SELECT kind, name FROM record WHERE kind IN ('model', 'method', 'pipeline', 'service') "
            "AND status NOT IN ('excluded', 'superseded') AND name IS NOT NULL"
        ).fetchall():
            k = _normalise_key(str(name_val))
            if len(k) >= 3 and not _is_non_result_row(k) and not _is_non_result_col(k):
                names.add(k)
        return frozenset(names)

    def close(self) -> None:
        self.db.close()
        if self._tmp_dir is not None:
            self._tmp_dir.cleanup()
            self._tmp_dir = None

    def _resolve_db(self, root: Path, db_path: Path | None) -> Path:
        if db_path is not None:
            return db_path
        default_db = root / "kb" / "build" / "kb.sqlite"
        if default_db.is_file():
            return default_db
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="promote-db-")
        tmp_db = Path(self._tmp_dir.name) / "kb.sqlite"
        orig_cwd = Path.cwd()
        try:
            os.chdir(root)
            conn = sqlite3.connect(tmp_db)
            kb_migrate.load(conn)
            kb_migrate.derive(conn)
            conn.commit()
            conn.close()
        finally:
            os.chdir(orig_cwd)
        return tmp_db

    def canonical(self, record_id: str) -> str:
        cur = record_id
        seen: set[str] = set()
        while cur in self.aliases and cur not in seen:
            seen.add(cur)
            cur = self.aliases[cur]
        return cur

    def same_study_ids(self, source_ids: set[str]) -> set[str]:
        return set(self.study_sources) | source_ids

    def same_study_configuration(
        self,
        label: str,
        *,
        paper_source_ids: set[str],
        config_id: str,
    ) -> dict[str, Any] | None:
        """Reuse an existing configuration ONLY in the same study with the exact same printed label."""
        study_sids = self.same_study_ids(paper_source_ids)
        target_exact = _collapse_ws(label)
        if config_id in self.existing_ids and self.kinds.get(config_id) == "configuration":
            if self.statuses.get(config_id) not in ("excluded", "superseded"):
                if self.record_sources.get(config_id, set()) & study_sids:
                    rep = _collapse_ws(self.reported_names_exact.get(config_id, "") or self.names.get(config_id, ""))
                    if rep == target_exact:
                        return {"id": config_id, "links": list(self.links_from.get(config_id, []))}

        sq = kb_search.squash(label)
        cand_ids = list(self.dupes.names.get(sq, [])) + list(self.reported_names.get(sq, []))
        for raw_id in sorted(set(cand_ids)):
            if self.statuses.get(raw_id) in ("excluded", "superseded"):
                continue
            if self.kinds.get(raw_id) != "configuration":
                continue
            if not (self.record_sources.get(raw_id, set()) & study_sids):
                continue
            rep = _collapse_ws(self.reported_names_exact.get(raw_id, ""))
            name = _collapse_ws(self.names.get(raw_id, ""))
            if rep == target_exact or name == target_exact:
                return {"id": raw_id, "links": list(self.links_from.get(raw_id, []))}
        return None

    def suggest_system_matches(
        self,
        label: str,
        *,
        paper_source_ids: set[str],
        own_config_id: str,
    ) -> list[dict[str, Any]]:
        """Record exact/normalised store matches for review without linking or applying them."""
        sq = kb_search.squash(label)
        if not sq:
            return []
        exact_target = _normalise_key(label)
        paper_sids = self.same_study_ids(paper_source_ids)
        cand_ids = sorted(set(self.dupes.names.get(sq, [])) | set(self.reported_names.get(sq, [])))
        suggestions: list[dict[str, Any]] = []
        seen_targets: set[str] = set()

        for raw_id in cand_ids:
            if raw_id == own_config_id:
                continue
            if self.statuses.get(raw_id) in ("excluded", "superseded"):
                continue
            kind = self.kinds.get(raw_id)
            if kind not in ("model", "configuration"):
                continue
            same_paper = bool(self.record_sources.get(raw_id, set()) & paper_sids)
            if kind == "configuration" and not same_paper:
                continue
            can_id = self.canonical(raw_id)
            if can_id == own_config_id or can_id in seen_targets:
                continue
            can_kind = self.kinds.get(can_id, kind)
            if self.statuses.get(can_id) in ("excluded", "superseded") or can_kind not in ("model", "configuration"):
                continue
            seen_targets.add(can_id)
            raw_name = self.names.get(raw_id, "")
            raw_rep = self.reported_names_exact.get(raw_id, "")
            is_exact = _normalise_key(raw_name) == exact_target or (raw_rep and _normalise_key(raw_rep) == exact_target)
            via = ("same_paper_" if same_paper else "store_") + f"{can_kind}_" + ("exact" if is_exact else "normalised")
            suggestions.append(
                {
                    "reported_name": label,
                    "configuration_id": own_config_id,
                    "suggested_target_id": can_id,
                    "suggested_target_kind": can_kind,
                    "suggested_target_name": self.names.get(can_id, raw_name),
                    "match_type": "exact" if is_exact else "normalised",
                    "via": via,
                    "applied": False,
                }
            )
        return suggestions

    def _ensure_study_results(self, paper_source_ids: set[str]) -> None:
        study_sids = frozenset(self.same_study_ids(paper_source_ids))
        if self._study_results_key == study_sids:
            return
        self._study_results_key = study_sids
        self._study_results_by_metric_val = collections.defaultdict(list)
        if not study_sids:
            return
        placeholders = ", ".join("?" for _ in study_sids)
        rows = self.db.execute(
            f"""
            SELECT DISTINCT
                r.id,
                r.name,
                o.metric,
                o.value_text,
                o.source_locator,
                s.id,
                s.name,
                s.extra
            FROM record r
            JOIN record_source rs ON rs.record_id = r.id
            JOIN observation o ON o.id = r.id
            LEFT JOIN evaluation e ON e.id = o.evaluation_id
            LEFT JOIN record s ON s.id = e.system_id
            WHERE r.kind = 'result'
              AND (r.status IS NULL OR r.status NOT IN ('excluded', 'superseded'))
              AND rs.source_id IN ({placeholders})
              AND o.metric IS NOT NULL
              AND o.value_text IS NOT NULL
            ORDER BY r.id ASC
            """,
            sorted(study_sids),
        ).fetchall()
        for rid, rname, metric, val_text, sloc, sys_id, sys_name, sys_extra_s in rows:
            dec = _decimal_key(val_text)
            if dec is None:
                continue
            labels: list[str] = []
            for cand in (sys_name,):
                if isinstance(cand, str) and cand.strip():
                    labels.append(cand.strip())
            if sys_extra_s:
                ex = json.loads(sys_extra_s)
                rep = ex.get("reported_name")
                if isinstance(rep, str) and rep.strip():
                    labels.append(rep.strip())
            if isinstance(rname, str) and "·" in rname:
                head = rname.split("·", 1)[0].strip()
                if head:
                    labels.append(head)
            norm_set = {_normalise_key(l) for l in labels if _normalise_key(l)}
            sq_set = {kb_search.squash(l) for l in labels if kb_search.squash(l)}
            self._study_results_by_metric_val[(metric, dec.normalize())].append(
                {
                    "id": rid,
                    "norm_labels": norm_set,
                    "sq_labels": sq_set,
                    "locator": sloc or "",
                    "name": rname or "",
                    "system_id": sys_id,
                }
            )

    def find_existing_study_result(
        self,
        *,
        paper_source_ids: set[str],
        match_labels: list[str],
        metric: str,
        numeric_value: str,
        exclude_ids: set[str] | None = None,
    ) -> str | None:
        """Return an existing result ID on the same study matching metric, numeric value, and label."""
        dec = _decimal_key(numeric_value)
        if dec is None:
            return None
        self._ensure_study_results(paper_source_ids)
        candidates = self._study_results_by_metric_val.get((metric, dec.normalize()), [])
        if not candidates:
            return None
        target_norms = {_normalise_key(l) for l in match_labels if _normalise_key(l)}
        target_sqs = {kb_search.squash(l) for l in match_labels if kb_search.squash(l)}
        for entry in candidates:
            if exclude_ids and entry["id"] in exclude_ids:
                continue
            if target_norms & entry["norm_labels"] or target_sqs & entry["sq_labels"]:
                return entry["id"]
        return None


def _shortlist_protocols_at_commit(
    *,
    root: Path,
    store: StoreIndex,
    store_commit: str,
    paper_source_ids: set[str],
    caption: str,
    table_label: str,
    condition: str,
    metric_names: list[str],
    system_names: list[str],
) -> tuple[list[dict[str, str]], list[str]]:
    """Freeze protocol shortlist to store_commit (excluding this paper's own protocols)."""
    excluded_sids = store.same_study_ids(paper_source_ids)
    records: list[dict[str, Any]] = []
    loaded_from_commit = False
    if store_commit != "0" * 40:
        res = subprocess.run(
            ["git", "show", f"{store_commit}:data/entities/protocols.jsonl"],
            cwd=root,
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            loaded_from_commit = True
            for line in res.stdout.splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get("status") in ("excluded", "superseded"):
                    continue
                if set(rec.get("source_ids") or []) & excluded_sids:
                    continue
                records.append(rec)

    if not loaded_from_commit:
        for rid, info in sorted(store.existing_protocols.items()):
            if info["sources"] & excluded_sids:
                continue
            records.append(info)

    query_text = " ".join(p for p in [table_label, caption, condition, *metric_names, *system_names] if p)
    q_words = set(kb_search.words(query_text))
    scored: list[tuple[float, str, dict[str, str]]] = []
    for rec in records:
        rid = rec["id"]
        name = rec.get("name", "")
        desc = rec.get("description", "")
        n_words = set(kb_search.words(name))
        d_words = set(kb_search.words(desc))
        name_hit = len(q_words & n_words)
        desc_hit = len(q_words & d_words)
        if name_hit == 0 and desc_hit < 2:
            continue
        score = name_hit * 3.0 + desc_hit * 0.5
        scored.append(
            (
                score,
                rid,
                {"id": rid, "name": name[:200], "description": desc[:300]},
            )
        )
    scored.sort(key=lambda item: (-item[0], item[1]))
    shortlist = [entry for _, _, entry in scored[:15]]
    all_ids = sorted(rec["id"] for rec in records)
    return shortlist, all_ids


def _call_anthropic_label(
    *,
    api_key: str,
    model: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    prompt_path = REPO_ROOT / "prompts" / "extract" / "label.v1.md"
    system_prompt = (
        prompt_path.read_text("utf-8")
        if prompt_path.is_file()
        else (
            "Select the existing protocol id from the shortlist ONLY when the caption and headers "
            "clearly name the same test with high confidence. Reply with JSON: "
            '{"protocol_id": string|null, "confidence": number, "reason": string}.'
        )
    )
    user_msg = (
        "Decide whether this paper table matches an existing protocol in the shortlist.\n"
        "Respond strictly with JSON containing keys protocol_id (string or null), confidence (0..1), reason.\n\n"
        + json.dumps(payload, indent=2, ensure_ascii=False)
    )
    body = json.dumps(
        {
            "model": model,
            "max_tokens": 256,
            "temperature": 0,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_msg}],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=body,
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    text = "".join(
        block.get("text", "") for block in data.get("content", []) if block.get("type") == "text"
    ).strip()
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        return {"protocol_id": None, "confidence": 0.0, "reason": "non_json_reply"}
    parsed = json.loads(m.group(0))
    return {
        "protocol_id": parsed.get("protocol_id"),
        "confidence": float(parsed.get("confidence", 0.0) or 0.0),
        "reason": str(parsed.get("reason", "")),
    }


def _read_cached_artifact_bytes(sha256: str, root: Path) -> bytes | None:
    if not sha256:
        return None
    cache_roots: list[Path] = [root / "data" / "archive" / "cache"]
    env_cache = os.environ.get("ARCHIVE_CACHE")
    if env_cache:
        cache_roots.append(Path(env_cache))
    for base in cache_roots:
        gz = base / sha256[:2] / f"{sha256}.gz"
        if gz.is_file():
            raw = gzip.decompress(gz.read_bytes())
            if sha256_bytes(raw) == sha256:
                return raw
    return None


def _load_table_grids(
    ingest_receipt: dict[str, Any],
    root: Path,
) -> dict[tuple[str, str, int], dict[str, Any]]:
    """Load parsed XML/HTML table grids and XLSX sheet grids from local cached objects when available."""
    grids: dict[tuple[str, str, int], dict[str, Any]] = {}
    for src in ingest_receipt.get("sources") or []:
        sid = src.get("source_id")
        sha = src.get("artifact_sha256")
        via = (src.get("obtained_via") or "").lower()
        mtype = (src.get("media_type") or "").lower()
        if not sid or not sha:
            continue
        if via == "pdf" or "pdf" in mtype:
            derived = agent_pdf_tables.read_derived(sha, root=root)
            if derived is not None and derived.get("jats"):
                doc, _ = kb_extract.grid_of(derived["jats"], "jats_xml", sha)
                for t in doc.get("tables") or []:
                    grids[(sid, "table", int(t["index"]))] = t
            continue
        raw = _read_cached_artifact_bytes(sha, root)
        if raw is None:
            continue
        if raw.startswith(b"PK\x03\x04") or "spreadsheetml" in mtype:
            for st in kb_extract.sheet_grids_of(raw, root):
                grids[(sid, "sheet", int(st["index"]))] = st
            continue
        is_html = via == "html" or "html" in mtype
        copy_kind = "html" if is_html else "xml"
        text, _ = kb_extract.decode_text_bytes(raw)
        if not text.strip():
            continue
        doc, _ = kb_extract.grid_of(text, copy_kind, sha)
        for t in doc.get("tables") or []:
            grids[(sid, "table", int(t["index"]))] = t
    return grids


def _cand_row(c: dict[str, Any]) -> int | None:
    pos = c.get("position")
    if isinstance(pos, dict) and isinstance(pos.get("row"), int):
        return pos["row"]
    return c.get("row") if isinstance(c.get("row"), int) else None


def _cand_col(c: dict[str, Any]) -> int | None:
    pos = c.get("position")
    if isinstance(pos, dict) and isinstance(pos.get("column"), int):
        return pos["column"]
    return c.get("column") if isinstance(c.get("column"), int) else None


def _cand_row_0(c: dict[str, Any]) -> int | None:
    pos = c.get("position")
    r = _cand_row(c)
    if r is None:
        return None
    if isinstance(pos, dict) and pos.get("basis") == "a1":
        return r - 1
    return r


def _cand_col_0(c: dict[str, Any]) -> int | None:
    pos = c.get("position")
    col = _cand_col(c)
    if col is None:
        return None
    if isinstance(pos, dict) and pos.get("basis") == "a1":
        return col - 1
    return col


def _repeated_leaf_keys(paths: list[list[str]] | list[tuple[str, ...]]) -> frozenset[str]:
    """Return normalised leaf names appearing under at least two distinct non-axis parent groups."""
    groups_by_leaf: dict[str, set[tuple[str, ...]]] = collections.defaultdict(set)
    for levels in paths:
        leaf = _strip_footnote_marks(levels[0].strip()) if levels and levels[0] else ""
        if not leaf:
            continue
        groups = tuple(
            _normalise_key(_strip_footnote_marks(p.strip()))
            for p in reversed(levels[1:])
            if p and p.strip() and not _header_has_system_axis_word(p.strip())
        )
        if groups:
            groups_by_leaf[_normalise_key(leaf)].add(groups)
    return frozenset(k for k, grp_set in groups_by_leaf.items() if len(grp_set) >= 2)


def _column_system_and_cond(
    levels: list[str] | tuple[str, ...],
    known_systems_norm: frozenset[str] = frozenset(),
    repeated_leaf_keys: frozenset[str] = frozenset(),
) -> tuple[str, str]:
    """Resolve (system_label, header_condition) for a column header path.

    Keeps condition group headers out of the system name whenever the leaf names a known
    system or repeats across distinct non-system parent groups in the same table (unless
    the joined label or parent group itself names a known system variant).
    """
    leaf = _strip_footnote_marks(levels[0].strip()) if levels and levels[0] else ""
    if not leaf:
        return "", ""
    groups = [
        _strip_footnote_marks(p.strip())
        for p in reversed(levels[1:])
        if p and p.strip() and not _header_has_system_axis_word(p.strip())
    ]
    if not groups:
        return leaf, ""
    joined = " ".join([*groups, leaf])
    leaf_key = _normalise_key(leaf)
    leaf_known = leaf_key in known_systems_norm
    joined_known = _normalise_key(joined) in known_systems_norm
    group_known = any(_normalise_key(g) in known_systems_norm for g in groups)
    if joined_known or (not leaf_known and (group_known or leaf_key not in repeated_leaf_keys)):
        return joined, ""
    return leaf, " / ".join(groups)


def _column_system_label(levels: list[str] | tuple[str, ...]) -> str:
    """Return the system name for a column header path, joining non-axis groups before the leaf."""
    return _column_system_and_cond(levels)[0]


def _caption_metric_header_problem(
    *,
    stub_info: dict[str, Any],
    stub_headers: list[str],
    data_col_paths: list[list[str]],
    known_or_generic_norm: frozenset[str],
) -> str | None:
    """Return a diagnostic reason when a caption-metric table has a blank, short, or shifted header row."""
    if stub_info.get("has_blank_header_row"):
        return "table contains an empty header row"
    if stub_info.get("has_short_header_row"):
        return "header row has fewer covered columns than the table body"
    if stub_info.get("all_stubs_blank_with_leading_blank_data"):
        return "stub headers and leading data column headers are blank (shifted header row)"
    if stub_info.get("partial_stub_blank_with_trailing_blank_data"):
        return "header row has a missing stub heading alongside blank data columns (shifted header row)"
    blank_data_cols = sum(1 for p in data_col_paths if not any(str(x).strip() for x in p))
    if blank_data_cols > 0:
        return f"{blank_data_cols} value column(s) have blank headers"
    stub_sys_hits = _labels_that_are_systems(
        [h for h in stub_headers if h.strip()],
        known_or_generic_norm,
        prenormalised=True,
    )
    if stub_sys_hits:
        return f"system header(s) {stub_sys_hits[:3]!r} appear over a label column"
    return None


def _caption_metric_stub_problem(
    *,
    stub_headers: list[str],
    stub_cols: list[int],
    row_stubs: dict[int, list[str]],
    filled_row_stubs: dict[int, list[str]] | None,
    metric_labels: dict[str, list[str]],
    context_metrics: frozenset[str],
    caption: str,
    known_or_generic_norm: frozenset[str],
) -> str | None:
    """Reject a caption-metric systems_in_columns candidate when any label column names a system or metric."""
    for sc in range(len(stub_cols)):
        hdr = stub_headers[sc].strip() if sc < len(stub_headers) else ""
        if hdr:
            if _resolve_metric_levels(metric_labels, [hdr], context_metrics=context_metrics, caption=caption)[0] is not None:
                return f"stub column {sc} header {hdr!r} resolves to a metric"
            hdr_sys = _labels_that_are_systems([hdr], known_or_generic_norm, prenormalised=True)
            if hdr_sys:
                return f"stub column {sc} header {hdr_sys[0]!r} matches a known or generic system"
        raw_col_vals: list[str] = []
        for source_map in (row_stubs, filled_row_stubs or {}):
            for vals in source_map.values():
                if sc < len(vals):
                    txt = vals[sc].strip()
                    if txt and not _is_non_result_row(txt):
                        raw_col_vals.append(txt)
        non_num = _non_numeric_stub_labels(list(dict.fromkeys(raw_col_vals)))
        sys_hits = _labels_that_are_systems(non_num, known_or_generic_norm, prenormalised=True)
        if sys_hits:
            return f"stub column {sc} label(s) {sys_hits[:5]!r} match known or generic systems"
        met_hits = [
            v
            for v in non_num
            if _resolve_metric_levels(metric_labels, [v], context_metrics=context_metrics, caption=caption)[0] is not None
        ]
        if met_hits:
            return f"stub column {sc} label(s) {met_hits[:5]!r} resolve to metrics"
    return None


def _reject_prepared_cells(
    prepared_cells: list[Any],
    excluded_cells: list[dict[str, Any]],
    reason: str,
) -> str:
    """Move all prepared cells of a refused table into excluded_cells with one refusal reason."""
    for it in prepared_cells:
        cand_c = it[0]
        excluded_cells.append(
            {
                "candidate_id": cand_c["candidate_id"],
                "row_label": (cand_c.get("row_label") or "").strip(),
                "column_header": cand_c.get("column_header") or [],
                "printed_value": cand_c.get("printed_value", ""),
                "reason": reason,
            }
        )
    prepared_cells.clear()
    return reason


def _table_stub_info(
    rows: list[dict[str, Any]],
    *,
    grid_table: dict[str, Any] | None,
    metric_labels: dict[str, list[str]],
) -> dict[str, Any]:
    """Extract column headers, stub columns, and row stub texts for one table."""
    cand_cols = {col for c in rows if (col := _cand_col_0(c)) is not None}
    if grid_table is not None:
        cell_by_rc = kb_extract._grid_cell_map(grid_table)
        col_cand_counts = collections.Counter(col for c in rows if (col := _cand_col_0(c)) is not None)
        h_rows, raw_headers, _, _ = kb_extract._headers_of(grid_table)
        body_start = int(grid_table.get("body_start", h_rows))
        headers_levels = [kb_extract.heading_levels(path) for path in raw_headers]
        ncols = int(grid_table["columns"])
        stub_cols = kb_extract.table_stub_columns(
            grid_table,
            metric_labels,
            col_cand_counts=col_cand_counts,
            cell_map=cell_by_rc,
        )
        stub_headers = [
            " / ".join(dict.fromkeys(headers_levels[c])) if c < len(headers_levels) and headers_levels[c] else ""
            for c in stub_cols
        ]
        # Data columns are columns outside the stub block.
        data_col_indices = [c for c in sorted(cand_cols) if c not in stub_cols]
        if not data_col_indices:
            data_col_indices = [c for c in range(ncols) if c not in stub_cols]
        col_paths = [headers_levels[c] for c in data_col_indices if c < len(headers_levels) and headers_levels[c]]
        col_leafs = [p[0].strip() for p in col_paths if p and p[0].strip()]
        data_col_paths = [headers_levels[c] if c < len(headers_levels) else [] for c in data_col_indices]
        has_blank_header_row = h_rows <= 0 or any(
            all(not ((cell_by_rc.get((r, c)) or {}).get("text") or "").strip() for c in range(ncols))
            for r in range(h_rows)
        )
        has_short_header_row = h_rows > 0 and any(
            any((r, c) not in cell_by_rc for c in range(ncols))
            for r in range(h_rows)
        )
        stub_level_lists = [headers_levels[c] if c < len(headers_levels) else [] for c in stub_cols]
        all_stubs_blank_with_leading_blank_data = (
            bool(stub_level_lists)
            and all(not lvls for lvls in stub_level_lists)
            and bool(data_col_paths)
            and not data_col_paths[0]
        )
        partial_stub_blank_with_trailing_blank_data = (
            any(not lvls for lvls in stub_level_lists)
            and any(bool(lvls) for lvls in stub_level_lists)
            and any(not p for p in data_col_paths)
        )
        cand_rows_set = {row for c in rows if (row := _cand_row_0(c)) is not None}
        row_stubs: dict[int, list[str]] = {}
        last_stub0 = ""
        for r in range(body_start, int(grid_table["rows"])):
            vals = [
                re.sub(r"\s+", " ", ((cell_by_rc.get((r, c)) or {}).get("text") or "")).strip()
                for c in stub_cols
            ]
            if len(stub_cols) >= 2 and r in cand_rows_set:
                col1_is_numeric = bool(vals[1] and re.fullmatch(r"[-+]?\d+(?:\.\d+)?%?", vals[1]))
                if vals[0] and not col1_is_numeric:
                    last_stub0 = vals[0]
                elif not vals[0] and last_stub0 and any(vals[1:]):
                    vals[0] = last_stub0
            row_stubs[r] = vals

        filled_row_stubs: dict[int, list[str]] = {}
        row_sections: dict[int, str] = {}
        origin_by_row: dict[int, list[dict[str, Any]]] = {}
        for gc in grid_table["cells"]:
            origin_by_row.setdefault(int(gc["row"]), []).append(gc)
        misaligned_rows = kb_extract._misaligned_body_rows(grid_table, h_rows, cell_by_rc, raw_headers)
        candidate_banners: dict[int, str] = {}
        for r in range(body_start, int(grid_table["rows"])):
            orig = origin_by_row.get(r, [])
            if not orig or r in cand_rows_set or r in misaligned_rows:
                continue
            if any(kb_extract.read_cell_value(c.get("text") or "") is not None for c in orig):
                continue
            max_cs = max((int(c.get("column_span", 1)) for c in orig), default=0)
            banner_txt = ""
            if len(orig) == 1 and max_cs >= ncols:
                banner_txt = re.sub(r"\s+", " ", (orig[0].get("text") or "")).strip()
            elif ncols >= 2 and len(orig) == ncols:
                c0_txt = re.sub(r"\s+", " ", ((cell_by_rc.get((r, 0)) or {}).get("text") or "")).strip()
                if (
                    c0_txt
                    and not re.search(r"\d", c0_txt)
                    and all(not ((cell_by_rc.get((r, c)) or {}).get("text") or "").strip() for c in range(1, ncols))
                ):
                    banner_txt = c0_txt
            if (
                banner_txt
                and len(banner_txt) <= 60
                and len(banner_txt.split()) <= 6
                and not banner_txt.endswith(".")
                and banner_txt[0] not in "*\u2020\u2021\u00a7\u00b6#"
                and not _is_non_result_row(banner_txt)
                and not re.match(r"^(?:note|footnote|source|legend)[:.]", banner_txt, re.I)
            ):
                candidate_banners[r] = banner_txt

        banner_data_counts: dict[int, int] = {br: 0 for br in candidate_banners}
        cur_br: int | None = None
        for r in range(body_start, int(grid_table["rows"])):
            if r in candidate_banners:
                cur_br = r
            elif cur_br is not None and r in cand_rows_set:
                banner_data_counts[cur_br] += 1
        valid_banners = {
            br: txt
            for br, txt in candidate_banners.items()
            if banner_data_counts.get(br, 0) > 0
        }
        if len(valid_banners) < 2:
            valid_banners = {}

        carry = [""] * len(stub_cols)
        cur_section = ""
        for r in range(body_start, int(grid_table["rows"])):
            orig = origin_by_row.get(r, [])
            max_cs = max((int(c.get("column_span", 1)) for c in orig), default=0)
            if r in valid_banners:
                cur_section = valid_banners[r]
                carry = [""] * len(stub_cols)
                continue
            if r in misaligned_rows or (len(orig) == 1 and max_cs >= ncols and r not in cand_rows_set):
                carry = [""] * len(stub_cols)
                cur_section = ""
                continue
            if len(orig) == 1 and r not in cand_rows_set and max_cs < ncols:
                carry = [""] * len(stub_cols)
                cur_section = ""
                continue
            fvals: list[str] = []
            for i_sc, sc in enumerate(stub_cols):
                raw_txt = re.sub(r"\s+", " ", ((cell_by_rc.get((r, sc)) or {}).get("text") or "")).strip()
                if raw_txt:
                    carry[i_sc] = raw_txt
                    for j in range(i_sc + 1, len(stub_cols)):
                        carry[j] = ""
                fvals.append(carry[i_sc])
            filled_row_stubs[r] = fvals
            if cur_section:
                row_sections[r] = cur_section

        return {
            "stub_cols": stub_cols,
            "stub_headers": stub_headers,
            "col_paths": col_paths,
            "col_leafs": col_leafs,
            "data_col_paths": data_col_paths,
            "has_blank_header_row": has_blank_header_row,
            "has_short_header_row": has_short_header_row,
            "all_stubs_blank_with_leading_blank_data": all_stubs_blank_with_leading_blank_data,
            "partial_stub_blank_with_trailing_blank_data": partial_stub_blank_with_trailing_blank_data,
            "row_stubs": row_stubs,
            "filled_row_stubs": filled_row_stubs,
            "row_sections": row_sections,
        }

    # Fallback when cached grid XML/HTML is unavailable (synthetic ingest dirs).
    col_paths_fb: list[list[str]] = []
    seen_col_keys: set[tuple[str, ...]] = set()
    data_col_paths_fb: list[list[str]] = []
    seen_data_col_indices: set[int] = set()
    col_leafs_fb: list[str] = []
    seen_leafs: set[str] = set()
    row_stubs_fb: dict[int, list[str]] = {}
    filled_stubs_fb: dict[int, list[str]] = {}
    for c in rows:
        lvls = kb_extract.heading_levels(c.get("column_header") or [])
        c_idx0 = _cand_col_0(c)
        if c_idx0 is not None and c_idx0 != 0 and c_idx0 not in seen_data_col_indices:
            seen_data_col_indices.add(c_idx0)
            data_col_paths_fb.append(lvls)
        if lvls:
            tk = tuple(lvls)
            if tk not in seen_col_keys:
                seen_col_keys.add(tk)
                col_paths_fb.append(lvls)
            leaf = lvls[0].strip()
            if leaf and leaf not in seen_leafs:
                seen_leafs.add(leaf)
                col_leafs_fb.append(leaf)
        r_idx = _cand_row_0(c)
        rl = re.sub(r"\s+", " ", c.get("row_label") or "").strip()
        if r_idx is not None:
            if r_idx not in row_stubs_fb:
                row_stubs_fb[r_idx] = [rl]
            if r_idx not in filled_stubs_fb:
                parts = [re.sub(r"\s+", " ", str(p)).strip() for p in (c.get("row_label_parts") or [])]
                filled_stubs_fb[r_idx] = parts if parts else [rl]
    return {
        "stub_cols": [0],
        "stub_headers": [],
        "col_paths": col_paths_fb,
        "data_col_paths": data_col_paths_fb if data_col_paths_fb else col_paths_fb,
        "col_leafs": col_leafs_fb,
        "row_stubs": row_stubs_fb,
        "filled_row_stubs": filled_stubs_fb,
        "row_sections": {},
    }


def _classify_table_shape(
    rows: list[dict[str, Any]],
    *,
    metric_labels: dict[str, list[str]],
    grid_table: dict[str, Any] | None = None,
    stub_header: str | None = None,
    paper_system_labels: list[str] | set[str] | frozenset[str] = frozenset(),
    store_system_labels: frozenset[str] = frozenset(),
    stub_info: dict[str, Any] | None = None,
    known_systems_norm: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Deterministically classify table shape using metric lookups, axis headers, and caption systems."""
    generic_keys = _generic_system_keys()
    if known_systems_norm is None:
        known_systems_norm = frozenset(
            _normalise_key(_strip_footnote_marks(lbl))
            for lbl in (set(paper_system_labels) | set(store_system_labels))
            if lbl and lbl.strip()
        )
    known_systems_norm = frozenset(k for k in known_systems_norm if k not in generic_keys)
    caption = rows[0]["anchor"].get("caption", "") if rows else ""
    if stub_info is None:
        stub_info = _table_stub_info(rows, grid_table=grid_table, metric_labels=metric_labels)
    stub_headers: list[str] = list(stub_info["stub_headers"])
    if stub_header is not None and not stub_headers:
        stub_headers = [stub_header]
    stub_cols: list[int] = list(stub_info["stub_cols"])

    row_labels: list[str] = []
    seen_rows: set[str] = set()
    for c in rows:
        rl = (c.get("row_label") or "").strip()
        if rl and rl not in seen_rows:
            seen_rows.add(rl)
            row_labels.append(rl)

    col_leafs: list[str] = list(stub_info["col_leafs"])
    col_paths: list[list[str]] = list(stub_info["col_paths"])
    ctx_seed = set(kb_extract.table_metric_context(metric_labels, [*row_labels, *col_leafs]))
    for path in col_paths:
        dec, _, _, _, _ = _resolve_metric_levels(metric_labels, path, caption=caption)
        if dec:
            ctx_seed.add(dec)
    for rl in row_labels:
        dec, _, _, _, _ = _resolve_metric_levels(metric_labels, [rl], caption=caption)
        if dec:
            ctx_seed.add(dec)
    context_metrics = frozenset(ctx_seed)

    row_metric_hits = 0
    ambig_rows: list[str] = []
    for lbl in row_labels:
        if _is_non_result_row(lbl):
            continue
        dec, _, _, _, ambig = _resolve_metric_levels(
            metric_labels, [lbl], context_metrics=context_metrics, caption=caption
        )
        if dec is not None:
            row_metric_hits += 1
        elif ambig and lbl not in ambig_rows:
            ambig_rows.append(lbl)

    col_metric_hits = 0
    ambig_cols: list[str] = []
    for path in col_paths:
        if not path or _is_non_result_col(path[0]):
            continue
        dec, _, _, _, ambig = _resolve_metric_levels(
            metric_labels, path, context_metrics=context_metrics, caption=caption
        )
        if dec is not None:
            col_metric_hits += 1
        elif ambig and path[0].strip() and path[0].strip() not in ambig_cols:
            ambig_cols.append(path[0].strip())
    col_non_result = sum(1 for lbl in col_leafs if _is_non_result_col(lbl))
    row_non_result = sum(1 for lbl in row_labels if _is_non_result_row(lbl))

    sys_stub_pos = next((i for i, h in enumerate(stub_headers) if _header_has_system_axis_word(h)), None)
    col_parent_headers = [lvl for path in col_paths for lvl in path[1:]]
    col_axis_has_word = any(_header_has_system_axis_word(h) for h in col_parent_headers)

    if col_metric_hits > 0 and row_metric_hits > 0 and col_metric_hits >= 2 and row_metric_hits >= 2:
        return {
            "shape": "refused",
            "reason": (
                f"ambiguous_orientation: both rows ({row_metric_hits}/{len(row_labels)}) and "
                f"columns ({col_metric_hits}/{len(col_leafs)}) resolve to metric concepts"
            ),
            "caption_metric": None,
            "fixed_system": None,
            "stub_headers": stub_headers,
            "stub_cols": stub_cols,
            "sys_stub_pos": None,
            "row_stubs": stub_info["row_stubs"],
            "matched_caption_systems": [],
        }

    # Determine metric axis cleanly (metrics_in_columns vs metrics_in_rows).
    metric_axis: str | None = None
    cap_metric_key: str | None = None
    cap_metric_phrase: str | None = None
    if col_metric_hits > 0 and row_metric_hits == 0:
        if NON_RESULT_TABLE_CAPTION_RE.search(caption) and col_non_result >= col_metric_hits:
            return {
                "shape": "refused",
                "reason": "non_result_table: caption indicates dataset or hyperparameter summary",
                "caption_metric": None,
                "fixed_system": None,
                "stub_headers": stub_headers,
                "stub_cols": stub_cols,
                "sys_stub_pos": None,
                "row_stubs": stub_info["row_stubs"],
                "matched_caption_systems": [],
            }
        metric_axis = "columns"
    elif row_metric_hits > 0 and col_metric_hits == 0:
        metric_axis = "rows"
    elif col_metric_hits > row_metric_hits:
        metric_axis = "columns"
    elif row_metric_hits > col_metric_hits:
        metric_axis = "rows"
    else:
        if (
            NON_RESULT_TABLE_CAPTION_RE.search(caption)
            or (col_non_result > 0 and col_non_result == len(col_leafs))
            or (row_non_result > 0 and row_non_result == len(row_labels))
        ):
            return {
                "shape": "refused",
                "reason": "non_result_table: dataset composition, counts, or hyperparameters with no metric axis",
                "caption_metric": None,
                "fixed_system": None,
                "stub_headers": stub_headers,
                "stub_cols": stub_cols,
                "sys_stub_pos": None,
                "row_stubs": stub_info["row_stubs"],
                "matched_caption_systems": [],
            }
        if ambig_cols or ambig_rows:
            ambig_list = list(dict.fromkeys([*ambig_cols, *ambig_rows]))
            return {
                "shape": "refused",
                "reason": (
                    f"ambiguous_metric_heading: ambiguous header(s) {ambig_list!r} "
                    "are not disambiguated by parent headers, sibling columns, or caption"
                ),
                "caption_metric": None,
                "fixed_system": None,
                "stub_headers": stub_headers,
                "stub_cols": stub_cols,
                "sys_stub_pos": None,
                "row_stubs": stub_info["row_stubs"],
                "matched_caption_systems": [],
            }
        cap_metrics = _metric_hits_in_text(caption, metric_labels)
        if len(cap_metrics) >= 2:
            return {
                "shape": "refused",
                "reason": (
                    "ambiguous_caption_metrics: caption names multiple metrics "
                    f"({[f'{k} ({p!r})' for k, p in cap_metrics]}) without a metric axis"
                ),
                "caption_metric": None,
                "fixed_system": None,
                "stub_headers": stub_headers,
                "stub_cols": stub_cols,
                "sys_stub_pos": None,
                "row_stubs": stub_info["row_stubs"],
                "matched_caption_systems": [],
            }
        if len(cap_metrics) == 1 and not CAPTION_DIFF_OR_RANK_RE.search(caption):
            cap_metric_key, cap_metric_phrase = cap_metrics[0]
            if sys_stub_pos is not None and not col_axis_has_word:
                metric_axis = "columns"
            elif col_axis_has_word and sys_stub_pos is None:
                metric_axis = "rows"

    if metric_axis == "columns":
        if (
            col_metric_hits > 0
            and caption.strip()
            and re.match(r"^(?:Table\s+S?\d+[:.]?\s*)?Rankings?\s+of\b", caption.strip(), re.I)
        ):
            return {
                "shape": "refused",
                "reason": "ranking_table: title states values are rankings across metrics, not raw metric scores",
                "caption_metric": None,
                "fixed_system": None,
                "stub_headers": stub_headers,
                "stub_cols": stub_cols,
                "sys_stub_pos": None,
                "row_stubs": stub_info["row_stubs"],
                "matched_caption_systems": [],
            }
        if sys_stub_pos is not None:
            metric_desc = (
                f"caption metric {cap_metric_key} ({cap_metric_phrase!r})"
                if cap_metric_key
                else f"{col_metric_hits}/{len(col_leafs)} column headers resolve to metrics"
            )
            return {
                "shape": "systems_in_rows",
                "reason": (
                    f"{metric_desc}; stub header {stub_headers[sys_stub_pos]!r} identifies system rows"
                ),
                "caption_metric": cap_metric_key,
                "caption_metric_phrase": cap_metric_phrase,
                "fixed_system": None,
                "stub_headers": stub_headers,
                "stub_cols": stub_cols,
                "sys_stub_pos": sys_stub_pos,
                "row_stubs": stub_info["row_stubs"],
                "matched_caption_systems": [],
                "context_metrics": context_metrics,
            }
        cap_sys = _match_caption_systems(caption, list(paper_system_labels))
        known_norm = known_systems_norm or frozenset(
            _normalise_key(_strip_footnote_marks(l)) for l in paper_system_labels if l and l.strip()
        )
        col0_raw = [vals[0] for vals in stub_info["row_stubs"].values() if vals]
        if len(cap_sys) == 1:
            conflict = _condition_axis_conflict_detail(
                axis_name="row",
                cap_system=cap_sys[0],
                axis_labels=[*row_labels, *col0_raw],
                axis_headers=stub_headers,
                caption=caption,
                paper_system_labels=paper_system_labels,
                known_norm=known_norm,
            )
            if conflict:
                return {
                    "shape": "refused",
                    "reason": (
                        f"row_axis_not_identified: stub header {stub_headers!r} has no system-axis word, the caption "
                        f"names {cap_sys[0]!r} {conflict}, so the rows cannot be read as conditions of the parent system"
                    ),
                    "caption_metric": None,
                    "fixed_system": None,
                    "stub_headers": stub_headers,
                    "stub_cols": stub_cols,
                    "sys_stub_pos": None,
                    "row_stubs": stub_info["row_stubs"],
                    "matched_caption_systems": cap_sys,
                }
            return {
                "shape": "conditions_in_rows",
                "reason": (
                    f"{col_metric_hits}/{len(col_leafs)} column headers resolve to metrics; "
                    f"stub header {stub_headers!r} has no system-axis word and caption names one system {cap_sys[0]!r}"
                ),
                "caption_metric": cap_metric_key,
                "caption_metric_phrase": cap_metric_phrase,
                "fixed_system": cap_sys[0],
                "stub_headers": stub_headers,
                "stub_cols": stub_cols,
                "sys_stub_pos": None,
                "row_stubs": stub_info["row_stubs"],
                "matched_caption_systems": cap_sys,
                "context_metrics": context_metrics,
            }
        col0_vals = _non_numeric_stub_labels(col0_raw or row_labels)
        col0_sys_hits = _labels_that_are_systems(col0_vals, known_systems_norm, prenormalised=True)
        if len(col0_vals) >= 3 and len(col0_sys_hits) >= max(3, (len(col0_vals) + 1) // 2):
            metric_desc = (
                f"caption metric {cap_metric_key} ({cap_metric_phrase!r})"
                if cap_metric_key
                else f"{col_metric_hits}/{len(col_leafs)} column headers resolve to metrics"
            )
            return {
                "shape": "systems_in_rows",
                "reason": (
                    f"{metric_desc}; {len(col0_sys_hits)}/{len(col0_vals)} row labels match known systems"
                ),
                "caption_metric": cap_metric_key,
                "caption_metric_phrase": cap_metric_phrase,
                "fixed_system": None,
                "stub_headers": stub_headers,
                "stub_cols": stub_cols,
                "sys_stub_pos": 0,
                "row_stubs": stub_info["row_stubs"],
                "matched_caption_systems": [],
                "context_metrics": context_metrics,
            }
        return {
            "shape": "refused",
            "reason": (
                f"row_axis_not_identified: stub header {stub_headers!r} has no system-axis word "
                f"and caption matched {len(cap_sys)} system(s) ({cap_sys})"
            ),
            "caption_metric": None,
            "fixed_system": None,
            "stub_headers": stub_headers,
            "stub_cols": stub_cols,
            "sys_stub_pos": None,
            "row_stubs": stub_info["row_stubs"],
            "matched_caption_systems": cap_sys,
        }

    if metric_axis == "rows":
        if col_axis_has_word:
            metric_desc = (
                f"caption metric {cap_metric_key} ({cap_metric_phrase!r})"
                if cap_metric_key
                else f"transposed table: {row_metric_hits}/{len(row_labels)} row labels resolve to metrics"
            )
            return {
                "shape": "systems_in_columns",
                "reason": f"{metric_desc}; column group header identifies system columns",
                "caption_metric": cap_metric_key,
                "caption_metric_phrase": cap_metric_phrase,
                "fixed_system": None,
                "stub_headers": stub_headers,
                "stub_cols": stub_cols,
                "sys_stub_pos": None,
                "row_stubs": stub_info["row_stubs"],
                "matched_caption_systems": [],
                "context_metrics": context_metrics,
            }
        cap_sys = _match_caption_systems(caption, list(paper_system_labels))
        known_norm = known_systems_norm or frozenset(
            _normalise_key(_strip_footnote_marks(l)) for l in paper_system_labels if l and l.strip()
        )
        paper_system_cols = _labels_that_are_systems(col_leafs, paper_system_labels)
        store_system_cols = _labels_that_are_systems(col_leafs, known_norm, prenormalised=True)
        col_leaf_labels = _non_numeric_stub_labels(col_leafs)
        # Two columns that are systems of this paper are enough. Names matched against the whole store
        # need the same majority the row path asks for, since a store name can also be a dataset or condition.
        if len(paper_system_cols) >= 2:
            system_cols, system_cols_source = paper_system_cols, "paper systems"
        elif len(col_leaf_labels) >= 3 and len(store_system_cols) >= max(3, (len(col_leaf_labels) + 1) // 2):
            system_cols, system_cols_source = store_system_cols, "known systems"
        else:
            system_cols, system_cols_source = [], ""
        col_group_headers = list(dict.fromkeys(h for h in col_parent_headers if h and h.strip()))
        if len(cap_sys) == 1:
            conflict = _condition_axis_conflict_detail(
                axis_name="column",
                cap_system=cap_sys[0],
                axis_labels=col_leafs,
                axis_headers=col_group_headers,
                caption=caption,
                paper_system_labels=paper_system_labels,
                known_norm=known_norm,
            )
            if conflict:
                return {
                    "shape": "refused",
                    "reason": (
                        f"column_axis_not_identified: the caption names {cap_sys[0]!r} {conflict}, so the columns "
                        "cannot be read as conditions of the parent system"
                    ),
                    "caption_metric": None,
                    "fixed_system": None,
                    "stub_headers": stub_headers,
                    "stub_cols": stub_cols,
                    "sys_stub_pos": None,
                    "row_stubs": stub_info["row_stubs"],
                    "matched_caption_systems": cap_sys,
                }
        if len(cap_sys) != 1 and len(system_cols) >= 2:
            return {
                "shape": "systems_in_columns",
                "reason": (
                    f"transposed table: {row_metric_hits}/{len(row_labels)} row labels resolve to metrics; "
                    f"{len(system_cols)}/{len(col_leafs)} column headers match {system_cols_source}"
                ),
                "caption_metric": cap_metric_key,
                "caption_metric_phrase": cap_metric_phrase,
                "fixed_system": None,
                "stub_headers": stub_headers,
                "stub_cols": stub_cols,
                "sys_stub_pos": None,
                "row_stubs": stub_info["row_stubs"],
                "matched_caption_systems": [],
                "context_metrics": context_metrics,
            }
        if len(cap_sys) == 1:
            return {
                "shape": "conditions_in_columns",
                "reason": (
                    f"transposed table: {row_metric_hits}/{len(row_labels)} row labels resolve to metrics; "
                    f"column group header has no system-axis word and caption names one system {cap_sys[0]!r}"
                ),
                "caption_metric": cap_metric_key,
                "caption_metric_phrase": cap_metric_phrase,
                "fixed_system": cap_sys[0],
                "stub_headers": stub_headers,
                "stub_cols": stub_cols,
                "sys_stub_pos": None,
                "row_stubs": stub_info["row_stubs"],
                "matched_caption_systems": cap_sys,
                "context_metrics": context_metrics,
            }
        return {
            "shape": "refused",
            "reason": (
                f"column_axis_not_identified: column headers {col_paths!r} have no system-axis group word "
                f"and caption matched {len(cap_sys)} system(s) ({cap_sys})"
            ),
            "caption_metric": None,
            "fixed_system": None,
            "stub_headers": stub_headers,
            "stub_cols": stub_cols,
            "sys_stub_pos": None,
            "row_stubs": stub_info["row_stubs"],
            "matched_caption_systems": cap_sys,
        }

    if sys_stub_pos is None and col_metric_hits == 0 and row_metric_hits == 0 and not col_axis_has_word:
        if len(cap_metrics) == 1 and cap_metric_key is not None:
            row_stubs_dict = stub_info["row_stubs"]
            if len(stub_cols) >= 2:
                clean_cols = [c for c in col_leafs if c and not _is_non_result_col(c)]
                leaf_sys_hits = _labels_that_are_systems(clean_cols, known_systems_norm, prenormalised=True)
                if len(clean_cols) >= 2 and len(leaf_sys_hits) >= max(2, (len(clean_cols) + 1) // 2):
                    c0_list = [vals[0].strip() for vals in row_stubs_dict.values() if vals and vals[0].strip()]
                    c0_repeats = len(c0_list) > len(set(c0_list))
                    if c0_repeats:
                        for sc in range(1, len(stub_cols)):
                            sc_vals = _non_numeric_stub_labels(
                                [vals[sc] for vals in row_stubs_dict.values() if sc < len(vals)]
                            )
                            sc_hits = _labels_that_are_systems(sc_vals, known_systems_norm, prenormalised=True)
                            if len(sc_vals) >= 2 and len(sc_hits) >= 2 and len(set(sc_vals)) >= len(set(c0_list)):
                                return {
                                    "shape": "systems_in_rows_and_columns",
                                    "reason": (
                                        f"caption metric {cap_metric_key} ({cap_metric_phrase!r}); "
                                        f"2D system matrix combining stub column {sc} with {len(leaf_sys_hits)}/{len(clean_cols)} system columns"
                                    ),
                                    "caption_metric": cap_metric_key,
                                    "caption_metric_phrase": cap_metric_phrase,
                                    "fixed_system": None,
                                    "stub_headers": stub_headers,
                                    "stub_cols": stub_cols,
                                    "sys_stub_pos": sc,
                                    "row_stubs": row_stubs_dict,
                                    "matched_caption_systems": [],
                                }

            data_col_paths = stub_info.get("data_col_paths")
            if data_col_paths is None:
                data_col_paths = col_paths
            # Keep non-result columns excluded, but keep unplaced (blank-header) columns in the denominator.
            candidate_data_paths = [
                p for p in data_col_paths if not (p and p[0].strip() and _is_non_result_col(p[0]))
            ]
            rep_leaf_keys = _repeated_leaf_keys(candidate_data_paths)
            col_sys_labels = [_column_system_and_cond(p, known_systems_norm, rep_leaf_keys)[0] for p in candidate_data_paths]
            non_blank_sys_labels = [lbl for lbl in col_sys_labels if lbl and not _is_non_result_row(lbl)]
            col_sys_hits = _labels_that_are_systems(non_blank_sys_labels, known_systems_norm, prenormalised=True)
            header_bad_reason = _caption_metric_header_problem(
                stub_info=stub_info,
                stub_headers=stub_headers,
                data_col_paths=candidate_data_paths,
                known_or_generic_norm=known_systems_norm | generic_keys,
            )
            has_blank_data_col = any(not any(str(x).strip() for x in p) for p in candidate_data_paths)
            if (
                len(candidate_data_paths) >= 2 and len(col_sys_hits) >= max(2, (len(candidate_data_paths) + 1) // 2)
            ) or (has_blank_data_col and len(col_sys_hits) >= 2):
                if header_bad_reason:
                    return {
                        "shape": "refused",
                        "reason": f"blank_or_shifted_header_row: {header_bad_reason}",
                        "caption_metric": None,
                        "fixed_system": None,
                        "stub_headers": stub_headers,
                        "stub_cols": stub_cols,
                        "sys_stub_pos": None,
                        "row_stubs": row_stubs_dict,
                        "matched_caption_systems": [],
                    }
                filled_stubs = stub_info.get("filled_row_stubs") or row_stubs_dict
                stub_problem = _caption_metric_stub_problem(
                    stub_headers=stub_headers,
                    stub_cols=stub_cols,
                    row_stubs=row_stubs_dict,
                    filled_row_stubs=filled_stubs,
                    metric_labels=metric_labels,
                    context_metrics=context_metrics,
                    caption=caption,
                    known_or_generic_norm=known_systems_norm | generic_keys,
                )
                if stub_problem:
                    return {
                        "shape": "refused",
                        "reason": f"row_axis_not_identified: {stub_problem}",
                        "caption_metric": None,
                        "fixed_system": None,
                        "stub_headers": stub_headers,
                        "stub_cols": stub_cols,
                        "sys_stub_pos": None,
                        "row_stubs": row_stubs_dict,
                        "matched_caption_systems": [],
                    }
                return {
                    "shape": "systems_in_columns",
                    "reason": (
                        f"caption metric {cap_metric_key} ({cap_metric_phrase!r}); "
                        f"{len(col_sys_hits)}/{len(candidate_data_paths)} column headers match known systems"
                    ),
                    "caption_metric": cap_metric_key,
                    "caption_metric_phrase": cap_metric_phrase,
                    "fixed_system": None,
                    "stub_headers": stub_headers,
                    "stub_cols": stub_cols,
                    "sys_stub_pos": None,
                    "row_stubs": filled_stubs,
                    "row_sections": stub_info.get("row_sections") or {},
                    "repeated_leaf_keys": rep_leaf_keys,
                    "matched_caption_systems": [],
                }

    if NON_RESULT_TABLE_CAPTION_RE.search(caption) or (
        col_non_result > 0 and col_non_result == len(col_leafs)
    ) or (row_non_result > 0 and row_non_result == len(row_labels)):
        return {
            "shape": "refused",
            "reason": "non_result_table: dataset composition, counts, or hyperparameters with no metric axis",
            "caption_metric": None,
            "fixed_system": None,
            "stub_headers": stub_headers,
            "stub_cols": stub_cols,
            "sys_stub_pos": None,
            "row_stubs": stub_info["row_stubs"],
            "matched_caption_systems": [],
        }

    return {
        "shape": "refused",
        "reason": f"no_metric_axis: 0/{len(col_leafs)} column metric hits, 0/{len(row_labels)} row metric hits",
        "caption_metric": None,
        "fixed_system": None,
        "stub_headers": stub_headers,
        "stub_cols": stub_cols,
        "sys_stub_pos": None,
        "row_stubs": stub_info["row_stubs"],
        "matched_caption_systems": [],
    }


def _build_configuration_record(
    *,
    config_id: str,
    label: str,
    source_id: str,
    locator: str,
    parent_model_id: str | None = None,
) -> dict[str, Any]:
    desc = (
        f"{label}; configuration evaluated under the table settings with settings beyond the label unextracted."
        if parent_model_id
        else f"{label}; settings beyond the label are not extracted."
    )
    links = [{"relation": "configuration_of", "target_id": parent_model_id}] if parent_model_id else []
    return {
        "id": config_id,
        "kind": "configuration",
        "name": label[:500],
        "description": desc,
        "status": "needs_review",
        "facets": {},
        "source_ids": [source_id],
        "links": links,
        "attributes": {
            "configuration_type": "reported_configuration",
            "promoted_by": "kb/promote.py",
            "reported_name": label,
            "provenance_note": f"System label read from {locator}.",
            "source_locator": locator,
            "missing_metadata": {
                "checkpoint_revision": {"reason": "unextracted"},
                "parameters": {"reason": "unextracted"},
            },
        },
    }


def _build_protocol_record(
    *,
    proto_id: str,
    source_id: str,
    table_index: int,
    table_label: str,
    caption: str,
    condition: str,
    metric_headers: list[str],
    table_locator: str,
) -> dict[str, Any]:
    title_base = table_label or f"Table {table_index + 1}"
    head_desc = ", ".join(metric_headers)
    parts = [p for p in [caption.strip(), f"Condition: {condition}" if condition else "", f"Columns: {head_desc}" if head_desc else ""] if p]
    procedure_summary = "; ".join(parts) if parts else f"{title_base} evaluation protocol"
    short_caption = caption.strip()
    if short_caption:
        raw_name = f"{title_base}: {short_caption}"
        if condition:
            raw_name += f" ({condition})"
    elif condition:
        raw_name = f"{title_base}: {condition}"
    else:
        raw_name = title_base
    name = raw_name[:500]
    pipeline_meta: dict[str, Any] = {
        "created_from": "single_table",
        "matched_to_shared_task": False,
        "source_id": source_id,
        "table_index": table_index,
    }
    if table_label:
        pipeline_meta["table_label"] = table_label
    if condition:
        pipeline_meta["condition"] = condition

    desc_text = procedure_summary
    if len(desc_text) > 180:
        desc_text = desc_text[:177].rsplit(" ", 1)[0].rstrip(".,;:") + "."
    elif not desc_text.endswith("."):
        desc_text = desc_text.rstrip(".,;:") + "."

    return {
        "id": proto_id,
        "kind": "protocol",
        "name": name,
        "description": desc_text,
        "status": "needs_review",
        "facets": {},
        "source_ids": [source_id],
        "links": [],
        "attributes": {
            "promoted_by": "kb/promote.py",
            "protocol": procedure_summary,
            "pipeline_table": pipeline_meta,
            "source_locator": table_locator,
            "task_link_exemption": (
                "Created automatically by kb/promote.py from one table; "
                "not matched to any shared task."
            ),
        },
    }


def _build_dataset_subset_record(
    *,
    source_key: str,
    source_id: str,
    table_index: int,
    table_label: str,
    caption: str,
    condition: str,
    table_locator: str,
) -> dict[str, Any]:
    digest = hashlib.sha256(f"{source_key}\u0000{table_index}\u0000{condition}".encode("utf-8")).hexdigest()[:16]
    ds_id = f"dataset-subset-{digest}"
    label_base = table_label or f"Table {table_index + 1}"
    raw_name = f"{label_base}: {condition}" if condition else (caption.strip() or label_base)
    return {
        "id": ds_id,
        "kind": "dataset_subset",
        "name": raw_name[:500],
        "description": f"Source-defined evaluation cohort for {raw_name[:300].rstrip('.')}.",
        "status": "needs_review",
        "facets": {},
        "source_ids": [source_id],
        "links": [],
        "attributes": {
            "promoted_by": "kb/promote.py",
            "source_locator": table_locator,
            "missing_metadata": {"split_manifest": {"reason": "unextracted"}},
        },
    }


def _validate_records_python(
    records: list[dict[str, Any]],
    *,
    valid_metrics: set[str],
    valid_units: set[str],
    valid_directions: set[str],
    valid_origins: set[str],
    valid_missingness: set[str],
    metric_directions: dict[str, str],
    existing_ids: set[str],
) -> list[str]:
    problems: list[str] = []
    seen_ids: set[str] = set()
    by_id: dict[str, dict[str, Any]] = {}
    seen_eval_metrics: dict[tuple[str, str, tuple[str, ...]], str] = {}
    for rec in records:
        rid = rec["id"]
        if rid in seen_ids:
            problems.append(f"{rid}: duplicate ID inside batch")
        seen_ids.add(rid)
        by_id[rid] = rec
        if not ID_RE.match(rid) or len(rid) > 255:
            problems.append(f"{rid}: invalid record ID")
        if not isinstance(rec.get("name"), str) or not (1 <= len(rec["name"].strip()) <= 500):
            problems.append(f"{rid}: invalid record name length")
        if rec.get("status") != "needs_review":
            problems.append(f"{rid}: expected status needs_review")
        if not rec.get("source_ids"):
            problems.append(f"{rid}: missing source_ids")
        attrs = rec.get("attributes") or {}
        for k, v in attrs.items():
            if v is None and k != "numeric_value":
                problems.append(f"{rid}: null attribute {k} would trigger C13")
        mm = attrs.get("missing_metadata")
        if isinstance(mm, dict):
            for mk, mv in mm.items():
                if mk in attrs:
                    problems.append(f"{rid}: {mk} has both value and missing_metadata")
                if not isinstance(mv, dict) or mv.get("reason") not in valid_missingness:
                    problems.append(f"{rid}: invalid missingness reason for {mk}")
        if rec["kind"] == "configuration":
            desc = rec.get("description", "")
            for pat in DISALLOWED_DESC_PATTERNS:
                if pat.search(desc):
                    problems.append(f"{rid}: description failed placeholder/provenance check")
        elif rec["kind"] == "protocol":
            lks = rec.get("links") or []
            if not any(l["relation"] in ("evaluates_task", "part_of", "parent") for l in lks):
                if not attrs.get("task_link_exemption") or not attrs.get("pipeline_table"):
                    problems.append(f"{rid}: unlinked protocol missing task_link_exemption or pipeline_table")
        elif rec["kind"] == "evaluation":
            if attrs.get("origin") not in valid_origins:
                problems.append(f"{rid}: invalid evaluation origin {attrs.get('origin')!r}")
            if not isinstance(attrs.get("comparison"), dict):
                problems.append(f"{rid}: evaluation missing comparison object")
            rels = collections.Counter(l["relation"] for l in (rec.get("links") or []))
            for role in ("system", "assessment", "data"):
                if rels[role] != 1:
                    problems.append(f"{rid}: evaluation needs 1 {role} link (got {rels[role]})")
        elif rec["kind"] == "result":
            m = attrs.get("metric")
            d = attrs.get("metric_direction")
            u = attrs.get("unit")
            nv = attrs.get("numeric_value")
            pv = attrs.get("printed_value")
            if m not in valid_metrics:
                problems.append(f"{rid}: metric {m!r} not in metric.ttl")
            if d not in valid_directions:
                problems.append(f"{rid}: direction {d!r} not in direction.ttl")
            decl = metric_directions.get(m)
            if decl and decl != "unknown" and d != decl:
                problems.append(f"{rid}: metric {m} declares direction {decl} but result has {d}")
            if u not in valid_units:
                problems.append(f"{rid}: unit {u!r} not in unit.ttl")
            if m in RESOURCE_METRICS and u == "unitless":
                problems.append(f"{rid}: resource metric {m!r} must not be promoted as 'unitless'")
            if not isinstance(pv, str) or not pv:
                problems.append(f"{rid}: empty printed_value")
            if nv is not None and (not isinstance(nv, str) or not DECIMAL_RE.match(nv)):
                problems.append(f"{rid}: invalid numeric_value {nv!r}")
            if not _is_valid_span(attrs.get("span")):
                problems.append(f"{rid}: invalid or missing span")
            if not isinstance(attrs.get("candidate_id"), str) or not attrs["candidate_id"]:
                problems.append(f"{rid}: missing candidate_id")
            eval_links = [l for l in (rec.get("links") or []) if l["relation"] == "evaluation"]
            if len(eval_links) != 1 or eval_links[0]["target_id"] not in (set(by_id) | existing_ids):
                problems.append(f"{rid}: result evaluation link invalid")
            if len(eval_links) == 1 and isinstance(m, str) and m:
                cond_sig = (
                    str(attrs.get("metric_qualifier") or "").strip(),
                    str(attrs.get("aggregation") or "").strip(),
                    canonical_dumps(attrs["scoring_conditions"]) if "scoring_conditions" in attrs else "",
                    str(attrs.get("conditioning") or "").strip(),
                    str(attrs.get("split") or "").strip(),
                    str(attrs.get("seed") or "").strip(),
                    str(attrs.get("label_scope") or "").strip(),
                    str(attrs.get("criterion") or "").strip(),
                    str(attrs.get("metric_implementation") or "").strip(),
                )
                em_key = (eval_links[0]["target_id"], m, cond_sig)
                if em_key in seen_eval_metrics:
                    problems.append(
                        f"{rid}: duplicate active result on {eval_links[0]['target_id']} for metric {m!r} "
                        f"and condition (already {seen_eval_metrics[em_key]})"
                    )
                else:
                    seen_eval_metrics[em_key] = rid
    return problems


def insert_records_into_db(
    conn: sqlite3.Connection,
    root: Path,
    records: list[dict[str, Any]],
    *,
    paper_source_ids: set[str] = frozenset(),
) -> None:
    """Insert promoted records into an open SQLite DB (audit/test helper only; never writes store files)."""
    known = {"id", "kind", "name", "description", "status", "facets", "source_ids", "links", "attributes"}
    inserts = {
        table: f"INSERT INTO {table} (id, {', '.join(c for _, c, _ in cols)}) VALUES (?{', ?' * len(cols)})"
        for table, cols in kb_migrate.COLUMNS.items()
    }
    existing_db_ids = {r[0] for r in conn.execute("SELECT id FROM record").fetchall()}
    to_insert = list(records)
    sources_file = root / "data" / "entities" / "sources.jsonl"
    if paper_source_ids and sources_file.is_file():
        for line in sources_file.read_text("utf-8").splitlines():
            if not line.strip():
                continue
            srec = json.loads(line)
            if srec.get("id") in paper_source_ids and srec["id"] not in existing_db_ids:
                to_insert.append(srec)

    for r in to_insert:
        if r["id"] in existing_db_ids:
            continue
        existing_db_ids.add(r["id"])
        attrs = r.get("attributes") or {}
        table = kb_migrate.TABLE_OF[r["kind"]]
        mapped = {a for a, _, _ in kb_migrate.COLUMNS[table]}
        extra = {k: v for k, v in attrs.items() if k not in mapped}
        top_extra = {k: v for k, v in r.items() if k not in known}
        conn.execute(
            "INSERT INTO record VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                r["id"],
                r["kind"],
                r.get("name"),
                r.get("description"),
                r.get("status"),
                kb_migrate.dumps(r["facets"]) if "facets" in r else None,
                kb_migrate.dumps(list(attrs)),
                kb_migrate.dumps(extra),
                kb_migrate.dumps(top_extra) if top_extra else None,
            ),
        )
        row = [r["id"]]
        for attr, _, sql in kb_migrate.COLUMNS[table]:
            val = attrs.get(attr)
            if attr not in attrs:
                row.append(None)
            elif sql == "JSON" or not isinstance(val, (str, int)) or isinstance(val, bool) or (sql == "INTEGER") != isinstance(val, int):
                row.append("\x00" + kb_migrate.dumps(val))
            else:
                row.append(val)
        conn.execute(inserts[table], row)
        conn.executemany(
            "INSERT INTO record_source VALUES (?, ?, ?)",
            [(r["id"], i, s) for i, s in enumerate(r.get("source_ids") or [])],
        )
        conn.executemany(
            "INSERT INTO link VALUES (?, ?, ?, ?, ?)",
            [
                (
                    r["id"],
                    i,
                    lk["relation"],
                    lk["target_id"],
                    kb_migrate.dumps({k: v for k, v in lk.items() if k not in ("relation", "target_id")}) or None,
                )
                for i, lk in enumerate(r.get("links") or [])
            ],
        )
    conn.execute("DELETE FROM source_study")
    conn.execute("DELETE FROM study")
    conn.execute("DROP INDEX IF EXISTS observation_evaluation")
    conn.execute("DROP INDEX IF EXISTS evaluation_system")
    conn.execute("DROP INDEX IF EXISTS evaluation_assessment")
    conn.execute("DROP VIEW IF EXISTS observation_v")
    conn.commit()
    kb_migrate.derive(conn)
    conn.commit()


def _run_batch_audit(
    db_path: Path,
    root: Path,
    records: list[dict[str, Any]],
    *,
    paper_source_ids: set[str] = frozenset(),
) -> dict[str, Any]:
    """Apply promoted batch records on a temporary copy of kb.sqlite and run kb/audit.py."""
    before_conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        before_results = kb_audit.run_audits(before_conn, root)
    finally:
        before_conn.close()

    with tempfile.TemporaryDirectory(prefix="promote-audit-") as tmp_dir:
        tmp_db = Path(tmp_dir) / "audit.sqlite"
        shutil.copy2(db_path, tmp_db)
        conn = sqlite3.connect(tmp_db)
        try:
            insert_records_into_db(conn, root, records, paper_source_ids=paper_source_ids)
            after_results = kb_audit.run_audits(conn, root)
        finally:
            conn.close()

    def finding_sigs(results: list[kb_audit.AuditResult]) -> dict[str, tuple[str, dict[tuple[str, tuple[str, ...]], dict[str, Any]]]]:
        out = {}
        for res in results:
            sigs = {(f.rule, tuple(f.record_ids)): {"rule": f.rule, "record_ids": f.record_ids, "action": f.action} for f in res.findings}
            out[res.audit_id] = (res.status, sigs)
        return out

    b_map = finding_sigs(before_results)
    a_map = finding_sigs(after_results)
    new_findings: dict[str, list[dict[str, Any]]] = {}
    batch_ids = {r["id"] for r in records}
    for aid in sorted(a_map):
        a_status, a_sigs = a_map[aid]
        _, b_sigs = b_map.get(aid, ("not checked", {}))
        added = [v for k, v in sorted(a_sigs.items()) if k not in b_sigs and (set(v["record_ids"]) & batch_ids)]
        if added:
            new_findings[aid] = added

    return {
        "checked": True,
        "new_findings": new_findings,
        "statuses": {aid: a_map[aid][0] for aid in sorted(a_map)},
    }


def promote(
    ingest_dir: str | Path,
    *,
    out_dir: str | Path | None = None,
    root: str | Path = ".",
    db_path: str | Path | None = None,
    store_commit: str | None = None,
    use_label_stage: bool | None = None,
    replies_path: str | Path | None = None,
    label_cache_dir: str | Path | None = None,
    run_audit: bool = True,
) -> dict[str, Any]:
    ingest_path = Path(ingest_dir).resolve()
    out_path = Path(out_dir).resolve() if out_dir is not None else ingest_path
    out_path.mkdir(parents=True, exist_ok=True)
    root_path = Path(root).resolve()

    ingest_receipt = json.loads((ingest_path / "ingest.json").read_text("utf-8"))
    cand_lines = (ingest_path / "candidates.jsonl").read_text("utf-8").splitlines()
    candidates = [json.loads(line) for line in cand_lines if line.strip()]

    study_key = ingest_receipt["study_key"]
    source_by_id = {s["source_id"]: s for s in ingest_receipt.get("sources") or []}
    paper_source_ids = set(source_by_id.keys())
    commit = store_commit or git_head_commit(root_path)

    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    fixture_replies: dict[str, Any] = {}
    if replies_path is not None:
        fixture_replies = json.loads(Path(replies_path).read_text("utf-8"))

    if use_label_stage is False:
        label_enabled = False
        label_skip_reason = "disabled_by_flag"
    elif fixture_replies:
        label_enabled = True
        label_skip_reason = "replies_fixture"
    elif api_key:
        label_enabled = True
        label_skip_reason = "api_key_present"
    elif use_label_stage is True:
        label_enabled = False
        label_skip_reason = "no_api_key_in_environment"
    else:
        label_enabled = False
        label_skip_reason = "no_api_key_in_environment"

    cache_dir = Path(label_cache_dir) if label_cache_dir else (root_path / "data" / "archive" / "cache" / "promote-labels")
    label_model = os.environ.get("REWIRE_LABEL_MODEL", DEFAULT_LABEL_MODEL)

    metric_labels, metric_directions = _load_metric_vocab()
    unit_labels = kb_extract.load_scheme_labels("unit", REPO_ROOT)
    valid_metrics = _load_valid_concepts("metric")
    valid_units = _load_valid_concepts("unit")
    valid_directions = _load_valid_concepts("direction")
    valid_origins = _load_valid_concepts("origin")
    valid_missingness = _load_valid_concepts("missingness")

    table_grids = _load_table_grids(ingest_receipt, root_path)

    store = StoreIndex(root_path, Path(db_path).resolve() if db_path else None, study_key)
    try:
        table_groups: dict[tuple[str, str, int, str, str], list[dict[str, Any]]] = collections.OrderedDict()
        for c in candidates:
            anc = c.get("anchor") or {}
            key = (
                c["source_id"],
                str(anc.get("kind", "table")),
                int(anc.get("index", 0)),
                str(anc.get("label", "")),
                str(anc.get("caption", "")),
            )
            table_groups.setdefault(key, []).append(c)

        # Pass 1: classify tables with declared axis header words or known store systems.
        generic_keys = _generic_system_keys()
        known_store_systems = frozenset(
            lbl
            for lbl in store.canonical_system_labels
            if _lookup_metric(metric_labels, lbl) is None and lbl not in generic_keys
        )
        pass1_stubs: dict[tuple[str, str, int, str, str], dict[str, Any]] = {}
        pass1_shapes: dict[tuple[str, str, int, str, str], dict[str, Any]] = {}
        paper_system_labels: list[str] = []
        seen_sys_norm: set[str] = set()
        for tkey, rows in table_groups.items():
            source_id, anchor_kind, table_index, _, _ = tkey
            gtable = table_grids.get((source_id, anchor_kind, table_index))
            s_stub = _table_stub_info(rows, grid_table=gtable, metric_labels=metric_labels)
            pass1_stubs[tkey] = s_stub
            s_info = _classify_table_shape(
                rows,
                metric_labels=metric_labels,
                grid_table=gtable,
                store_system_labels=known_store_systems,
                stub_info=s_stub,
                known_systems_norm=known_store_systems,
            )
            pass1_shapes[tkey] = s_info
            shape1 = s_info["shape"]
            if shape1 == "systems_in_rows":
                sys_pos = s_info["sys_stub_pos"]
                row_stubs = s_info["row_stubs"]
                for r in rows:
                    r_idx = _cand_row_0(r)
                    vals = row_stubs.get(r_idx, [r.get("row_label", "")]) if r_idx is not None else [r.get("row_label", "")]
                    if sys_pos is not None and sys_pos < len(vals):
                        lbl = _strip_footnote_marks(vals[sys_pos])
                    else:
                        lbl = _strip_footnote_marks(r.get("row_label") or "")
                    if lbl and not _is_non_result_row(lbl) and _normalise_key(lbl) not in seen_sys_norm:
                        seen_sys_norm.add(_normalise_key(lbl))
                        paper_system_labels.append(lbl)
            elif shape1 == "systems_in_columns":
                cap_met1 = s_info.get("caption_metric")
                rep1 = s_info.get("repeated_leaf_keys") or frozenset()
                for r in rows:
                    levels = kb_extract.heading_levels(r.get("column_header") or [])
                    lbl = (
                        _column_system_and_cond(levels, known_store_systems, rep1)[0]
                        if cap_met1 is not None
                        else (_strip_footnote_marks(levels[0].strip()) if levels else "")
                    )
                    if lbl and not _is_non_result_col(lbl) and _normalise_key(lbl) not in seen_sys_norm:
                        seen_sys_norm.add(_normalise_key(lbl))
                        paper_system_labels.append(lbl)

        # Pass 2: resolve condition tables whose caption names one system from Pass 1 or new system matrices.
        all_known_systems_norm = known_store_systems | frozenset(seen_sys_norm)
        table_shapes: dict[tuple[str, str, int, str, str], dict[str, Any]] = {}
        for tkey, rows in table_groups.items():
            s_info = pass1_shapes[tkey]
            if s_info["shape"] == "refused" and (
                s_info["reason"].startswith("row_axis_not_identified")
                or s_info["reason"].startswith("column_axis_not_identified")
                or s_info["reason"].startswith("no_metric_axis")
            ):
                source_id, anchor_kind, table_index, _, _ = tkey
                s_info = _classify_table_shape(
                    rows,
                    metric_labels=metric_labels,
                    grid_table=table_grids.get((source_id, anchor_kind, table_index)),
                    paper_system_labels=paper_system_labels,
                    store_system_labels=known_store_systems,
                    stub_info=pass1_stubs[tkey],
                    known_systems_norm=all_known_systems_norm,
                )
            table_shapes[tkey] = s_info

        # Refuse unsectioned tables within the same source that share identical label and caption
        # with overlapping columns and unsectioned rows (for example split section halves whose
        # distinguishing section banners were omitted). Vertical and horizontal continuations remain intact.
        by_src_title: dict[tuple[str, str, str], list[tuple[str, str, int, str, str]]] = collections.defaultdict(list)
        for tkey in table_groups:
            sid, _, _, lbl_t, cap_t = tkey
            if lbl_t.strip() or cap_t.strip():
                by_src_title[(sid, lbl_t.strip(), cap_t.strip())].append(tkey)
        for (_sid, lbl_t, _cap_t), tkeys_same in by_src_title.items():
            if len(tkeys_same) < 2:
                continue
            unsec_rowsets: dict[tuple[str, str, int, str, str], set[tuple[str, ...]]] = {}
            colsets: dict[tuple[str, str, int, str, str], set[tuple[str, ...]]] = {}
            for tk in tkeys_same:
                sh = table_shapes[tk]
                rs = (
                    sh.get("row_stubs")
                    or pass1_stubs[tk].get("filled_row_stubs")
                    or pass1_stubs[tk].get("row_stubs")
                    or {}
                )
                rsec = sh.get("row_sections") or pass1_stubs[tk].get("row_sections") or {}
                rset: set[tuple[str, ...]] = set()
                cset: set[tuple[str, ...]] = set()
                for cand in table_groups[tk]:
                    lvls = kb_extract.heading_levels(cand.get("column_header") or [])
                    if lvls:
                        cset.add(tuple(_normalise_key(p) for p in lvls if p and p.strip()))
                    ri = _cand_row_0(cand)
                    svals = rs.get(ri, [cand.get("row_label", "")]) if ri is not None else [cand.get("row_label", "")]
                    sec = (rsec.get(ri) or "").strip() if ri is not None else ""
                    if not sec:
                        row_tup = tuple(
                            _normalise_key(v)
                            for v in svals
                            if v and v.strip() and v.strip() not in ("-", "–", "—", "n/a", "N/A", "na", "NA")
                        )
                        if row_tup:
                            rset.add(row_tup)
                unsec_rowsets[tk] = rset
                colsets[tk] = cset
            colliding: set[tuple[str, str, int, str, str]] = set()
            for i_a in range(len(tkeys_same)):
                for i_b in range(i_a + 1, len(tkeys_same)):
                    tk_a, tk_b = tkeys_same[i_a], tkeys_same[i_b]
                    if table_shapes[tk_a]["shape"] == "refused" and table_shapes[tk_b]["shape"] == "refused":
                        continue
                    row_ov = unsec_rowsets[tk_a] & unsec_rowsets[tk_b]
                    col_ov = colsets[tk_a] & colsets[tk_b]
                    has_row_ov = len(row_ov) >= 2 or (
                        len(row_ov) == 1 and unsec_rowsets[tk_a] == unsec_rowsets[tk_b]
                    )
                    has_col_ov = len(col_ov) >= 2 or (
                        len(col_ov) == 1 and colsets[tk_a] == colsets[tk_b]
                    )
                    if has_row_ov and has_col_ov:
                        colliding.add(tk_a)
                        colliding.add(tk_b)
            title_lbl = lbl_t or _cap_t
            for tk in colliding:
                if table_shapes[tk]["shape"] == "refused":
                    continue
                table_shapes[tk] = {
                    **table_shapes[tk],
                    "shape": "refused",
                    "reason": f"ambiguous_duplicate_table_without_section: multiple tables in {title_lbl!r} share label, caption, and row keys without a distinguishing section banner",
                }

        records_by_id: dict[str, dict[str, Any]] = {}
        used_configs: dict[str, dict[str, Any]] = {}
        suggestions_by_config: dict[str, list[dict[str, Any]]] = {}
        seen_eval_metrics: set[tuple[str, str, str]] = set()
        table_reports: list[dict[str, Any]] = []
        label_calls = 0
        label_cache_hits = 0
        proto_reused_events = 0
        proto_created_ids: set[str] = set()
        ds_created_ids: set[str] = set()
        eval_created_ids: set[str] = set()
        results_emitted = 0

        totals = {
            "tables_seen": len(table_groups),
            "tables_promoted": 0,
            "tables_refused": 0,
            "candidate_cells": len(candidates),
            "kept_cells": 0,
            "excluded_cells": 0,
            "already_in_store_cells": 0,
            "records": 0,
            "configurations_new": 0,
            "configurations_reused": 0,
            "systems_resolved": 0,
            "systems_suggestions": 0,
            "needs_parent": 0,
            "protocols_created": 0,
            "protocols_reused": 0,
            "dataset_subsets_created": 0,
            "evaluations_created": 0,
            "results_created": 0,
        }

        for tkey, rows in table_groups.items():
            source_id, anchor_kind, table_index, t_label, caption = tkey
            src_info = source_by_id.get(source_id)
            if src_info is None:
                raise ValueError(f"Candidate references unknown source_id {source_id} not in ingest.json")
            source_key = src_info["source_key"]

            shape_info = table_shapes[tkey]
            shape = shape_info["shape"]
            caption_metric = shape_info["caption_metric"]
            caption_metric_phrase = shape_info.get("caption_metric_phrase")
            context_metrics = shape_info.get("context_metrics") or frozenset()
            fixed_system = shape_info.get("fixed_system")
            stub_headers = shape_info.get("stub_headers") or []
            stub_cols = shape_info.get("stub_cols") or [0]
            sys_stub_pos = shape_info.get("sys_stub_pos")
            row_stubs = shape_info.get("row_stubs") or {}
            row_sections = shape_info.get("row_sections") or {}
            repeated_leaf_keys = shape_info.get("repeated_leaf_keys") or frozenset()

            if shape == "refused":
                totals["tables_refused"] += 1
                totals["excluded_cells"] += len(rows)
                table_reports.append(
                    {
                        "source_id": source_id,
                        "table_index": table_index,
                        "label": t_label,
                        "caption": caption,
                        "stub_header": stub_headers,
                        "matched_caption_systems": shape_info.get("matched_caption_systems", []),
                        "shape": "refused",
                        "shape_reason": shape_info["reason"],
                        "systems_resolved": [],
                        "systems_new": [],
                        "system_suggestions": [],
                        "protocols": [],
                        "kept_cells": [],
                        "already_in_store": [],
                        "excluded_cells": [
                            {
                                "candidate_id": r["candidate_id"],
                                "row_label": r.get("row_label", ""),
                                "column_header": r.get("column_header", []),
                                "printed_value": r.get("printed_value", ""),
                                "reason": shape_info["reason"],
                            }
                            for r in rows
                        ],
                        "totals": {"candidates": len(rows), "kept": 0, "excluded": len(rows), "already_in_store": 0},
                    }
                )
                continue

            excluded_cells: list[dict[str, Any]] = []
            # Tuple: (cand, sys_lbl, metric_key, metric_heading, cond_key, unit_key, unit_detail, dir_key, unc_obj, unc_missing, rl_raw)
            prepared_cells: list[tuple[dict[str, Any], str, str, str, str, str, str | None, str, dict[str, Any] | None, dict[str, Any] | None, str]] = []
            caption_percent_cells = 0

            for c in rows:
                uses_caption_metric = False
                cid = c["candidate_id"]
                rl = (c.get("row_label") or "").strip()
                r_idx = _cand_row_0(c)
                stub_vals = row_stubs.get(r_idx, [rl]) if r_idx is not None else [rl]
                levels = kb_extract.heading_levels(c.get("column_header") or [])
                leaf = levels[0].strip() if levels else ""

                def exclude(reason: str) -> None:
                    excluded_cells.append(
                        {
                            "candidate_id": cid,
                            "row_label": rl,
                            "column_header": c.get("column_header") or [],
                            "printed_value": c.get("printed_value", ""),
                            "reason": reason,
                        }
                    )

                if not _is_valid_span(c.get("span")):
                    exclude("missing_span")
                    continue
                nv = c.get("numeric_value")
                pv = c.get("printed_value")
                if not isinstance(pv, str) or not pv.strip() or not isinstance(nv, str) or not DECIMAL_RE.match(nv):
                    exclude("missing_numeric_value")
                    continue
                if c["span"]["exact"] != pv:
                    exclude("span_text_mismatch")
                    continue

                unc_obj, unc_missing, unc_err = _parse_uncertainty(c.get("uncertainty_printed"), pv)
                if unc_err is not None:
                    exclude(unc_err)
                    continue

                non_res_stub = next((sv for sv in stub_vals if sv and _is_non_result_row(sv)), None)
                if non_res_stub is not None:
                    exclude(f"non_result_row:{non_res_stub}")
                    continue

                if shape == "systems_in_rows":
                    sys_lbl = (
                        stub_vals[sys_stub_pos]
                        if sys_stub_pos is not None and sys_stub_pos < len(stub_vals)
                        else rl
                    ).strip()
                    if not sys_lbl:
                        exclude("missing_system_label")
                        continue
                    sec_parts: list[str] = []
                    for i in range(len(stub_vals)):
                        if i == sys_stub_pos:
                            continue
                        val = stub_vals[i].strip()
                        if not val:
                            continue
                        hdr = stub_headers[i].strip() if i < len(stub_headers) else ""
                        sec_parts.append(f"{hdr}: {val}" if hdr else val)
                    sec_cond = "; ".join(sec_parts)

                    if caption_metric is None:
                        if not levels:
                            exclude("missing_metric_heading")
                            continue
                        if any(_is_non_result_col(m) for m in levels):
                            exclude(f"non_result_column_or_metric:{levels[0]}")
                            continue
                        (
                            matched_metric,
                            matched_metric_heading,
                            matched_idx,
                            metric_sub_cond,
                            metric_ambig,
                        ) = _resolve_metric_levels(
                            metric_labels,
                            levels,
                            context_metrics=context_metrics,
                            caption=caption,
                            valid_metrics=valid_metrics,
                        )
                        if not matched_metric:
                            exclude(
                                f"ambiguous_metric_heading:{levels[0]}"
                                if metric_ambig
                                else f"unresolved_metric:{levels[0]}"
                            )
                            continue
                        cond_parts = [p.strip() for i_lvl, p in enumerate(levels) if i_lvl != matched_idx and p.strip()]
                        if metric_sub_cond:
                            cond_parts.append(metric_sub_cond)
                        hdr_cond = " / ".join(reversed(cond_parts))
                    else:
                        if leaf and (_is_non_result_col(leaf) or _is_non_result_row(leaf) or _is_diff_or_delta_label(leaf)):
                            exclude(f"non_result_condition:{leaf}")
                            continue
                        matched_metric = caption_metric
                        matched_metric_heading = caption_metric
                        uses_caption_metric = True
                        hdr_cond = " / ".join(reversed([p.strip() for p in levels if p.strip()]))
                    cond_key = " | ".join(p for p in [sec_cond, hdr_cond] if p)

                elif shape == "conditions_in_rows":
                    assert fixed_system is not None
                    sys_lbl = fixed_system
                    stub_cond_parts: list[str] = []
                    for i, val in enumerate(stub_vals):
                        clean_val = val.strip()
                        if not clean_val:
                            continue
                        hdr = stub_headers[i].strip() if i < len(stub_headers) else ""
                        stub_cond_parts.append(f"{hdr}: {clean_val}" if hdr else clean_val)
                    row_cond = "; ".join(stub_cond_parts)
                    if not row_cond:
                        exclude("missing_condition_label")
                        continue
                    if not levels:
                        exclude("missing_metric_heading")
                        continue
                    if any(_is_non_result_col(m) for m in levels):
                        exclude(f"non_result_column_or_metric:{levels[0]}")
                        continue
                    (
                        matched_metric,
                        matched_metric_heading,
                        matched_idx,
                        metric_sub_cond,
                        metric_ambig,
                    ) = _resolve_metric_levels(
                        metric_labels,
                        levels,
                        context_metrics=context_metrics,
                        caption=caption,
                        valid_metrics=valid_metrics,
                    )
                    if not matched_metric:
                        exclude(
                            f"ambiguous_metric_heading:{levels[0]}"
                            if metric_ambig
                            else f"unresolved_metric:{levels[0]}"
                        )
                        continue
                    cond_parts = [p.strip() for i_lvl, p in enumerate(levels) if i_lvl != matched_idx and p.strip()]
                    if metric_sub_cond:
                        cond_parts.append(metric_sub_cond)
                    hdr_cond = " / ".join(reversed(cond_parts))
                    cond_key = " | ".join(p for p in [row_cond, hdr_cond] if p)

                elif shape == "systems_in_rows_and_columns":
                    assert caption_metric is not None
                    row_sys = _strip_footnote_marks(
                        stub_vals[sys_stub_pos]
                        if sys_stub_pos is not None and sys_stub_pos < len(stub_vals)
                        else rl
                    ).strip()
                    col_sys = _strip_footnote_marks(leaf).strip()
                    if not row_sys or not col_sys:
                        exclude("missing_system_label")
                        continue
                    if re.fullmatch(r"[-+]?\d+(?:\.\d+)?%?", row_sys):
                        exclude(f"numeric_system_stub:{row_sys}")
                        continue
                    if _is_non_result_col(col_sys) or _is_non_result_row(col_sys):
                        exclude(f"non_result_column_or_metric:{col_sys}")
                        continue
                    sys_lbl = f"{row_sys} / {col_sys}"
                    sec_parts: list[str] = []
                    for i in range(len(stub_vals)):
                        if i == sys_stub_pos:
                            continue
                        val = stub_vals[i].strip()
                        if not val:
                            continue
                        hdr = stub_headers[i].strip() if i < len(stub_headers) else ""
                        sec_parts.append(f"{hdr}: {val}" if hdr else val)
                    sec_cond = "; ".join(sec_parts)
                    hdr_cond = " / ".join(reversed([p.strip() for p in levels[1:] if p.strip()]))
                    matched_metric = caption_metric
                    matched_metric_heading = caption_metric
                    uses_caption_metric = True
                    cond_key = " | ".join(p for p in [sec_cond, hdr_cond] if p)

                elif shape == "systems_in_columns":
                    if caption_metric is not None:
                        sys_lbl, hdr_cond = _column_system_and_cond(
                            levels, all_known_systems_norm, repeated_leaf_keys
                        )
                        if not sys_lbl:
                            exclude("missing_system_label")
                            continue
                        if _is_non_result_col(sys_lbl) or _is_non_result_row(sys_lbl):
                            exclude(f"non_result_column_or_metric:{sys_lbl}")
                            continue
                        non_raw_stub = next((sv for sv in stub_vals if sv.strip() and _is_diff_or_delta_label(sv)), None)
                        if non_raw_stub is not None:
                            exclude(f"non_result_condition:{non_raw_stub}")
                            continue
                        sec_parts = []
                        row_sec = (row_sections.get(r_idx) or "").strip() if r_idx is not None else ""
                        if row_sec:
                            sec_parts.append(row_sec)
                        for i_sv, sv in enumerate(stub_vals):
                            clean_val = sv.strip()
                            if not clean_val:
                                continue
                            hdr = stub_headers[i_sv].strip() if i_sv < len(stub_headers) else ""
                            sec_parts.append(f"{hdr}: {clean_val}" if hdr else clean_val)
                        sec_cond = "; ".join(sec_parts)
                        matched_metric = caption_metric
                        matched_metric_heading = caption_metric
                        uses_caption_metric = True
                        cond_key = " | ".join(p for p in [sec_cond, hdr_cond] if p)
                    else:
                        sys_lbl = leaf
                        if not sys_lbl:
                            exclude("missing_system_label")
                            continue
                        if _is_non_result_col(sys_lbl) or _is_non_result_row(sys_lbl):
                            exclude(f"non_result_column_or_metric:{sys_lbl}")
                            continue
                        metric_stub_pos = 0
                        if len(stub_vals) > 1:
                            for i_sv, sv in enumerate(stub_vals):
                                if sv.strip() and (
                                    _resolve_metric_levels(
                                        metric_labels, [sv], context_metrics=context_metrics, caption=caption
                                    )[0]
                                    is not None
                                ):
                                    metric_stub_pos = i_sv
                                    break
                        metric_stub = stub_vals[metric_stub_pos].strip() if metric_stub_pos < len(stub_vals) else rl
                        if not metric_stub:
                            exclude("missing_metric_heading")
                            continue
                        if _is_non_result_row(metric_stub) or _is_non_result_col(metric_stub):
                            exclude(f"non_result_column_or_metric:{metric_stub}")
                            continue
                        (
                            matched_metric,
                            matched_metric_heading,
                            _,
                            metric_sub_cond,
                            metric_ambig,
                        ) = _resolve_metric_levels(
                            metric_labels,
                            [metric_stub],
                            context_metrics=context_metrics,
                            caption=caption,
                            valid_metrics=valid_metrics,
                        )
                        if not matched_metric:
                            exclude(
                                f"ambiguous_metric_heading:{metric_stub}"
                                if metric_ambig
                                else f"unresolved_metric:{metric_stub}"
                            )
                            continue
                        sec_parts = []
                        for i_sv, sv in enumerate(stub_vals):
                            if i_sv == metric_stub_pos:
                                continue
                            clean_val = sv.strip()
                            if not clean_val:
                                continue
                            hdr = stub_headers[i_sv].strip() if i_sv < len(stub_headers) else ""
                            sec_parts.append(f"{hdr}: {clean_val}" if hdr else clean_val)
                        sec_cond = "; ".join(sec_parts)
                        cond_parts = [
                            p.strip()
                            for p in levels[1:]
                            if p.strip() and not _header_has_system_axis_word(p)
                        ]
                        if metric_sub_cond:
                            cond_parts.append(metric_sub_cond)
                        hdr_cond = " / ".join(reversed(cond_parts))
                        cond_key = " | ".join(p for p in [sec_cond, hdr_cond] if p)

                else:  # conditions_in_columns
                    assert fixed_system is not None
                    sys_lbl = fixed_system
                    col_cond = " / ".join(reversed([p.strip() for p in levels if p.strip()]))
                    if not col_cond:
                        exclude("missing_condition_label")
                        continue
                    if leaf and (_is_non_result_col(leaf) or _is_non_result_row(leaf)):
                        exclude(f"non_result_condition:{leaf}")
                        continue
                    if not rl:
                        exclude("missing_metric_heading")
                        continue
                    if _is_non_result_row(rl) or _is_non_result_col(rl):
                        exclude(f"non_result_column_or_metric:{rl}")
                        continue
                    matched_metric, matched_metric_heading, _, _, metric_ambig = _resolve_metric_levels(
                        metric_labels,
                        [rl],
                        context_metrics=context_metrics,
                        caption=caption,
                        valid_metrics=valid_metrics,
                    )
                    if not matched_metric:
                        exclude(
                            f"ambiguous_metric_heading:{rl}"
                            if metric_ambig
                            else f"unresolved_metric:{rl}"
                        )
                        continue
                    cond_key = col_cond

                dir_key = metric_directions.get(matched_metric) or (c.get("direction") or {}).get("decided") or "unknown"
                if dir_key not in valid_directions:
                    dir_key = "unknown"

                unit_obj = c.get("unit") or {}
                dec_unit = unit_obj.get("decided")
                hdr_probe_levels = levels if shape in ("systems_in_rows", "conditions_in_rows", "systems_in_rows_and_columns") else ([rl, *levels] if rl else levels)
                has_explicit_hdr_pct = any(
                    _EXPLICIT_HEADER_PERCENT_RE.search(h)
                    or any(u == "percent" for _, _, u in _caption_unit_markers(h, unit_labels))
                    for h in hdr_probe_levels
                )
                if uses_caption_metric and dec_unit == "percent" and unit_obj.get("read_from") != "printed_value" and not has_explicit_hdr_pct:
                    # Unbracketed condition headers on a caption-metric table (for example "% tumour") are not the metric's unit.
                    dec_unit = None
                if (
                    uses_caption_metric
                    and matched_metric not in RESOURCE_METRICS
                    and _caption_percent_applies(
                        caption,
                        matched_metric,
                        caption_metric_phrase,
                        metric_labels,
                        unit_labels,
                        levels,
                    )
                ):
                    caption_percent_cells += 1
                unit_key, unit_detail = _unit_for_cell(
                    metric_key=matched_metric,
                    numeric_value=nv,
                    printed_value=pv,
                    metric_heading=caption if uses_caption_metric else matched_metric_heading,
                    decided_unit=dec_unit,
                    unit_labels=unit_labels,
                    valid_units=valid_units,
                    header_levels=hdr_probe_levels,
                    caption=caption,
                    metric_labels=metric_labels,
                    caption_metric_phrase=caption_metric_phrase if uses_caption_metric else None,
                    column_headers=levels,
                    is_caption_metric=uses_caption_metric,
                    is_metric_header=not uses_caption_metric,
                )
                if unit_key is None:
                    exclude(unit_detail or f"missing_resource_unit:{matched_metric}")
                    continue
                prepared_cells.append(
                    (
                        c,
                        sys_lbl,
                        matched_metric,
                        matched_metric_heading,
                        cond_key,
                        unit_key,
                        unit_detail,
                        dir_key,
                        unc_obj,
                        unc_missing,
                        rl,
                    )
                )

            refusal_suffix = "zero valid result cells remained after filtering"
            if (
                prepared_cells
                and caption_metric is not None
                and caption_percent_cells > 0
                and not any("%" in (it[0].get("printed_value") or "") for it in prepared_cells)
                and all(float(it[0]["numeric_value"]) <= 1.0 for it in prepared_cells)
            ):
                refusal_suffix = _reject_prepared_cells(prepared_cells, excluded_cells, "caption_percent_values_at_most_one")

            if prepared_cells and shape == "systems_in_columns" and caption_metric is not None:
                sys_cond_counts = collections.Counter((it[1], it[4]) for it in prepared_cells)
                if any(cnt > 1 for cnt in sys_cond_counts.values()):
                    refusal_suffix = _reject_prepared_cells(prepared_cells, excluded_cells, "duplicate_condition_in_table")

            if not prepared_cells:
                totals["tables_refused"] += 1
                totals["excluded_cells"] += len(excluded_cells)
                table_reports.append(
                    {
                        "source_id": source_id,
                        "table_index": table_index,
                        "label": t_label,
                        "caption": caption,
                        "stub_header": stub_headers,
                        "matched_caption_systems": shape_info.get("matched_caption_systems", []),
                        "shape": "refused",
                        "shape_reason": f"{shape_info['reason']}; {refusal_suffix}",
                        "systems_resolved": [],
                        "systems_new": [],
                        "system_suggestions": [],
                        "protocols": [],
                        "kept_cells": [],
                        "already_in_store": [],
                        "excluded_cells": excluded_cells,
                        "totals": {"candidates": len(rows), "kept": 0, "excluded": len(excluded_cells), "already_in_store": 0},
                    }
                )
                continue

            totals["tables_promoted"] += 1
            table_locator_base = t_label.rstrip(".:, ") or f"Table {table_index + 1}"
            in_rows = shape in ("systems_in_rows", "conditions_in_rows")

            # Prepare study-scoped configurations (no cross-paper model matching by name).
            sys_resolved_report: list[dict[str, Any]] = []
            sys_new_report: list[dict[str, Any]] = []
            sys_suggestions_report: list[dict[str, Any]] = []
            sys_cfg_by_label: dict[str, dict[str, Any]] = {}
            seen_sys_labels: list[str] = []
            for item in prepared_cells:
                lbl = item[1]
                if lbl not in seen_sys_labels:
                    seen_sys_labels.append(lbl)

            for lbl in seen_sys_labels:
                cfg_id = kb_identity.configuration_id(source_key=source_key, system_name=lbl)
                existing_cfg = store.same_study_configuration(
                    lbl, paper_source_ids=paper_source_ids, config_id=cfg_id
                )
                resolved_id = existing_cfg["id"] if existing_cfg is not None else cfg_id
                emit_record = existing_cfg is None or (
                    resolved_id == cfg_id
                    and store.statuses.get(cfg_id) == "needs_review"
                    and not existing_cfg["links"]
                )
                loc_kind = "row" if shape == "systems_in_rows" else "column" if shape == "systems_in_columns" else "caption"
                row_loc = f"{table_locator_base}, {loc_kind} '{lbl}'"
                cfg_rec = _build_configuration_record(
                    config_id=resolved_id,
                    label=lbl,
                    source_id=source_id,
                    locator=row_loc,
                )
                sys_cfg_by_label[lbl] = {
                    "id": resolved_id,
                    "record": cfg_rec,
                    "emit_record": emit_record,
                    "reused_same_study": existing_cfg is not None,
                    "suggestions": store.suggest_system_matches(
                        lbl, paper_source_ids=paper_source_ids, own_config_id=resolved_id
                    ),
                }

            # Step 3: Resolve or create one protocol + dataset_subset per (table, condition).
            cells_by_cond: dict[str, list[Any]] = collections.OrderedDict()
            for item in prepared_cells:
                cells_by_cond.setdefault(item[4], []).append(item)

            proto_reports: list[dict[str, Any]] = []
            kept_reports: list[dict[str, Any]] = []
            already_in_store_list: list[dict[str, Any]] = []
            emitted_sys_labels: set[str] = set()

            for cond_key, cond_cells in cells_by_cond.items():
                cond_locator = f"{table_locator_base}, {cond_key}" if cond_key else table_locator_base
                unique_metrics = list(dict.fromkeys(it[3] for it in cond_cells))
                unique_systems = list(dict.fromkeys(it[1] for it in cond_cells))

                assess_decided = {(it[0].get("assessment") or {}).get("decided") for it in cond_cells}
                proto_id: str | None = None
                proto_action = ""
                matched_shared = False
                if len(assess_decided) == 1:
                    only_assess = next(iter(assess_decided))
                    if isinstance(only_assess, str) and store.kinds.get(only_assess) == "protocol":
                        if store.statuses.get(only_assess) not in ("excluded", "superseded"):
                            proto_id = only_assess
                            proto_action = "reused_reader"
                            matched_shared = True

                # Optional label stage (keyed on frozen shortlist content, never store_commit).
                if proto_id is None and label_enabled:
                    shortlist, _all_proto_ids = _shortlist_protocols_at_commit(
                        root=root_path,
                        store=store,
                        store_commit=commit,
                        paper_source_ids=paper_source_ids,
                        caption=caption,
                        table_label=t_label,
                        condition=cond_key,
                        metric_names=unique_metrics,
                        system_names=unique_systems,
                    )
                    if shortlist:
                        query_payload = {
                            "prompt_version": PROMPT_VERSION,
                            "table_label": t_label,
                            "caption": caption,
                            "condition": cond_key,
                            "systems": sorted(unique_systems),
                            "metrics": sorted(unique_metrics),
                            "shortlist": shortlist,
                        }
                        cache_key = sha256_bytes(canonical_dumps(query_payload).encode("utf-8"))
                        cache_file = cache_dir / f"{cache_key}.json"
                        reply: dict[str, Any] | None = None
                        reply_lookup_key = f"{table_index}:{cond_key}" if cond_key else str(table_index)
                        if fixture_replies:
                            reply = fixture_replies.get(reply_lookup_key) or fixture_replies.get(str(table_index))
                        elif cache_file.is_file():
                            reply = json.loads(cache_file.read_text("utf-8"))
                            label_cache_hits += 1
                        else:
                            reply = _call_anthropic_label(api_key=api_key, model=label_model, payload=query_payload)
                            cache_dir.mkdir(parents=True, exist_ok=True)
                            cache_file.write_text(canonical_dumps(reply) + "\n", encoding="utf-8")
                            label_calls += 1

                        if isinstance(reply, dict):
                            cand_pid = reply.get("protocol_id")
                            conf = float(reply.get("confidence", 0.0) or 0.0)
                            shortlist_ids = {s["id"] for s in shortlist}
                            if cand_pid in shortlist_ids and conf >= HIGH_CONFIDENCE_THRESHOLD:
                                proto_id = cand_pid
                                proto_action = "reused_label_stage"
                                matched_shared = True

                proto_rec: dict[str, Any] | None = None
                if proto_id is None:
                    proto_parts = [p for p in [caption.strip(), t_label.strip(), ", ".join(unique_metrics)] if p]
                    procedure_str = "; ".join(proto_parts) if proto_parts else f"Table {table_index + 1}"
                    proto_id = kb_identity.protocol_id(
                        source_key=source_key,
                        procedure=procedure_str,
                        split=cond_key,
                    )
                    proto_rec = _build_protocol_record(
                        proto_id=proto_id,
                        source_id=source_id,
                        table_index=table_index,
                        table_label=t_label,
                        caption=caption,
                        condition=cond_key,
                        metric_headers=unique_metrics,
                        table_locator=cond_locator,
                    )
                    proto_action = "created"
                else:
                    proto_reused_events += 1

                ds_rec = _build_dataset_subset_record(
                    source_key=source_key,
                    source_id=source_id,
                    table_index=table_index,
                    table_label=t_label,
                    caption=caption,
                    condition=cond_key,
                    table_locator=cond_locator,
                )
                ds_id = ds_rec["id"]
                proto_name = proto_rec["name"] if proto_rec is not None else store.names.get(proto_id, proto_id)

                cond_emitted_any = False
                for c, sys_lbl, metric_key, metric_heading, _, unit_key, unit_detail, dir_key, unc_obj, unc_missing, rl in cond_cells:
                    sys_info = sys_cfg_by_label[sys_lbl]
                    sys_target = sys_info["id"]
                    eval_id = kb_identity.evaluation_id(protocol_id=proto_id, configuration_id=sys_target)
                    cid = c["candidate_id"]
                    loc_str = c.get("source_locator") or cond_locator
                    res_id = kb_identity.result_id(
                        source_key=source_key,
                        candidate_id=cid,
                        locator=loc_str,
                        metric=metric_key,
                        system_name=sys_lbl,
                    )

                    # Recognise hand-entered results already present in the store (excluding exact re-promotion ID).
                    if res_id not in store.existing_ids:
                        match_labels = (
                            [sys_lbl]
                            if shape == "systems_in_columns"
                            else ([rl] if shape == "conditions_in_rows" else [rl, sys_lbl])
                        )
                        existing_id = store.find_existing_study_result(
                            paper_source_ids=paper_source_ids,
                            match_labels=match_labels,
                            metric=metric_key,
                            numeric_value=c["numeric_value"],
                            exclude_ids={res_id},
                        )
                        if existing_id is not None:
                            already_in_store_list.append(
                                {
                                    "candidate_id": cid,
                                    "existing_id": existing_id,
                                    "row_label": rl,
                                    "system": sys_lbl,
                                    "metric": metric_key,
                                    "numeric_value": c["numeric_value"],
                                    "printed_value": c["printed_value"],
                                }
                            )
                            totals["already_in_store_cells"] += 1
                            continue

                    em_key = (eval_id, metric_key, cond_key)
                    if em_key in seen_eval_metrics:
                        excluded_cells.append(
                            {
                                "candidate_id": cid,
                                "row_label": rl,
                                "column_header": c.get("column_header") or [],
                                "printed_value": c.get("printed_value", ""),
                                "reason": f"duplicate_evaluation_metric:{metric_key}",
                            }
                        )
                        continue
                    seen_eval_metrics.add(em_key)

                    cond_emitted_any = True
                    emitted_sys_labels.add(sys_lbl)

                    if sys_info["emit_record"] and sys_target not in records_by_id:
                        records_by_id[sys_target] = sys_info["record"]
                    if sys_target not in used_configs:
                        used_configs[sys_target] = {
                            "id": sys_target,
                            "reported_name": sys_lbl,
                            "source_id": source_id,
                            "table_index": table_index,
                        }
                        if sys_info["suggestions"]:
                            suggestions_by_config[sys_target] = sys_info["suggestions"]

                    if proto_rec is not None and proto_id not in records_by_id:
                        records_by_id[proto_id] = proto_rec
                        proto_created_ids.add(proto_id)

                    if ds_id not in records_by_id:
                        records_by_id[ds_id] = ds_rec
                        ds_created_ids.add(ds_id)

                    if eval_id not in records_by_id:
                        eval_desc = f"Evaluation of {sys_lbl} under {proto_name[:250].rstrip('.')}."
                        records_by_id[eval_id] = {
                            "id": eval_id,
                            "kind": "evaluation",
                            "name": f"{sys_lbl}: {proto_name}"[:500],
                            "description": eval_desc,
                            "status": "needs_review",
                            "facets": {},
                            "source_ids": [source_id],
                            "links": [
                                {"relation": "assessment", "target_id": proto_id},
                                {"relation": "data", "target_id": ds_id},
                                {"relation": "system", "target_id": sys_target},
                            ],
                            "attributes": {
                                "comparison": {"protocol_id": proto_id},
                                "missing_metadata": {
                                    "budget": {"reason": "unreported"},
                                    "checkpoint_revision": {"reason": "unextracted"},
                                    "split_manifest": {"reason": "unextracted"},
                                },
                                "origin": "unreported",
                                "promoted_by": "kb/promote.py",
                                "protocol": proto_name[:500],
                                "source_locator": cond_locator,
                            },
                        }
                        eval_created_ids.add(eval_id)

                    res_attrs: dict[str, Any] = {
                        "candidate_id": cid,
                        "metric": metric_key,
                        "metric_direction": dir_key,
                        "numeric_value": c["numeric_value"],
                        "printed_value": c["printed_value"],
                        "promoted_by": "kb/promote.py",
                        "source_locator": loc_str,
                        "span": c["span"],
                        "unit": unit_key,
                    }
                    if cond_key:
                        res_attrs["metric_qualifier"] = cond_key
                    if unit_detail:
                        res_attrs["unit_detail"] = unit_detail
                    res_missing: dict[str, Any] = {
                        "checkpoint_revision": {"reason": "unextracted"},
                        "eligible_count": {"reason": "unextracted"},
                        "reported_population": {"reason": "unextracted"},
                        "scored_count": {"reason": "unreported"},
                    }
                    if unc_obj is not None:
                        res_attrs["uncertainty"] = unc_obj
                    elif unc_missing is not None:
                        res_missing.update(unc_missing)
                    res_attrs["missing_metadata"] = dict(sorted(res_missing.items()))

                    records_by_id[res_id] = {
                        "id": res_id,
                        "kind": "result",
                        "name": f"{sys_lbl}: {metric_heading} on {proto_name}"[:500],
                        "description": f"Promoted numeric cell {c['printed_value']} for {metric_key}.",
                        "status": "needs_review",
                        "facets": {},
                        "source_ids": [source_id],
                        "links": [{"relation": "evaluation", "target_id": eval_id}],
                        "attributes": res_attrs,
                    }
                    results_emitted += 1
                    totals["kept_cells"] += 1
                    kept_reports.append(
                        {
                            "candidate_id": cid,
                            "result_id": res_id,
                            "evaluation_id": eval_id,
                            "system": sys_lbl,
                            "system_id": sys_target,
                            "metric": metric_key,
                            "condition": cond_key or None,
                            "unit": unit_key,
                            "numeric_value": c["numeric_value"],
                            "printed_value": c["printed_value"],
                        }
                    )

                if cond_emitted_any:
                    proto_reports.append(
                        {
                            "condition": cond_key or None,
                            "id": proto_id,
                            "action": proto_action,
                            "dataset_id": ds_id,
                            "name": proto_name,
                            "matched_to_shared_task": matched_shared,
                        }
                    )

            for lbl in seen_sys_labels:
                if lbl not in emitted_sys_labels:
                    continue
                sinfo = sys_cfg_by_label[lbl]
                if sinfo["reused_same_study"]:
                    sys_resolved_report.append(
                        {
                            "label": lbl,
                            "target_id": sinfo["id"],
                            "target_kind": "configuration",
                            "via": "same_study_exact_label",
                        }
                    )
                else:
                    sys_new_report.append({"label": lbl, "id": sinfo["id"], "needs_parent": True})
                if sinfo["suggestions"]:
                    sys_suggestions_report.extend(sinfo["suggestions"])

            totals["excluded_cells"] += len(excluded_cells)
            table_reports.append(
                {
                    "source_id": source_id,
                    "table_index": table_index,
                    "label": t_label,
                    "caption": caption,
                    "stub_header": stub_headers,
                    "matched_caption_systems": shape_info.get("matched_caption_systems", []),
                    "shape": shape,
                    "shape_reason": shape_info["reason"],
                    "fixed_system": fixed_system,
                    "systems_resolved": sys_resolved_report,
                    "systems_new": sys_new_report,
                    "system_suggestions": sys_suggestions_report,
                    "protocols": proto_reports,
                    "kept_cells": kept_reports,
                    "already_in_store": already_in_store_list,
                    "excluded_cells": excluded_cells,
                    "totals": {
                        "candidates": len(rows),
                        "kept": len(kept_reports),
                        "excluded": len(excluded_cells),
                        "already_in_store": len(already_in_store_list),
                    },
                }
            )

        ordered_records = [records_by_id[k] for k in sorted(records_by_id)]
        needs_parent_list: list[dict[str, Any]] = []
        for cfg_id, cfg_meta in sorted(used_configs.items()):
            eff_links = (
                store.links_from.get(cfg_id, [])
                if cfg_id in store.existing_ids
                else (records_by_id[cfg_id].get("links") or [])
            )
            has_parent = any(
                lk.get("relation") in ("configuration_of", "variant_of", "family")
                for lk in eff_links
            )
            if not has_parent:
                needs_parent_list.append(cfg_meta)

        totals["configurations_new"] = sum(
            1 for r in ordered_records if r["kind"] == "configuration" and r["id"] not in store.existing_ids
        )
        totals["configurations_reused"] = sum(
            1 for cid in used_configs if cid in store.existing_ids
        )
        totals["systems_resolved"] = totals["configurations_reused"]
        totals["systems_suggestions"] = sum(len(v) for v in suggestions_by_config.values())
        totals["needs_parent"] = len(needs_parent_list)
        totals["protocols_created"] = sum(1 for pid in proto_created_ids if pid not in store.existing_ids)
        totals["protocols_reused"] = proto_reused_events + sum(
            1 for pid in proto_created_ids if pid in store.existing_ids
        )
        totals["dataset_subsets_created"] = sum(1 for did in ds_created_ids if did not in store.existing_ids)
        totals["evaluations_created"] = sum(1 for eid in eval_created_ids if eid not in store.existing_ids)
        totals["results_created"] = results_emitted
        totals["records"] = len(ordered_records)

        val_errors = _validate_records_python(
            ordered_records,
            valid_metrics=valid_metrics,
            valid_units=valid_units,
            valid_directions=valid_directions,
            valid_origins=valid_origins,
            valid_missingness=valid_missingness,
            metric_directions=metric_directions,
            existing_ids=store.existing_ids,
        )
        if val_errors:
            raise ValueError("Promoted batch failed validation:\n" + "\n".join(val_errors[:20]))

        audit_report: dict[str, Any] = {"checked": False, "new_findings": {}}
        if run_audit and ordered_records:
            audit_report = _run_batch_audit(
                store.db_path, root_path, ordered_records, paper_source_ids=paper_source_ids
            )
            for gate_audit in (
                "placeholder-or-contradictory-value",
                "setting-class-mismatch",
                "duplicate-evaluation-metric",
            ):
                bad = audit_report["new_findings"].get(gate_audit, [])
                if bad:
                    raise ValueError(
                        f"Promoted batch triggered blocking audit {gate_audit}: {bad[:5]}"
                    )

        batch_bytes = "".join(js_dumps(r) + "\n" for r in ordered_records).encode("utf-8")
        batch_sha256 = sha256_bytes(batch_bytes)
        batch_file = out_path / "batch.jsonl"
        batch_file.write_bytes(batch_bytes)

        receipt: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "study_key": study_key,
            "ingest_output_sha256": ingest_receipt.get("output_sha256"),
            "candidates_sha256": ingest_receipt.get("candidates_sha256"),
            "tool_versions": {
                "kb_promote": KB_PROMOTE_VERSION,
                "kb_extract": "1",
                "kb_identity": "1",
                "label_stage": label_skip_reason,
            },
            "label_stage": {
                "enabled": label_enabled,
                "reason": label_skip_reason,
                "calls": label_calls,
                "cache_hits": label_cache_hits,
            },
            "needs_parent": needs_parent_list,
            "tables": table_reports,
            "totals": totals,
            "checks": {
                "batch_sha256": batch_sha256,
                "python_validation": {"ok": True, "errors": []},
                "audit": audit_report,
            },
            "batch_sha256": batch_sha256,
        }
        output_sha256 = sha256_bytes(canonical_dumps(receipt).encode("utf-8"))
        receipt_out = {
            **receipt,
            "output_sha256": output_sha256,
            "environment": {
                "store_commit": commit,
                "python": platform.python_version(),
            },
        }
        (out_path / "promote.json").write_text(json.dumps(receipt_out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return receipt_out
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Promote ingested table candidates into catalogue records.")
    parser.add_argument("ingest_dir", help="Directory containing ingest.json and candidates.jsonl")
    parser.add_argument("--out", help="Output directory for batch.jsonl and promote.json (defaults to ingest_dir)")
    parser.add_argument("--root", default=".", help="Store root directory (default: current directory)")
    parser.add_argument("--db", help="Path to kb.sqlite (default: <root>/kb/build/kb.sqlite)")
    parser.add_argument("--store-commit", help="Freeze protocol shortlists to this git commit SHA")
    parser.add_argument("--label", dest="label", action="store_true", default=None, help="Enable protocol label stage when API key is available")
    parser.add_argument("--no-label", dest="label", action="store_false", help="Skip protocol label stage")
    parser.add_argument("--replies", help="Path to offline label-stage replies JSON for testing")
    parser.add_argument("--label-cache", help="Directory for cached label-stage responses")
    parser.add_argument("--no-audit", action="store_true", help="Skip kb/audit.py check on the promoted batch")
    parser.add_argument("--json", action="store_true", help="Print full promote.json receipt as JSON")
    args = parser.parse_args(argv)

    receipt = promote(
        args.ingest_dir,
        out_dir=args.out,
        root=args.root,
        db_path=args.db,
        store_commit=args.store_commit,
        use_label_stage=args.label,
        replies_path=args.replies,
        label_cache_dir=args.label_cache,
        run_audit=not args.no_audit,
    )
    if args.json:
        print(json.dumps(receipt, indent=2, sort_keys=True))
    else:
        t = receipt["totals"]
        print(
            f"promote: tables={t['tables_promoted']}/{t['tables_seen']} "
            f"(refused={t['tables_refused']}), cells={t['kept_cells']}/{t['candidate_cells']}, "
            f"records={t['records']} (needs_parent={t['needs_parent']}), "
            f"batch_sha256={receipt['batch_sha256'][:12]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
