"""Promote extracted table candidates from an ingest directory into catalogue records.

Usage:
    python3 kb/promote.py <ingest-dir> [--out <dir>] [--root <dir>] [--db <kb.sqlite>]
                          [--store-commit <sha>] [--label | --no-label] [--replies <json>]
                          [--no-audit] [--add] [--batch-name <dir>] [--json]

Pipeline stages per table:
1. Shape classification from model and metric lookups (row/column orientation,
   caption-metric conditions, and deterministic refusal of non-result tables).
2. Deterministic exclusion of non-result cells (missing spans, non-numeric cells,
   parameter/hyperparameter/dataset-size columns, delta/summary rows).
3. System resolution via exact or normalised (kb/search.py squash via
   kb/duplicates.py) matching within the same paper first, then store models.
   Unresolved labels become new unparented configurations flagged in the receipt.
4. Protocol and dataset subset resolution: high-confidence reader or cached
   caption/header-only label match (no numeric values ever sent), else a new
   single-table protocol marked as unlinked to any shared task.
5. Deterministic record emission with kb/identity.py IDs and status needs_review.
6. Pre-write validation (attribute registry, vocabularies, descriptions, C1/C2/C3,
   and kb/audit.py with the batch applied cleanly gating placeholder/setting audits).
7. Deterministic batch.jsonl and promote.json receipt (no timestamps in hashed data).
"""
from __future__ import annotations

import argparse
import collections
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
import identity as kb_identity  # noqa: E402
import migrate as kb_migrate  # noqa: E402
import queries as kb_queries  # noqa: E402
import search as kb_search  # noqa: E402

SCHEMA_VERSION = "1"
KB_PROMOTE_VERSION = "1"
PROMPT_VERSION = "label.v1"
DEFAULT_LABEL_MODEL = "claude-haiku-4-5-20251001"
HIGH_CONFIDENCE_THRESHOLD = 0.85

ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DECIMAL_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")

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

NON_RESULT_COL_EXACT = frozenset(
    {
        "param",
        "params",
        "#param",
        "#params",
        "# param",
        "# params",
        "parameter",
        "parameters",
        "parameter count",
        "num params",
        "n params",
        "epochs",
        "epoch",
        "batch size",
        "batch_size",
        "lr",
        "learning rate",
        "dropout",
        "hidden size",
        "layers",
        "#layers",
        "# layers",
        "num layers",
        "heads",
        "tokens",
        "samples",
        "# samples",
        "sample size",
        "sequences",
        "# sequences",
        "positives",
        "negatives",
        "positive",
        "negative",
        "train",
        "test",
        "validation",
        "val",
        "dataset size",
        "no. datasets",
        "no. classes",
        "sequence length",
        "sequence length (bp)",
        "split",
        "size",
        "n",
        "year",
        "ref",
        "reference",
        "references",
        "citation",
    }
)

NON_RESULT_TABLE_CAPTION_RE = re.compile(
    r"\b(?:dataset\s+(?:composition|statistics|summary|sizes?|splits?)"
    r"|hyperparameter(?:s|\s+settings?)?"
    r"|training\s+(?:details|hyperparameters|configuration|settings)"
    r"|model\s+(?:architecture|hyperparameters|parameters)"
    r"|summary\s+of\s+(?:the\s+)?datasets?)\b",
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
COUNT_METRICS = frozenset({"count", "edit-count"})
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
    sq = kb_search.squash(label)
    return sq in {"change", "pctchange", "relativechange", "pvalue", "samplesize", "datasetsize"}


def _is_non_result_col(label: str) -> bool:
    norm = _normalise_key(label)
    if not norm:
        return False
    if norm in NON_RESULT_COL_EXACT:
        return True
    if re.match(r"^(?:no\.|#|number of)\s+(?:params|parameters|samples|datasets|classes|layers|sequences|epochs)\b", norm):
        return True
    if re.match(r"^(?:learning rate|batch size|sequence length|dataset size|sample size)\b", norm):
        return True
    return False


def _metric_hits_in_text(text: str, metric_labels: dict[str, list[str]]) -> list[tuple[str, str]]:
    """Find unambiguous exact multi-word or token metric mentions inside a caption."""
    if not text.strip():
        return []
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9_+.-]*", text)
    hits: dict[str, str] = {}
    for width in range(min(6, len(tokens)), 0, -1):
        for start in range(0, len(tokens) - width + 1):
            phrase = " ".join(tokens[start : start + width])
            norm = kb_extract.normalise_label(phrase)
            if len(norm) < 2 or norm in ("in", "on", "of", "at", "by", "to", "or", "a"):
                continue
            dec = _lookup_metric(metric_labels, phrase)
            if dec and dec not in hits:
                hits[dec] = phrase
    return sorted(hits.items())


def _lookup_metric(metric_labels: dict[str, list[str]], label: str) -> str | None:
    """Resolve a metric label unambiguously; resolve self-named concept keys like Recall or NDCG."""
    dec, cnt = kb_extract.lookup(metric_labels, label)
    if dec:
        return dec
    if cnt <= 1:
        return None
    norm = kb_extract.normalise_label(label)
    held = metric_labels.get(norm, [])
    exact_id = [cid for cid in held if cid == norm or cid.replace("-", " ") == norm]
    return exact_id[0] if len(exact_id) == 1 else None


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


def _unit_for_cell(
    *,
    metric_key: str,
    numeric_value: str,
    printed_value: str,
    metric_heading: str,
    decided_unit: str | None,
    unit_labels: dict[str, list[str]],
    valid_units: set[str],
) -> tuple[str, str | None]:
    val = float(numeric_value)
    # Infer unit if explicit marker is valid, enforcing unit.ttl scope notes (C1).
    cand_unit = decided_unit
    if cand_unit is None:
        if "%" in printed_value or re.search(r"\(\s*%\s*\)|\bin\s*%|%\s*\)", metric_heading):
            cand_unit = "percent"
        else:
            par = kb_extract.trailing_parenthetical(metric_heading)
            if par:
                dec, _ = kb_extract.lookup(unit_labels, par)
                if dec:
                    cand_unit = dec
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


def _parse_uncertainty(spread: str | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    if not spread:
        return None, {"uncertainty": {"reason": "unextracted"}}
    cleaned = re.sub(r"[\u2212\u2010-\u2015]", "-", spread).strip()
    if DECIMAL_RE.match(cleaned) and not cleaned.startswith("-"):
        return {"type": "unresolved_spread", "value": cleaned.lstrip("+")}, None
    lead = re.match(r"^([+]?\d+(?:\.\d+)?)\s*(.+)$", cleaned)
    if lead and not lead.group(1).startswith("-"):
        val = lead.group(1).lstrip("+")
        if DECIMAL_RE.match(val):
            return {"type": "unresolved_spread", "value": val, "printed": spread}, None
    return None, {"uncertainty": {"reason": "unreported", "note": spread}}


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
                    sq = kb_search.squash(rep)
                    if sq:
                        self.reported_names[sq].append(rid)

        self.aliases = dict(self.db.execute("SELECT from_id, to_id FROM link WHERE relation = 'alias_of'").fetchall())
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

    def resolve_system(
        self,
        label: str,
        *,
        paper_source_ids: set[str],
        batch_configs: dict[str, dict[str, Any]],
    ) -> dict[str, Any] | None:
        sq = kb_search.squash(label)
        if not sq:
            return None
        exact_target = _normalise_key(label)

        # 1a. Configurations already emitted in this batch (cross-table sharing in same paper).
        if sq in batch_configs:
            rec = batch_configs[sq]
            return {"id": rec["id"], "kind": rec["kind"], "via": "same_batch"}

        # 1b. Existing configuration or model belonging to the same paper / study.
        paper_sids = self.same_study_ids(paper_source_ids)
        cand_ids = list(self.dupes.names.get(sq, [])) + list(self.reported_names.get(sq, []))
        for target_kind in ("configuration", "model"):
            exact_matches: set[str] = set()
            norm_matches: set[str] = set()
            for raw_id in cand_ids:
                if self.statuses.get(raw_id) in ("excluded", "superseded"):
                    continue
                if self.kinds.get(raw_id) != target_kind:
                    continue
                if not (self.record_sources.get(raw_id, set()) & paper_sids):
                    continue
                can_id = self.canonical(raw_id)
                if self.statuses.get(can_id) in ("excluded", "superseded"):
                    continue
                norm_matches.add(can_id)
                if _normalise_key(self.names.get(raw_id, "")) == exact_target:
                    exact_matches.add(can_id)
            chosen = exact_matches if len(exact_matches) == 1 else norm_matches if len(norm_matches) == 1 else set()
            if len(chosen) == 1:
                resolved = next(iter(chosen))
                return {"id": resolved, "kind": self.kinds.get(resolved, target_kind), "via": "same_paper"}

        # 2. Store-wide exact or normalised model match (never loose match, never another paper's configuration).
        exact_models: set[str] = set()
        norm_models: set[str] = set()
        for raw_id in cand_ids:
            if self.statuses.get(raw_id) in ("excluded", "superseded"):
                continue
            if self.kinds.get(raw_id) != "model":
                continue
            can_id = self.canonical(raw_id)
            if self.statuses.get(can_id) in ("excluded", "superseded") or self.kinds.get(can_id) != "model":
                continue
            norm_models.add(can_id)
            if _normalise_key(self.names.get(raw_id, "")) == exact_target:
                exact_models.add(can_id)

        if len(exact_models) == 1:
            return {"id": next(iter(exact_models)), "kind": "model", "via": "store_model_exact"}
        if len(exact_models) == 0 and len(norm_models) == 1:
            return {"id": next(iter(norm_models)), "kind": "model", "via": "store_model_normalised"}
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


def _classify_table_shape(
    rows: list[dict[str, Any]],
    *,
    metric_labels: dict[str, list[str]],
    store: StoreIndex,
    paper_source_ids: set[str],
    batch_configs: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    caption = rows[0]["anchor"].get("caption", "") if rows else ""
    table_label = rows[0]["anchor"].get("label", "") if rows else ""

    row_labels: list[str] = []
    seen_rows: set[str] = set()
    col_leafs: list[str] = []
    seen_cols: set[str] = set()
    for c in rows:
        rl = c.get("row_label", "").strip()
        if rl and rl not in seen_rows:
            seen_rows.add(rl)
            row_labels.append(rl)
        levels = kb_extract.heading_levels(c.get("column_header") or [])
        leaf = levels[0].strip() if levels else ""
        if leaf and leaf not in seen_cols:
            seen_cols.add(leaf)
            col_leafs.append(leaf)

    row_metric_hits = sum(
        1 for lbl in row_labels if not _is_non_result_row(lbl) and _lookup_metric(metric_labels, lbl) is not None
    )
    col_metric_hits = sum(
        1
        for lbl in col_leafs
        if not _is_non_result_col(lbl) and _lookup_metric(metric_labels, lbl) is not None
    )
    row_system_hits = sum(
        1
        for lbl in row_labels
        if not _is_non_result_row(lbl)
        and store.resolve_system(lbl, paper_source_ids=paper_source_ids, batch_configs=batch_configs) is not None
    )
    col_system_hits = sum(
        1
        for lbl in col_leafs
        if not _is_non_result_col(lbl)
        and store.resolve_system(lbl, paper_source_ids=paper_source_ids, batch_configs=batch_configs) is not None
    )
    col_non_result = sum(1 for lbl in col_leafs if _is_non_result_col(lbl))
    row_non_result = sum(1 for lbl in row_labels if _is_non_result_row(lbl))

    if col_metric_hits > 0 and row_metric_hits > 0 and col_metric_hits >= 2 and row_metric_hits >= 2:
        return {
            "shape": "refused",
            "reason": (
                f"ambiguous_orientation: both rows ({row_metric_hits}/{len(row_labels)}) and "
                f"columns ({col_metric_hits}/{len(col_leafs)}) resolve to metric concepts"
            ),
            "caption_metric": None,
        }

    if col_metric_hits > 0 and row_metric_hits == 0:
        if NON_RESULT_TABLE_CAPTION_RE.search(caption) and col_non_result >= col_metric_hits:
            return {
                "shape": "refused",
                "reason": "non_result_table: caption indicates dataset or hyperparameter summary",
                "caption_metric": None,
            }
        return {
            "shape": "systems_in_rows",
            "reason": (
                f"{col_metric_hits}/{len(col_leafs)} column headers resolve to metrics; "
                f"0/{len(row_labels)} row labels are metrics ({row_system_hits} row systems resolved)"
            ),
            "caption_metric": None,
        }

    if row_metric_hits > 0 and col_metric_hits == 0:
        return {
            "shape": "systems_in_columns",
            "reason": (
                f"transposed table: {row_metric_hits}/{len(row_labels)} row labels resolve to metrics; "
                f"0/{len(col_leafs)} column headers are metrics ({col_system_hits} column systems resolved)"
            ),
            "caption_metric": None,
        }

    if col_metric_hits > row_metric_hits:
        return {
            "shape": "systems_in_rows",
            "reason": (
                f"column headers resolve to metrics more often ({col_metric_hits} vs {row_metric_hits})"
            ),
            "caption_metric": None,
        }
    if row_metric_hits > col_metric_hits:
        return {
            "shape": "systems_in_columns",
            "reason": (
                f"transposed table: row labels resolve to metrics more often ({row_metric_hits} vs {col_metric_hits})"
            ),
            "caption_metric": None,
        }

    # Neither axis resolves directly to metric names: check caption metric + resolved model axis.
    cap_metrics = _metric_hits_in_text(caption, metric_labels)
    if len(cap_metrics) == 1 and not NON_RESULT_TABLE_CAPTION_RE.search(caption):
        cap_metric_key, cap_metric_phrase = cap_metrics[0]
        if row_system_hits > col_system_hits and row_system_hits >= max(1, len(row_labels) // 2):
            return {
                "shape": "systems_in_rows",
                "reason": (
                    f"{row_system_hits}/{len(row_labels)} row labels resolve to systems; "
                    f"columns name conditions under caption metric {cap_metric_key} ({cap_metric_phrase!r})"
                ),
                "caption_metric": cap_metric_key,
            }
        if col_system_hits > row_system_hits and col_system_hits >= max(1, len(col_leafs) // 2):
            return {
                "shape": "systems_in_columns",
                "reason": (
                    f"{col_system_hits}/{len(col_leafs)} column headers resolve to systems; "
                    f"rows name conditions under caption metric {cap_metric_key} ({cap_metric_phrase!r})"
                ),
                "caption_metric": cap_metric_key,
            }

    if NON_RESULT_TABLE_CAPTION_RE.search(caption) or (
        col_non_result > 0 and col_non_result == len(col_leafs)
    ) or (row_non_result > 0 and row_non_result == len(row_labels)):
        return {
            "shape": "refused",
            "reason": "non_result_table: dataset composition, counts, or hyperparameters with no metric or system axis",
            "caption_metric": None,
        }

    return {
        "shape": "refused",
        "reason": (
            f"unrecognised_table_shape: 0/{len(col_leafs)} column metric hits, "
            f"0/{len(row_labels)} row metric hits, {col_system_hits} column systems, {row_system_hits} row systems"
        ),
        "caption_metric": None,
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
    return problems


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


def add_batch_py(batch_file: Path, batch_name: str, root: Path) -> dict[str, Any]:
    """Idempotent pure-Python equivalent of `npm run records -- add` for offline CI/testing."""
    sharded = {"evaluation", "result", "claim"}
    prov_dir = root / "data" / "provenance" / "records"

    def shard_of(rid: str) -> str:
        return hashlib.sha256(rid.encode("utf-8")).hexdigest()[:1]

    def target_file(rec: dict[str, Any]) -> Path:
        kind = rec["kind"]
        folder = "evidence" if kind in sharded else "entities"
        plural = kind.replace("_", "-") + "s"
        if kind in sharded:
            return root / "data" / folder / plural / f"{shard_of(rec['id'])}.jsonl"
        return root / "data" / folder / f"{plural}.jsonl"

    by_file: dict[Path, dict[str, dict[str, Any]]] = {}
    existing_ids: dict[str, dict[str, Any]] = {}
    for rec_row in [json.loads(l) for l in batch_file.read_text("utf-8").splitlines() if l.strip()]:
        tf = target_file(rec_row)
        if tf not in by_file:
            loaded: dict[str, dict[str, Any]] = {}
            if tf.is_file():
                for line in tf.read_text("utf-8").splitlines():
                    if line.strip():
                        obj = json.loads(line)
                        loaded[obj["id"]] = obj
                        existing_ids[obj["id"]] = obj
            by_file[tf] = loaded

    prov_by_file: dict[Path, dict[str, dict[str, Any]]] = {}
    added = 0
    skipped = 0
    batch_rows = [json.loads(l) for l in batch_file.read_text("utf-8").splitlines() if l.strip()]
    for rec in batch_rows:
        rid = rec["id"]
        tf = target_file(rec)
        bucket = by_file[tf]
        if rid in bucket:
            if bucket[rid] == rec:
                skipped += 1
                continue
            raise ValueError(f"Batch cannot replace differing existing record: {rid}")
        bucket[rid] = rec
        added += 1
        pf = prov_dir / f"{shard_of(rid)}.jsonl"
        if pf not in prov_by_file:
            pload: dict[str, dict[str, Any]] = {}
            if pf.is_file():
                for line in pf.read_text("utf-8").splitlines():
                    if line.strip():
                        pobj = json.loads(line)
                        pload[pobj["id"]] = pobj
            prov_by_file[pf] = pload
        prov_by_file[pf][rid] = {
            "id": rid,
            "sha256": sha256_bytes(js_dumps(rec).encode("utf-8")),
            "added_in": batch_name,
            "added_by": "records:add",
            "changed_by": [],
        }

    if added == 0:
        return {"added": 0, "skipped": skipped}

    for tf, bucket in by_file.items():
        tf.parent.mkdir(parents=True, exist_ok=True)
        lines = [js_dumps(bucket[k]) + "\n" for k in sorted(bucket)]
        tf.write_text("".join(lines), encoding="utf-8")

    for pf, pbucket in prov_by_file.items():
        pf.parent.mkdir(parents=True, exist_ok=True)
        lines = [js_dumps(pbucket[k]) + "\n" for k in sorted(pbucket)]
        pf.write_text("".join(lines), encoding="utf-8")

    return {"added": added, "skipped": skipped}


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
    add_to_store: bool = False,
    batch_name: str | None = None,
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

    store = StoreIndex(root_path, Path(db_path).resolve() if db_path else None, study_key)
    try:
        # Group candidates by table cleanly in document order.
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

        records_by_id: dict[str, dict[str, Any]] = {}
        batch_configs_by_squash: dict[str, dict[str, Any]] = {}
        needs_parent: dict[str, dict[str, Any]] = {}
        table_reports: list[dict[str, Any]] = []
        label_calls = 0
        label_cache_hits = 0

        totals = {
            "tables_seen": len(table_groups),
            "tables_promoted": 0,
            "tables_refused": 0,
            "candidate_cells": len(candidates),
            "kept_cells": 0,
            "excluded_cells": 0,
            "records": 0,
            "configurations_new": 0,
            "systems_resolved": 0,
            "needs_parent": 0,
            "protocols_created": 0,
            "protocols_reused": 0,
            "dataset_subsets_created": 0,
            "evaluations_created": 0,
            "results_created": 0,
        }

        for (source_id, anchor_kind, table_index, t_label, caption), rows in table_groups.items():
            src_info = source_by_id.get(source_id)
            if src_info is None:
                raise ValueError(f"Candidate references unknown source_id {source_id} not in ingest.json")
            source_key = src_info["source_key"]

            shape_info = _classify_table_shape(
                rows,
                metric_labels=metric_labels,
                store=store,
                paper_source_ids=paper_source_ids,
                batch_configs=batch_configs_by_squash,
            )
            shape = shape_info["shape"]
            caption_metric = shape_info["caption_metric"]

            if shape == "refused":
                totals["tables_refused"] += 1
                totals["excluded_cells"] += len(rows)
                table_reports.append(
                    {
                        "source_id": source_id,
                        "table_index": table_index,
                        "label": t_label,
                        "caption": caption,
                        "shape": "refused",
                        "shape_reason": shape_info["reason"],
                        "systems_resolved": [],
                        "systems_new": [],
                        "protocols": [],
                        "kept_cells": [],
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
                        "totals": {"candidates": len(rows), "kept": 0, "excluded": len(rows)},
                    }
                )
                continue

            in_rows = shape == "systems_in_rows"
            excluded_cells: list[dict[str, Any]] = []
            # Tuple: (cand, sys_lbl, metric_key, metric_heading, cond_key, unit_key, unit_detail, direction_key)
            prepared_cells: list[tuple[dict[str, Any], str, str, str, str, str, str | None, str]] = []

            for c in rows:
                cid = c["candidate_id"]
                rl = (c.get("row_label") or "").strip()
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

                if caption_metric is None:
                    sys_lbl = rl if in_rows else leaf
                    raw_metric_levels = levels if in_rows else ([rl] if rl else [])
                    if not sys_lbl:
                        exclude("missing_system_label")
                        continue
                    if _is_non_result_row(sys_lbl):
                        exclude(f"non_result_row:{sys_lbl}")
                        continue
                    if not raw_metric_levels:
                        exclude("missing_metric_heading")
                        continue
                    if any(_is_non_result_col(m) for m in raw_metric_levels):
                        exclude(f"non_result_column_or_metric:{raw_metric_levels[0]}")
                        continue

                    matched_metric: str | None = None
                    matched_metric_heading = raw_metric_levels[0]
                    matched_idx = 0
                    for idx_lvl, mlvl in enumerate(raw_metric_levels):
                        dec = _lookup_metric(metric_labels, mlvl)
                        if dec and dec in valid_metrics:
                            matched_metric = dec
                            matched_metric_heading = mlvl
                            matched_idx = idx_lvl
                            break
                    if not matched_metric:
                        exclude(f"unresolved_metric:{raw_metric_levels[0]}")
                        continue
                    cond_parts = [p.strip() for i_lvl, p in enumerate(raw_metric_levels) if i_lvl != matched_idx and p.strip()]
                    cond_key = " / ".join(reversed(cond_parts))
                else:
                    sys_lbl = rl if in_rows else leaf
                    cond_lbl = leaf if in_rows else rl
                    if not sys_lbl:
                        exclude("missing_system_label")
                        continue
                    if _is_non_result_row(sys_lbl):
                        exclude(f"non_result_row:{sys_lbl}")
                        continue
                    if cond_lbl and (_is_non_result_col(cond_lbl) or _is_non_result_row(cond_lbl)):
                        exclude(f"non_result_condition:{cond_lbl}")
                        continue
                    matched_metric = caption_metric
                    matched_metric_heading = caption_metric
                    cond_key = cond_lbl

                dir_key = metric_directions.get(matched_metric) or (c.get("direction") or {}).get("decided") or "unknown"
                if dir_key not in valid_directions:
                    dir_key = "unknown"

                dec_unit = (c.get("unit") or {}).get("decided")
                unit_key, unit_detail = _unit_for_cell(
                    metric_key=matched_metric,
                    numeric_value=nv,
                    printed_value=pv,
                    metric_heading=matched_metric_heading,
                    decided_unit=dec_unit,
                    unit_labels=unit_labels,
                    valid_units=valid_units,
                )
                prepared_cells.append(
                    (c, sys_lbl, matched_metric, matched_metric_heading, cond_key, unit_key, unit_detail, dir_key)
                )

            if not prepared_cells:
                totals["tables_refused"] += 1
                totals["excluded_cells"] += len(excluded_cells)
                table_reports.append(
                    {
                        "source_id": source_id,
                        "table_index": table_index,
                        "label": t_label,
                        "caption": caption,
                        "shape": "refused",
                        "shape_reason": f"{shape_info['reason']}; zero valid result cells remained after filtering",
                        "systems_resolved": [],
                        "systems_new": [],
                        "protocols": [],
                        "kept_cells": [],
                        "excluded_cells": excluded_cells,
                        "totals": {"candidates": len(rows), "kept": 0, "excluded": len(excluded_cells)},
                    }
                )
                continue

            totals["tables_promoted"] += 1
            table_locator_base = t_label.rstrip(".:, ") or f"Table {table_index + 1}"

            # Step 2: Resolve systems for this table.
            sys_resolved_report: list[dict[str, Any]] = []
            sys_new_report: list[dict[str, Any]] = []
            sys_map: dict[str, str] = {}
            seen_sys_labels: list[str] = []
            for item in prepared_cells:
                lbl = item[1]
                if lbl not in seen_sys_labels:
                    seen_sys_labels.append(lbl)

            for lbl in seen_sys_labels:
                resolved = store.resolve_system(
                    lbl, paper_source_ids=paper_source_ids, batch_configs=batch_configs_by_squash
                )
                if resolved is not None:
                    sys_map[lbl] = resolved["id"]
                    if resolved["via"] != "same_batch":
                        sys_resolved_report.append(
                            {
                                "label": lbl,
                                "target_id": resolved["id"],
                                "target_kind": resolved["kind"],
                                "via": resolved["via"],
                            }
                        )
                else:
                    cfg_id = kb_identity.configuration_id(source_key=source_key, system_name=lbl)
                    row_loc = f"{table_locator_base}, row '{lbl}'" if in_rows else f"{table_locator_base}, column '{lbl}'"
                    if cfg_id not in records_by_id:
                        cfg_rec = _build_configuration_record(
                            config_id=cfg_id,
                            label=lbl,
                            source_id=source_id,
                            locator=row_loc,
                        )
                        records_by_id[cfg_id] = cfg_rec
                        sq = kb_search.squash(lbl)
                        if sq:
                            batch_configs_by_squash[sq] = cfg_rec
                        needs_parent[cfg_id] = {
                            "id": cfg_id,
                            "reported_name": lbl,
                            "source_id": source_id,
                            "table_index": table_index,
                        }
                    sys_map[lbl] = cfg_id
                    sys_new_report.append({"label": lbl, "id": cfg_id, "needs_parent": True})

            # Step 3: Resolve or create one protocol + dataset_subset per (table, condition).
            cells_by_cond: dict[str, list[tuple[dict[str, Any], str, str, str, str, str, str | None, str]]] = collections.OrderedDict()
            for item in prepared_cells:
                cells_by_cond.setdefault(item[4], []).append(item)

            proto_reports: list[dict[str, Any]] = []
            kept_reports: list[dict[str, Any]] = []

            for cond_key, cond_cells in cells_by_cond.items():
                cond_locator = f"{table_locator_base}, {cond_key}" if cond_key else table_locator_base
                unique_metrics = list(dict.fromkeys(it[3] for it in cond_cells))
                unique_systems = list(dict.fromkeys(it[1] for it in cond_cells))

                # Reader lookup agreement check across cells in this protocol group.
                assess_decided = {
                    (it[0].get("assessment") or {}).get("decided")
                    for it in cond_cells
                }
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

                # Optional label stage (captions/names only, never numbers, frozen shortlist).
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
                            "store_commit": commit,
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

                if proto_id is None:
                    proto_parts = [p for p in [caption.strip(), t_label.strip(), ", ".join(unique_metrics)] if p]
                    procedure_str = "; ".join(proto_parts) if proto_parts else f"Table {table_index + 1}"
                    proto_id = kb_identity.protocol_id(
                        source_key=source_key,
                        procedure=procedure_str,
                        split=cond_key,
                    )
                    if proto_id not in records_by_id:
                        records_by_id[proto_id] = _build_protocol_record(
                            proto_id=proto_id,
                            source_id=source_id,
                            table_index=table_index,
                            table_label=t_label,
                            caption=caption,
                            condition=cond_key,
                            metric_headers=unique_metrics,
                            table_locator=cond_locator,
                        )
                        totals["protocols_created"] += 1
                    proto_action = "created"
                else:
                    totals["protocols_reused"] += 1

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
                if ds_id not in records_by_id and ds_id not in store.existing_ids:
                    records_by_id[ds_id] = ds_rec
                    totals["dataset_subsets_created"] += 1

                proto_name = (
                    records_by_id[proto_id]["name"]
                    if proto_id in records_by_id
                    else store.names.get(proto_id, proto_id)
                )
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

                # Step 4: Evaluations and Results for kept cells.
                for c, sys_lbl, metric_key, metric_heading, _, unit_key, unit_detail, dir_key in cond_cells:
                    sys_target = sys_map[sys_lbl]
                    eval_id = kb_identity.evaluation_id(protocol_id=proto_id, configuration_id=sys_target)
                    # Guard against evaluation_id collision when a reused protocol + stored model
                    # already exists from another paper.
                    if eval_id in store.existing_ids and not (
                        store.record_sources.get(eval_id, set()) & store.same_study_ids(paper_source_ids)
                    ):
                        scoped_cfg_id = kb_identity.configuration_id(
                            source_key=source_key,
                            system_name=sys_lbl,
                            configuration_of=sys_target,
                        )
                        if scoped_cfg_id not in records_by_id:
                            records_by_id[scoped_cfg_id] = _build_configuration_record(
                                config_id=scoped_cfg_id,
                                label=sys_lbl,
                                source_id=source_id,
                                locator=cond_locator,
                                parent_model_id=sys_target,
                            )
                        sys_target = scoped_cfg_id
                        eval_id = kb_identity.evaluation_id(protocol_id=proto_id, configuration_id=sys_target)

                    if eval_id not in records_by_id and eval_id not in store.existing_ids:
                        eval_desc = (
                            f"Evaluation of {sys_lbl} under {proto_name[:250].rstrip('.')}."
                        )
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
                                "protocol": proto_name[:500],
                                "source_locator": cond_locator,
                            },
                        }
                        totals["evaluations_created"] += 1

                    cid = c["candidate_id"]
                    loc_str = c.get("source_locator") or cond_locator
                    res_id = kb_identity.result_id(
                        source_key=source_key,
                        candidate_id=cid,
                        locator=loc_str,
                        metric=metric_key,
                        system_name=sys_lbl,
                    )
                    res_attrs: dict[str, Any] = {
                        "candidate_id": cid,
                        "metric": metric_key,
                        "metric_direction": dir_key,
                        "numeric_value": c["numeric_value"],
                        "printed_value": c["printed_value"],
                        "source_locator": loc_str,
                        "span": c["span"],
                        "unit": unit_key,
                    }
                    if unit_detail:
                        res_attrs["unit_detail"] = unit_detail
                    unc_obj, unc_missing = _parse_uncertainty(c.get("uncertainty_printed"))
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
                    totals["results_created"] += 1
                    totals["kept_cells"] += 1
                    kept_reports.append(
                        {
                            "candidate_id": cid,
                            "result_id": res_id,
                            "evaluation_id": eval_id,
                            "system": sys_lbl,
                            "system_id": sys_target,
                            "metric": metric_key,
                            "unit": unit_key,
                            "numeric_value": c["numeric_value"],
                            "printed_value": c["printed_value"],
                        }
                    )

            totals["excluded_cells"] += len(excluded_cells)
            table_reports.append(
                {
                    "source_id": source_id,
                    "table_index": table_index,
                    "label": t_label,
                    "caption": caption,
                    "shape": shape,
                    "shape_reason": shape_info["reason"],
                    "systems_resolved": sys_resolved_report,
                    "systems_new": sys_new_report,
                    "protocols": proto_reports,
                    "kept_cells": kept_reports,
                    "excluded_cells": excluded_cells,
                    "totals": {
                        "candidates": len(rows),
                        "kept": len(kept_reports),
                        "excluded": len(excluded_cells),
                    },
                }
            )

        ordered_records = [records_by_id[k] for k in sorted(records_by_id)]
        resolved_systems_all = {
            r["label"]
            for t in table_reports
            for r in t["systems_resolved"]
        }
        totals["configurations_new"] = sum(1 for r in ordered_records if r["kind"] == "configuration")
        totals["systems_resolved"] = len(resolved_systems_all)
        totals["needs_parent"] = len(needs_parent)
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
            for gate_audit in ("placeholder-or-contradictory-value", "setting-class-mismatch"):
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
            "store_commit": commit,
            "tool_versions": {
                "kb_promote": KB_PROMOTE_VERSION,
                "kb_extract": "1",
                "kb_identity": "1",
                "python": platform.python_version(),
                "label_stage": label_skip_reason,
            },
            "label_stage": {
                "enabled": label_enabled,
                "reason": label_skip_reason,
                "store_commit": commit,
                "calls": label_calls,
                "cache_hits": label_cache_hits,
            },
            "needs_parent": [needs_parent[k] for k in sorted(needs_parent)],
            "tables": table_reports,
            "totals": totals,
            "checks": {
                "batch_sha256": batch_sha256,
                "python_validation": {"ok": True, "errors": []},
                "audit": audit_report,
            },
            "batch_sha256": batch_sha256,
        }
        if add_to_store and ordered_records:
            resolved_batch_name = batch_name or f"data/omics/promote-{sha256_bytes(study_key.encode('utf-8'))[:12]}"
            tsx_bin = (
                root_path / "node_modules" / ".bin" / "tsx"
                if (root_path / "node_modules" / ".bin" / "tsx").is_file()
                else REPO_ROOT / "node_modules" / ".bin" / "tsx"
            )
            if tsx_bin.is_file():
                cmd = [
                    str(tsx_bin),
                    str(REPO_ROOT / "scripts" / "omics" / "records.ts"),
                    "add",
                    "--root",
                    str(root_path),
                    str(batch_file.resolve()),
                    resolved_batch_name,
                ]
                res_add = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True)
                if res_add.returncode != 0:
                    raise RuntimeError(f"records add failed: {res_add.stderr}\n{res_add.stdout}")
                receipt["checks"]["store_add"] = {"method": "records.ts", "batch": resolved_batch_name}
            else:
                add_res = add_batch_py(batch_file, resolved_batch_name, root_path)
                receipt["checks"]["store_add"] = {"method": "python-idempotent", "batch": resolved_batch_name, **add_res}

        output_sha256 = sha256_bytes(canonical_dumps(receipt).encode("utf-8"))
        receipt["output_sha256"] = output_sha256
        (out_path / "promote.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return receipt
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
    parser.add_argument("--add", action="store_true", help="Add promoted batch to store idempotently after checks")
    parser.add_argument("--batch-name", help="Provenance added_in batch label when --add is set")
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
        add_to_store=args.add,
        batch_name=args.batch_name,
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
